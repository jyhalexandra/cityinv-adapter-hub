# -*- coding: utf-8 -*-
# 中国财经报（www.cfen.com.cn）政采公告适配器
# 站型：A 列表抓取型。TRS（拓尔思）CMS 静态发布，无 WAF、无验证码，curl/urllib 直连可达
# （本机实测列表页 0.3 秒 111KB、详情页 0.3 秒 78KB）。
# 列表：/zcgg/index.html 按时间倒序，翻页 /zcgg/index_{N}.html（N 从 1 起，共 50 页，
#       每页 20 条，全量约 1000 条；第 50 页最旧日期 2026-11-13，覆盖近几天窗口绰绰有余）。
#       页内翻页控件是 JS（createPageHTML(50, 0, "index", "html") / var countPage = 50），
#       适配器不解析 JS，直接按 URL 规律拼页。
# 条目：div.cjb_gl_list_item_wrap 内含 <a href="./202612/t20261218_920715.html">标题</a>
#       + document.write('2026-12-18') 日期。URL 文件名自带日期（t20261218 = 2026-12-18 发布），
#       与列表显示日期交叉校验，不一致按列表显示日期为准并记录。
# 详情：静态 HTML 直出，正文在 trs_editor_view 容器（纯文本可提取），无需开浏览器。
# 15 词命中与规则初审由链路第二道门负责，本适配器只按日期窗口抓全量列表，不做词匹配。
import argparse
import html as html_lib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime

# 本地开发目录在仓库外：common 固定指向 cityinv-adapter-hub（仓库根入 sys.path）
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "中国财经报"
BASE = "https://www.cfen.com.cn"
COLUMN_PATH = "/zcgg/"          # 政采公告栏目
COLUMN_NAME = "政采公告"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

TOTAL_PAGES = 50    # 站方翻页控件声明 countPage = 50（每页 20 条，全量约 1000 条）
MAX_PAGES = 15      # 单班次最多翻页数（近几天窗口远用不满，兜底保护）
INTERVAL = 1.5      # 两次请求间隔秒数（站点无频控，仅作礼貌间隔）
PAGE_TIMEOUT = 30   # 单页请求超时秒数

# 列表条目：以 <div class="cjb_gl_list_item_wrap"> 为起点切分页面后逐块解析。
# 不能用「起点…最近一个</div>」圈块：条目内 JS 字符串 document.write('<div class="listlable">…</div>')
# 自带假 </div> 边界，会把块在 <a> 标签之前截断（首版踩坑）。
RE_ITEM_MARK = re.compile(r'<div class="cjb_gl_list_item_wrap">')
RE_LINK = re.compile(r'<a[^>]*href="\./(\d{6})/t(\d{8})_(\d+)\.html"[^>]*>\s*([^<]+?)\s*</a>')
RE_DATE = re.compile(r"document\.write\('(\d{4}-\d{2}-\d{2})'\)")


def parse_list_html(html_text):
    """把一页列表 HTML 解析成条目列表；只认同时带详情链接与日期的条目块。"""
    rows = []
    chunks = RE_ITEM_MARK.split(html_text)[1:]  # 按条目起始标记切分，首段是页头丢弃
    for block in chunks:
        m = RE_LINK.search(block)
        d = RE_DATE.search(block)
        if not (m and d):
            continue
        url_date = datetime.strptime(m.group(2), "%Y%m%d").date()
        shown_date = parse_date(d.group(1))
        rows.append({
            "href": f"/zcgg/{m.group(1)}/t{m.group(2)}_{m.group(3)}.html",
            "record_id": m.group(3),
            "title": html_lib.unescape(m.group(4)).strip(),
            "publish_date": shown_date,          # 以列表显示日期为准
            "url_date": url_date.isoformat(),    # URL 自带日期，回读校验用
        })
    return rows


def http_get(url: str) -> str:
    """GET 一页静态 HTML（urllib 直调，站点无 WAF，curl/urllib 均放行）。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=PAGE_TIMEOUT).read().decode("utf-8", "ignore")


def fetch_column(df, dt, fetch_time, stats):
    """抓政采公告栏目 [df, dt] 窗口内条目。按时间倒序翻页，整页最早日期出窗即停。"""
    records = []
    for num_zero in range(0, MAX_PAGES):
        if num_zero == 0:
            url = f"{BASE}{COLUMN_PATH}index.html"
        else:
            url = f"{BASE}{COLUMN_PATH}index_{num_zero}.html"
        html_text = http_get(url)
        time.sleep(INTERVAL)
        rows = parse_list_html(html_text)
        if not rows:
            stats.append({"page": num_zero + 1, "rows": 0})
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
                "doc_type": COLUMN_NAME,     # 站方栏目名，子表分流依据
                "category": COLUMN_NAME,
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
                "url_date": r["url_date"],
            })
        stats.append({"page": num_zero + 1, "rows": len(rows),
                      "oldest": oldest.isoformat() if oldest else None})
        print(f"  {SITE_NAME}[{COLUMN_NAME}] 第{num_zero + 1}页 {len(rows)} 条 最早{oldest} 窗口累计{len(records)}", flush=True)
        if oldest and oldest < df:
            break
    return records


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    seen_keys = set()
    records = []
    stats = {"mode": "http_direct", "pages": []}
    got = fetch_column(df, dt, fetch_time, stats["pages"])
    for r in got:
        # 站方若同一篇文章多页重复出现（翻页瞬间新发布导致的位移），按文章 ID 去重
        if r["record_key"] in seen_keys:
            continue
        seen_keys.add(r["record_key"])
        records.append(r)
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
