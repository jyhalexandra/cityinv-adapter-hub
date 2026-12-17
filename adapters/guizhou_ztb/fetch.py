# -*- coding: utf-8 -*-
# 贵州省招标投标公共服务平台（ztb.guizhou.gov.cn）适配器 —— 接口直调型（HTTP，无需浏览器）
# 站点侦察结论（2026-12-17 探针实测）：
#   1. 公告公示页是 Knockout.js 单页应用，数据全部走公开 GET 接口：
#      列表  GET /api/trade/search
#      详情  GET /api/trade/GetDetail/{Id}   （Content 字段为整段 HTML 正文）
#      详情页地址  http://ztb.guizhou.gov.cn/trade/bulletin/?id=<Id>
#   2. 【参数坑】search 接口参数绑定严格：
#      - 九个查询参数必须全部齐备，缺任何一个报 "No HTTP resource was found"；
#      - region 必须传 5200（页面默认加载即 region=5200，全省代码）。
#        传 region=all 恒返 {"totalNum":0}——curl 直调空结果的根因就在这里。
#   3. 无反爬：无 Cookie 校验、无加密参数、无频率拦截（连续探测未触发验证码）。
#      但服务端偶发超时（15 词首轮探测 4/15 超时），请求带重试 + 词间间隔。
#   4. 站内搜索按标题+正文匹配，覆盖全历史（搜「短信」142 条，最早至 2021 年），
#      结果按发布时间倒序。窗口覆盖由 pubDate 本地过滤 + 早停保证。
#   5. noticeType=affiche 即页面上的「招标公告」筛选（对应截图勾选条件），
#      BTypeName 为公告实际类型（采购公告/招标公告/更正公告等），列表原样保留。
#   6. 纯 HTTP 直调即可拿到数据（无头/有头浏览器都不需要）——本适配器零浏览器依赖。
#      与联通/邮政的「逐词搜索型」同构：fetch 层词过滤 + matched_keywords 内嵌，
#      match_keywords 第二道门仍全量跑。
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.parse
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.date_utils import parse_date  # noqa: E402
from common.match_keywords import KEYWORDS  # noqa: E402

SITE_NAME = "贵州省招标投标公共服务平台"
API_BASE = "http://ztb.guizhou.gov.cn/api/trade/search"
DETAIL_API = "http://ztb.guizhou.gov.cn/api/trade/GetDetail/"
DETAIL_URL = "http://ztb.guizhou.gov.cn/trade/bulletin/?id="
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_PAGES = 15        # 单关键词翻页上限（每页 10 条；「短信」全历史 15 页封顶）
PAGE_SLEEP = 1.5      # 页间间隔秒
KEYWORD_SLEEP = 3     # 词间间隔秒（服务端偶发超时，保持低频）
REQ_RETRY = 2         # 单请求重试次数（超时后冷却再试）
RETRY_COOLDOWN = 15   # 重试冷却秒


def api_get(params: dict) -> dict:
    # GET 接口 + UA + 重试。非 200 或 JSON 解析失败就地崩溃（fast-fail）。
    query = urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(REQ_RETRY + 1):
        try:
            req = urllib.request.Request(f"{API_BASE}?{query}", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            if attempt < REQ_RETRY:
                time.sleep(RETRY_COOLDOWN)
    raise RuntimeError(f"贵州 search 接口连续 {REQ_RETRY + 1} 次失败：{last_err}（params={query[:120]}）")


def base_params(keyword: str, page_index: int) -> dict:
    # 九参数全齐 + region=5200（接口硬要求，region=all 恒返 0 条）。
    return {
        "pubDate": "all",        # 全历史由本地窗口过滤，不让服务端时间窗截断
        "pubType": "all",
        "region": "5200",        # 全省代码；传 all 返回恒 0
        "industry": "all",
        "prjType": "all",
        "noticeType": "affiche",  # 「招标公告」类别（对应页面筛选勾选）
        "noticeClassify": "all",
        "pageIndex": str(page_index),
        "args": keyword,
    }


def matched_in(title: str) -> list:
    # 标题 15 词命中（与 common/match_keywords.py 同口径：casefold）。
    text = (title or "").casefold()
    return [k for k in KEYWORDS if k.casefold() in text]


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内的公告（15 词逐词搜），
    # 返回已去重且标题层 15 词命中的 records 数组（逐词搜索型，同联通/ccgp/邮政）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_records = []
    stats = {"keywords": [], "empty_pages": 0}

    for kw in KEYWORDS:
        kw_in_window = 0
        pages_stat = []
        for page_index in range(1, MAX_PAGES + 1):
            data = api_get(base_params(kw, page_index))
            total = data.get("totalNum")
            rows = data.get("data") or []
            if not rows:
                pages_stat.append({"page": page_index, "rows": 0, "total": total})
                stats["empty_pages"] += 1
                break
            oldest = None
            for t in rows:
                pub = parse_date(t.get("PubDate"))
                if pub and (oldest is None or pub < oldest):
                    oldest = pub
                if pub is None or not (df <= pub <= dt):
                    continue   # 搜索覆盖全历史，窗口外如实丢弃
                rid = str(t.get("Id") or "")
                if not rid:
                    continue
                raw_records.append({
                    "title": (t.get("Title") or "").strip(),
                    "publish_date": pub.isoformat(),
                    "detail_url": DETAIL_URL + rid,
                    "record_key": rid,
                    "doc_type": (t.get("BTypeName") or "").strip(),
                    "region": (t.get("RegionName") or "").strip(),
                    "buyer": (t.get("TenderName") or "").strip(),
                    "agent": (t.get("TenderAgencyName") or "").strip(),
                    "trade_center": (t.get("TradeCenterName") or "").strip(),
                    "source_site": SITE_NAME,
                    "search_keyword": kw,
                    "fetch_time": fetch_time,
                })
                kw_in_window += 1
            pages_stat.append({"page": page_index, "rows": len(rows), "total": total,
                               "oldest": oldest.isoformat() if oldest else None,
                               "in_window_cum": kw_in_window})
            print(f"  贵州 「{kw}」第{page_index}页 {len(rows)} 条 总数{total} 入窗累计{kw_in_window}",
                  flush=True)
            # 结果按发布时间倒序；本页零入窗即更早页全在窗口外，停止翻页
            if kw_in_window == 0:
                break
            if total is not None and page_index >= int(data.get("totalPage") or 1):
                break   # 已翻到最后一页
            time.sleep(PAGE_SLEEP)
        stats["keywords"].append({"kw": kw, "pages": pages_stat, "in_window": kw_in_window})
        time.sleep(KEYWORD_SLEEP)

    # 按 record_key（公告 Id）去重：同一公告会被多个关键词搜出
    merged = {}
    for r in raw_records:
        if r["record_key"] not in merged:
            merged[r["record_key"]] = r
    records = []
    for r in merged.values():
        hits = matched_in(r["title"])
        if not hits:
            continue   # 站方接口按标题+正文搜，正文命中但标题未命中的如实丢弃（列表层口径）
        r["matched_keywords"] = hits
        records.append(r)

    kw_fail = [s["kw"] for s in stats["keywords"] if s["in_window"] == 0]
    print(f"  贵州 stats：词命中去重 {len(records)} 条 / 0命中词 {len(kw_fail)} 个 {kw_fail}",
          flush=True)
    return records


def fetch_detail_text(record_key: str) -> str:
    # 详情接口取正文 HTML → 纯文本（详情补全与人工核验用；失败抛异常由调用方处理）。
    req = urllib.request.Request(DETAIL_API + str(record_key), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.loads(r.read().decode("utf-8"))
    html = d.get("Content") or ""
    # 去标签取纯文本：bs4 在 venv 里可用（4.15.0）
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "lxml").get_text("\n", strip=True)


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
