# -*- coding: utf-8 -*-
# 中国通用招标网（www.china-tender.com.cn）适配器
# 只抓「招标采购公告」栏目 /zbgg/（站点搜索入口无法区分标题/全文，不走搜索）。
# 服务端渲染静态 HTML：列表 /zbgg/index.jhtml，翻页 /zbgg/index_{N}.jhtml，每页 12 条；
# 条目 href=/zbhw|zbfw|.../{id}.jhtml + 「发布时间：YYYY-MM-DD」。无 WAF、无验证码。
# 无头优先，探测失败回退「有头窗口移出屏幕」再试一遍。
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
from common.date_utils import parse_date  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国通用招标网"
BASE = "https://www.china-tender.com.cn"
LIST_PATH = "/zbgg/index.jhtml"     # 招标采购公告栏目（按日期倒序）
MAX_PAGES = 20      # 单栏目最多翻页数（按日期倒序，足够覆盖日窗）
INTERVAL = 2        # 两次页面请求间隔秒数（站点无频控，2 秒仅作礼貌间隔）
PAGE_TIMEOUT = 45000

# 条目块：<li> 内含详情链接（/{栏目段}/{id}.jhtml）与「发布时间：YYYY-MM-DD」
RE_BLOCK = re.compile(r"<li>(.*?)</li>", re.S)
RE_LINK = re.compile(r'<a href="(/[a-z]+/\d+\.jhtml)">([^<]+)</a>')
RE_PUB = re.compile(r"发布时间：(\d{4}-\d{2}-\d{2})")


def parse_list_html(html_text):
    """把一页列表 HTML 解析成条目列表；只认同时带详情链接与发布时间的 li 块。"""
    rows = []
    for block in RE_BLOCK.findall(html_text):
        m = RE_LINK.search(block)
        d = RE_PUB.search(block)
        if not (m and d):
            continue
        rows.append({
            "href": m.group(1),
            "title": html_lib.unescape(m.group(2)).strip(),
            "publish_date": parse_date(d.group(1)),
        })
    return rows


def page_url(num):
    return BASE + LIST_PATH if num == 1 else BASE + f"/zbgg/index_{num}.jhtml"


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
                with new_ctx(p, "china_tender", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    # 探测：招标采购公告第 1 页
                    page.goto(page_url(1), wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                    time.sleep(2)
                    rows = parse_list_html(page.content())
                    stats["probe"] = {"mode": mode_name, "rows": len(rows)}
                    if not rows:
                        print(f"  {SITE_NAME}[{mode_name}] 探测失败 rows=0", flush=True)
                        continue
                    print(f"  {SITE_NAME}[{mode_name}] 探测通过 {len(rows)} 条", flush=True)
                    for num in range(1, MAX_PAGES + 1):
                        if num > 1:
                            page.goto(page_url(num), wait_until="domcontentloaded",
                                      timeout=PAGE_TIMEOUT)
                            time.sleep(INTERVAL)
                        rows = parse_list_html(page.content())
                        if not rows:
                            stats["pages"].append({"page": num, "rows": 0})
                            break
                        oldest = None
                        for r in rows:
                            d = r["publish_date"]
                            if d is None:
                                continue
                            if oldest is None or d < oldest:
                                oldest = d
                            if not (df <= d <= dt):
                                continue
                            seg = r["href"].rsplit("/", 1)[0]        # 栏目段，如 /zbhw
                            records.append({
                                "title": r["title"],
                                "publish_date": d.isoformat(),
                                "detail_url": BASE + r["href"],
                                "record_key": r["href"].rsplit("/", 1)[-1].split(".")[0],
                                "category": seg.strip("/"),
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                        stats["pages"].append({"page": num, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  {SITE_NAME}[{mode_name}] 第{num}页 {len(rows)} 条 "
                              f"最早{oldest} 窗口累计{len(records)}", flush=True)
                        if oldest and oldest < df:
                            break
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  {SITE_NAME}[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError(f"{SITE_NAME}：无头与移屏有头两种模式均探测失败，抓取中止")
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
