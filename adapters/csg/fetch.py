# -*- coding: utf-8 -*-
# 南方电网供应链统一服务平台（bidding.csg.cn）适配器
# 站型：A 列表抓取型。大汉 CMS 静态发布，无 WAF、无验证码，curl 直连可达。
# 列表：/{栏目}/index.jhtml 按时间倒序，翻页 /{栏目}/index_{N}.jhtml，深分页实测可达（第100页正常）。
# 条目：li 块内含 <a href="/{栏目段}/{id}.jhtml"> 标题 + <span class="Black14 Gray">YYYY-MM-DD</span>。
# 栏目：主表候选 zbgg 招标公告 / fzbgg 非招标公告 / lxcggg 零星采购公告 / lxcgcqgg 零星采购澄清公告；
#       判定材料 zbhxrgs 公示公告（R1 一票剔，标题命中主营词的变更/终止按柳州判例改判）；
#       通知口径 fbgg 流标公告 / zzgg 中止公告；zbcg 采购公告是聚合栏（内容全部重复自子栏目），不抓。
# 15 词命中与规则初审由链路第二道门负责，本适配器只按日期窗口抓全量列表，不做词匹配。
import argparse
import html as html_lib
import json
import os
import re
import sys
import time
from datetime import date, datetime

# 仓库内结构：adapters/csg/ → 仓库根两层 dirname，common/ 在根下。
# browser_env 的 CHROME 解析：云机器兜底 runner 预装 google-chrome；
# 本机不设 CHROME_PATH 时兜底 Playwright 缓存的 Chrome for Testing。
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "南方电网供应链统一服务平台"
BASE = "https://www.bidding.csg.cn"

# 抓取栏目（代号 → 展示名）。顺序即抓取顺序。
COLUMNS = [
    ("zbgg", "招标公告"),
    ("fzbgg", "非招标公告"),
    ("lxcggg", "零星采购公告"),
    ("lxcgcqgg", "零星采购澄清公告"),
    ("zbhxrgs", "公示公告"),
    ("fbgg", "流标公告"),
    ("zzgg", "中止公告"),
]

MAX_PAGES = 10      # 单栏目单班次最多翻页数（日窗口 1 天，正常 1~4 页即出窗）
INTERVAL = 1.5      # 两次页面请求间隔秒数（站点无频控，仅作礼貌间隔）
PAGE_TIMEOUT = 45000

# 列表条目块与字段（大汉 CMS 统一模板）：
# <li><span class="Right"><a href="/zbgg/index.jhtml" ...>招标公告</a> |
#     <span class="Black14 Gray">2026-12-18</span></span>
#     <span class="num"><i>1</i></span><a class="Blue">发布单位</a> | <a href="/zbgg/1200455121.jhtml">标题…</a></li>
RE_BLOCK = re.compile(r"<li>(.*?)</li>", re.S)
RE_LINK = re.compile(r'<a href="(/[a-z]+/(\d+)\.jhtml)"[^>]*>([^<]+)</a>')
RE_DATE = re.compile(r'<span class="Black14 Gray">(\d{4}-\d{2}-\d{2})</span>')
RE_COLUMN = re.compile(r'<a href="/([a-z]+)/index\.jhtml"[^>]*>([^<]+)</a>\s*\|\s*<span class="Black14 Gray">')
# 无关栏目链接（导航/侧栏），排除掉
NAV_SEGMENTS = {"zcfg", "cgbz", "gysgl", "slgl", "down", "about", "lxwm", "productContrl",
                "logistics", "pingtaiduijie", "gysvideo"}


def parse_list_html(html_text):
    """把一页列表 HTML 解析成条目列表；只认同时带详情链接与日期的 li 块。"""
    rows = []
    for block in RE_BLOCK.findall(html_text):
        m = RE_LINK.search(block)
        d = RE_DATE.search(block)
        if not (m or d):
            continue
        if not (m and d):
            continue
        href = m.group(1)
        seg = href.strip("/").rsplit("/", 1)[0]
        if seg in NAV_SEGMENTS:
            continue
        rows.append({
            "href": href,
            "record_id": m.group(2),
            "title": html_lib.unescape(m.group(3)).strip(),
            "publish_date": parse_date(d.group(1)),
        })
    return rows


def fetch_column(page, col_code, col_name, df, dt, fetch_time, stats):
    """抓单栏目 [df, dt] 窗口内条目。按时间倒序翻页，整页最早日期出窗即停。"""
    records = []
    for num in range(1, MAX_PAGES + 1):
        url = f"{BASE}/{col_code}/index.jhtml" if num == 1 else f"{BASE}/{col_code}/index_{num}.jhtml"
        page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
        time.sleep(INTERVAL)
        rows = parse_list_html(page.content())
        if not rows:
            stats.append({"column": col_code, "page": num, "rows": 0})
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
            records.append({
                "title": r["title"],
                "publish_date": d.isoformat(),
                "detail_url": f"{BASE}{r['href']}",
                "record_key": r["record_id"],
                "category": col_name,
                "category_code": col_code,
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
        stats.append({"column": col_code, "page": num, "rows": len(rows),
                      "oldest": oldest.isoformat() if oldest else None})
        print(f"  {SITE_NAME}[{col_code}] 第{num}页 {len(rows)} 条 最早{oldest} 窗口累计{len(records)}", flush=True)
        if oldest and oldest < df:
            break
    return records


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen_keys = set()
    stats = {"mode": None, "columns": {}}
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "csg", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    col_stats = []
                    for col_code, col_name in COLUMNS:
                        got = fetch_column(page, col_code, col_name, df, dt, fetch_time, col_stats)
                        for r in got:
                            # 站方同一篇文章会同时挂多个栏目（实测零星采购公告与
                            # 零星采购澄清公告双发布），按文章 ID 去重，保留先见栏目
                            if r["record_key"] in seen_keys:
                                continue
                            seen_keys.add(r["record_key"])
                            records.append(r)
                    stats["columns"] = {c: [s for s in col_stats if s.get("column") == c]
                                        for c, _ in COLUMNS}
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["columns"] = {"error": str(e)[:200]}
                print(f"  {SITE_NAME}[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError(f"{SITE_NAME}：无头与移屏有头两种模式均探测失败，抓取中止")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch_stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=1)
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
