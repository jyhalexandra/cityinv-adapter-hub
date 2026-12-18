# -*- coding: utf-8 -*-
# 京能e购（www.powerbeijing-eshop.com）适配器
# A型列表抓取：纯 HTTP 直调服务端渲染列表页（无 WAF，curl 放行），
# 按栏目翻页抓全量列表，发布日期列表自带，日期窗口本地过滤，
# 适配器本身不做词匹配（15 词命中交给链路第二道门）。
# 2026-12-18 探针结论：
#   列表页 /jncms/search/search_result.html?categoryId=<cid>&page=N
#   dates 参数服务端无效（1/3/7/30 返回相同），必须本地过滤；
#   排序按发布日期严格倒序，早停=本页最早日期<窗口下沿；
#   类目：2招标公告 3变更公告 4中标结果 5中标候选人公示 6终止公告
#        采购公告列表 categoryIds=10,11,12,13（询价/自采，业务主力板块）；
#   详情正文为 PDF iframe（直链可下载有文本层），列表阶段不开详情。
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

# 仓库内结构：adapters/jingneng/ → 仓库根两层 dirname，common/ 在根下
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date, in_window  # noqa: E402

SITE_NAME = "京能e购"
SITE_URL = "https://www.powerbeijing-eshop.com/"
LIST_URL = ("https://www.powerbeijing-eshop.com/jncms/search/"
            "search_result.html?{query}&page={page}")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
REQUEST_INTERVAL = 1.2   # 请求间隔秒数，礼貌抓取
RETRY_TIMES = 2          # 单页失败重试次数，重试间隔 15 秒
MAX_PAGES_TAB = 40       # 招标信息五 tab 每栏目页数上限
MAX_PAGES_PROC = 80      # 采购公告列表（量大）页数上限

# 招标信息五 tab + 采购公告列表；tab_name 同时作为 doc_type
BOARDS = [
    {"query": "categoryId=2&tabName=招标公告", "name": "招标公告", "max_pages": MAX_PAGES_TAB},
    {"query": "categoryId=3&tabName=变更公告", "name": "变更公告", "max_pages": MAX_PAGES_TAB},
    {"query": "categoryId=4&tabName=中标结果", "name": "中标结果", "max_pages": MAX_PAGES_TAB},
    {"query": "categoryId=5&tabName=中标候选人公示", "name": "中标候选人公示", "max_pages": MAX_PAGES_TAB},
    {"query": "categoryId=6&tabName=终止公告", "name": "终止公告", "max_pages": MAX_PAGES_TAB},
    {"query": "categoryIds=10,11,12,13&tabName=采购公告列表", "name": "采购公告列表", "max_pages": MAX_PAGES_PROC},
]

# 列表行结构：<li><a href="..." title="标题">…<div class="newsDate"><div>日期</div>
LI_RE = re.compile(
    r'<a href="([^"]+)" title="([^"]*)">[\s\S]{0,600}?'
    r'<div class="newsDate">\s*<div>([\d-]+)</div>',
    re.S)
# 总条数（仅日志用；dates 参数无效所以不能据此换算窗口页数）
TOTAL_RE = re.compile(r'pageTotal[^>]*value="([\d\s]+)"')

# 采购公告列表里各板块路径 → 文档类型细分
BOARD_TYPE_MAP = {
    "jingneng_inquiry": "询价采购公告",
    "jingneng_result": "询价结果公告",
    "directProcurement": "直接采购公示",
    "jingneng_single": "单一来源公示",
    "biddingBulletin": "招标公告",
    "changeBulletin": "变更公告",
}


def http_get(url: str) -> str:
    """GET 一页 HTML；失败重试 RETRY_TIMES 次后就地抛出（fast-fail）。"""
    # URL 含中文 tabName，须编码成百分号形式再发请求
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'*()[]")
    last_err = None
    for attempt in range(1, RETRY_TIMES + 2):
        try:
            # 请求头须补全到浏览器形态：云端首跑仅带 UA 被站点回 405（本机
            # 同代码 200，差异在机房 IP 对简陋请求头的审查更严），补
            # Accept/Accept-Language/Referer/Upgrade-Insecure-Requests 后
            # 与真实浏览器导航请求一致。
            headers = {
                "User-Agent": UA,
                "Accept": ("text/html,application/xhtml+xml,application/xml;"
                           "q=0.9,image/avif,image/webp,*/*;q=0.8"),
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": SITE_URL,
                "Upgrade-Insecure-Requests": "1",
            }
            req = urllib.request.Request(url, headers=headers)
            return urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"  京能e购 第{attempt}次请求失败 {str(e)[:80]} url={url[:90]}", flush=True)
            if attempt <= RETRY_TIMES:
                time.sleep(15)
    raise RuntimeError(f"京能e购请求连续失败，抓取中止：{last_err}")


def parse_items(html: str):
    """从列表页 HTML 提取 (url, title, date_str) 三元组列表。"""
    items = []
    for m in LI_RE.finditer(html):
        url, title, d = m.group(1), m.group(2).strip(), m.group(3)
        if url.startswith("//"):
            url = "https:" + url
        items.append((url, title, d))
    return items


def crawl_board(board: dict, df, dt, fetch_time: str, records: list, seen: set, stats: dict):
    """单栏目翻页：日期倒序，本页最早日期早于窗口下沿即停。"""
    board_records = 0
    for page in range(1, board["max_pages"] + 1):
        url = LIST_URL.format(query=board["query"], page=page)
        html = http_get(url)
        items = parse_items(html)
        if not items:
            stats["boards"].append({"board": board["name"], "page": page, "empty": True})
            print(f"  京能e购[{board['name']}] 第{page}页无条目，栏目结束", flush=True)
            break
        dates = [parse_date(d) for _, _, d in items]
        oldest = min((d for d in dates if d), default=None)
        in_cnt = 0
        for (url_i, title, d_str), d in zip(items, dates):
            key = url_i.rsplit("/", 1)[-1]  # 公告 id 全站唯一（自增数字）
            if key in seen:
                continue
            if not in_window(d, df, dt):
                continue
            seen.add(key)
            seg = url_i.split(".com/", 1)[-1].split("/", 1)[0]
            doc_type = BOARD_TYPE_MAP.get(seg, board["name"]) if board["name"] == "采购公告列表" else board["name"]
            records.append({
                "title": title,
                "publish_date": d.isoformat(),
                "detail_url": url_i,
                "record_key": key,
                "doc_type": doc_type,
                "list_excerpt": "",
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            board_records += 1
            in_cnt += 1
        stats["boards"].append({"board": board["name"], "page": page,
                                "rows": len(items), "in_window": in_cnt,
                                "oldest": oldest.isoformat() if oldest else None})
        print(f"  京能e购[{board['name']}] 第{page}页 {len(items)}条 入窗{in_cnt} "
              f"最早{oldest} 栏目累计{board_records}", flush=True)
        if oldest and oldest < df:
            break
        time.sleep(REQUEST_INTERVAL)


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records, seen, stats = [], set(), {"boards": []}
    for board in BOARDS:
        crawl_board(board, df, dt, fetch_time, records, seen, stats)
        time.sleep(REQUEST_INTERVAL)
    # 同 id 跨栏目去重后按日期倒序输出，便于人工核对
    records.sort(key=lambda r: (r["publish_date"], r["record_key"]), reverse=True)
    print(f"京能e购 六栏目合计入窗 {len(records)} 条（跨栏目去重后）", flush=True)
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
