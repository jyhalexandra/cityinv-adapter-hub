# -*- coding: utf-8 -*-
# 诚E招（www.chengezhao.com）适配器
# 公诚管理咨询自营 CMS，服务端渲染静态 HTML，无 WAF、无验证码、无频控；
# 列表 URL /cms/categories/业务公告/{栏目}/page/{N}/，详情 /cms/post/{x}/{y}/{hash}/ 公开可取。
# 无头优先，探测失败回退「有头窗口移出屏幕」再试一遍。
# 移植自 fetch_cez.py（2026-12-13/14 实测通过）。
import argparse
import html as html_lib
import json
import os
import re
import sys
import time
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "诚E招"
BASE = "https://www.chengezhao.com"
CAT_BASE = "/cms/categories/业务公告"
# 栏目 → URL 路径段（服务端渲染列表，页数：项目 636 / 变更 185 / 结果 434 / 中标 299 / 调研 197）
CATEGORIES = [
    ("项目公告", f"{CAT_BASE}/项目公告/"),
    ("变更公告", f"{CAT_BASE}/变更公告/"),
    ("结果公告", f"{CAT_BASE}/结果公告/"),
    ("中标公示", f"{CAT_BASE}/中标公示/"),
    ("调研公告", f"{CAT_BASE}/调研公告/"),
]
MAX_PAGES = 20      # 单栏目最多翻页数（按日期倒序，足够覆盖日窗）
INTERVAL = 2        # 两次页面请求间隔秒数（站点无频控，2 秒仅作礼貌间隔）
PAGE_TIMEOUT = 45000

# 列表条目两段式正则：日期块（href + 月-日 + 年）与标题块（href + 标题文本）按顺序配对
RE_DATE = re.compile(
    r'news-item-date" href="(/cms/post/[^"]+)">\s*<span>([\d-]+)</span>\s*<span>(\d{4})</span>')
RE_TITLE = re.compile(r'news-item-content">\s*<h3><a href="(/cms/post/[^"]+)">([^<]+)</a>')


def parse_date(month_day, year):
    """列表只给「月-日 + 年」；日期在今天之后按上一年处理（窗口过滤天然兜底）。"""
    d = datetime.strptime(f"{year}-{month_day}", "%Y-%m-%d").date()
    if d > date.today():
        try:
            d = datetime.strptime(f"{int(year) - 1}-{month_day}", "%Y-%m-%d").date()
        except ValueError:
            pass
    return d


def parse_list_html(html_text):
    """把一页列表 HTML 解析成条目列表；日期块与标题块按 href 配对。"""
    date_blocks = RE_DATE.findall(html_text)
    title_blocks = RE_TITLE.findall(html_text)
    rows = []
    for href, md, yr in date_blocks:
        # 同一 post href 可能在日期块与标题块各出现一次，按 href 配对取标题
        title = ""
        for j, (h2, t) in enumerate(title_blocks):
            if h2 == href:
                title = html_lib.unescape(t).strip()
                title_blocks.pop(j)
                break
        if not title:
            continue
        rows.append({"href": href, "title": title, "publish_date": parse_date(md, yr)})
    return rows


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"mode": None, "pages": [], "probe": None}
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "cez", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    # 探测：项目公告第 1 页
                    probe_url = BASE + CATEGORIES[0][1]
                    page.goto(probe_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                    time.sleep(2)
                    rows = parse_list_html(page.content())
                    stats["probe"] = {"mode": mode_name, "rows": len(rows)}
                    if not rows:
                        print(f"  诚E招[{mode_name}] 探测失败 rows=0", flush=True)
                        continue
                    print(f"  诚E招[{mode_name}] 探测通过 {len(rows)} 条", flush=True)
                    for cat_name, cat_path in CATEGORIES:
                        for num in range(1, MAX_PAGES + 1):
                            url = BASE + cat_path if num == 1 else BASE + cat_path + f"page/{num}/"
                            page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                            time.sleep(INTERVAL)
                            rows = parse_list_html(page.content())
                            if not rows:
                                stats["pages"].append({"cat": cat_name, "page": num, "rows": 0})
                                break
                            oldest = None
                            for r in rows:
                                d = r["publish_date"]
                                if oldest is None or d < oldest:
                                    oldest = d
                                if not (df <= d <= dt):
                                    continue
                                records.append({
                                    "title": r["title"],
                                    "publish_date": d.isoformat(),
                                    "detail_url": BASE + r["href"],
                                    "record_key": r["href"].rstrip("/").split("/")[-1],
                                    "category": cat_name,
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                })
                            stats["pages"].append({"cat": cat_name, "page": num, "rows": len(rows),
                                                   "oldest": oldest.isoformat() if oldest else None})
                            print(f"  诚E招[{mode_name}] {cat_name} 第{num}页 {len(rows)} 条 "
                                  f"最早{oldest} 窗口累计{len(records)}", flush=True)
                            if oldest and oldest < df:
                                break
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  诚E招[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("诚E招：无头与移屏有头两种模式均探测失败，抓取中止")
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    args = parser.parse_args()
    records = fetch(args.date_from, args.date_to)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：抓到 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
