# -*- coding: utf-8 -*-
# 云梦泽 / 中国石油采购与招标网（www.ymzec.com）适配器
# 覆盖「全部公告」页面（noticeType=99，isbidding=all），包含招标采购与非招标采购两类。
#
# 抓取方式（2026-12-17 无头探测确认）：
#   列表：POST /bid-api/api/truelore-business-support/noauth/trans/trade/pageEs
#         关键词放 businessName 字段，noticeTypes 传全类型（与页面「全部」一致）
#   详情：GET  /bid-api/api/truelore-business-support/noauth/trans/trade/getByTradeId?id=<公告id>&noticeType=<类型>
#         招标公告正文在 data.biddingNotice；非招标公告正文在 data.projectPlanInfoDTO
#   直连即可访问（无反爬、无鉴权），无需登录、无需浏览器 Cookie。
#
# 浏览器兜底链（按你的要求）：requests 直连 → 无头浏览器（页内 fetch 同源调用）
#   → 有头浏览器（窗口移出屏幕）。前一档失败才启用后一档。
#
# 本地试跑：
#   python3 fetch.py --date-from 2026-12-16 --date-to 2026-12-17
#   python3 fetch.py --date-from 2026-12-16 --date-to 2026-12-17 --keywords 短信 话费
import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timezone

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "云梦泽（中国石油采购与招标网）"
SITE_HOME = "https://www.ymzec.com/bid/web-outportal/index.html"
API_BASE = "https://www.ymzec.com/bid-api/api/truelore-business-support/noauth/trans/trade"

# 「全部」页面的公告类型清单（与页面 noticeType=99 全选一致，2026-12-17 抓包确认）
ALL_NOTICE_TYPES = ["1", "2", "3", "4", "5", "6", "8", "9", "10", "15", "16", "17", "21", "22"]

# 公告类型编号 → 中文名。1/2/3/4/9 来自官方 getNoticeTypeConfigList，
# 5 实测为招标/采购异常（详情落在 tenderExceptionNotice），
# 15 实测为非招标采购公告（详情落在 projectPlanInfoDTO）。
# 其余编号未实测，不猜名，保留「类型N」由后续实测补齐。
NOTICE_TYPE_NAMES = {
    1: "采购公告", 2: "变更公告", 3: "中标候选人/拟成交结果公示",
    4: "中标/成交结果公告", 5: "招标/采购异常", 9: "中标/成交结果变更公告",
    15: "非招标采购公告",
}

# 采购方式代码 → 中文名（projectPlanInfoDTO.purchaseMode 与 biddingNotice.purchaseMode）
PURCHASE_MODE_NAMES = {
    "1": "公开招标", "2": "邀请招标", "3": "竞 价", "4": "谈判采购",
    "5": "询比采购", "6": "直接采购", "7": "竞价采购",
}

DEFAULT_KEYWORDS = ["短信", "话费", "物联网卡", "语音线路", "验证码"]
PAGE_SIZE = 20
MAX_PAGES = 10          # 每个关键词最多翻页数（每页20条，共200条上限）
DETAIL_DELAY = 1.2      # 详情接口间隔（秒），避免高频
LIST_DELAY = 1.5        # 列表翻页间隔（秒）

HEADERS = {
    "Content-Type": "application/json",
    "Origin": "https://www.ymzec.com",
    "Referer": SITE_HOME,
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
}

# 页内 fetch 的 JS（浏览器兜底档用：与站点同源，自动带 Cookie）
PAGE_FETCH_JS = """async (b) => {
    const r = await fetch('%s/pageEs', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try { return JSON.parse(t); } catch(e) { return {errCode: -1, raw: t.slice(0, 200)}; }
}""" % API_BASE


def _ms_to_datetime(ms):
    """毫秒时间戳 → 'YYYY-MM-DD HH:MM:SS'；空值返回空串。"""
    if not ms:
        return ""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).astimezone(
            timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError):
        return ""


def _ms_to_date(ms):
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000).date()
    except (ValueError, OSError):
        return None


def _page_es_body(keyword: str, page_num: int, from_ms: str = "", to_ms: str = "") -> dict:
    return {
        "pageNum": page_num,
        "pageSize": PAGE_SIZE,
        "businessName": keyword,
        "releaseStartTime": from_ms,
        "releaseEndTime": to_ms,
        "purchaseProjectType": "",
        "purchaseModes": [],
        "purchasePatternId": "",
        "tendererName": "",
        "noticeTypes": ALL_NOTICE_TYPES,
    }


def _detail_url(notice_id: str, notice_type) -> str:
    """详情页地址（浏览器可打开的人类阅读页）。"""
    return (f"{SITE_HOME}#/trade-info-detail?id={notice_id}"
            f"&noticeType={notice_type}&publishStatus=2&systemStatus")


def _build_record(list_row: dict, detail: dict | None, fetch_time: str) -> dict:
    """把列表行 + 详情接口数据组装成标准记录，字段口径对齐下游
    （match_keywords 读 title/list_excerpt；规则引擎读 title；
    record_builder 读 record_key/doc_type/deadline/region/purchase_com/agent 等）。"""
    notice_id = str(list_row.get("id") or list_row.get("noticeId") or "")
    notice_type = list_row.get("noticeType")
    title = str(list_row.get("businessName") or "").strip()

    release_ms = list_row.get("releaseTime")
    publish_dt = _ms_to_datetime(release_ms)
    publish_date = _ms_to_date(release_ms)

    # ── 详情字段 ──
    overview = ""
    buyer = ""
    agent = ""
    purchase_mode = ""
    get_deadline_ms = None
    bid_end_ms = None
    region = ""
    if detail:
        bn = detail.get("biddingNotice") or {}
        plan = detail.get("projectPlanInfoDTO") or {}
        exc = detail.get("tenderExceptionNotice") or {}
        results = detail.get("bidResultAnnounces") or []
        if bn.get("businessName"):
            # 招标采购公告
            overview = str(bn.get("projectOverview") or "").strip()
            buyer = str(bn.get("tendererName") or "").strip()
            agent = str(bn.get("tenderAgencyName") or "").strip()
            purchase_mode = (PURCHASE_MODE_NAMES.get(str(bn.get("purchaseMode") or ""))
                             or str(bn.get("purchaseMode") or ""))
            get_deadline_ms = bn.get("tenderDocGetEndTime")
            bid_end_ms = bn.get("bidEndTime")
        elif plan.get("planName"):
            # 非招标采购公告
            overview = str(plan.get("projectOverview") or "").strip()
            buyer = str(plan.get("projectUnitBureauLevelName") or "").strip()
            unit2 = str(plan.get("projectUnitSectionLevelName") or "").strip()
            if unit2:
                buyer = f"{buyer}/{unit2}" if buyer else unit2
            purchase_mode = (PURCHASE_MODE_NAMES.get(str(plan.get("purchaseMode") or ""))
                             or str(plan.get("purchaseModeName") or ""))
            region = str(plan.get("purchaseOrganizePlaceName") or "").strip()
        elif exc.get("businessName"):
            # 招标/采购异常公告（流标/废标/否决），只有失败原因等简要字段
            overview = str(exc.get("failReason") or exc.get("content") or "").strip()
            buyer = str(exc.get("purchaseProjectName") or "").strip()
        elif results:
            # 中标/成交结果公告：取第一个标段的招标人与中标人/中标价
            first = results[0] or {}
            buyer = str(first.get("tendererName") or "").strip()
            bidders = first.get("bidderForPlatFormDTOList") or []
            if bidders:
                winner = str(bidders[0].get("bidderName") or "").strip()
                price = str(bidders[0].get("winBidPrice") or "").strip()
                parts = [p for p in (f"中标人：{winner}" if winner else "",
                                      f"中标价：{price}元" if price else "") if p]
                overview = "；".join(parts)
            agent = str(first.get("tenderAgencyName") or "").strip()

    deadline = _ms_to_datetime(get_deadline_ms or bid_end_ms)

    doc_type = NOTICE_TYPE_NAMES.get(notice_type, f"类型{notice_type}")
    if not region:
        region = str(list_row.get("tendererName") or "").split(",")[0].strip() or "全国（未细分）"

    return {
        "title": title,
        "publish_date": publish_date.isoformat() if publish_date else "",
        "detail_url": _detail_url(notice_id, notice_type) if notice_id else SITE_HOME,
        "record_key": notice_id,
        "doc_type": doc_type,
        "region": region or "全国（未细分）",
        "deadline": deadline,
        "purchase_com": buyer or "未公布",
        "agent": agent or "未公布",
        "purchase_mode": purchase_mode or "未公布",
        "project_overview": overview,
        "list_excerpt": overview[:200],  # 项目概况供 15 词匹配补充信号
        "notice_type": notice_type,
        "source_site": SITE_NAME,
        "fetch_time": fetch_time,
    }


def _search_via_requests(keyword: str, max_pages: int, from_ms: str = "", to_ms: str = ""):
    """第一档：requests 直连接口（最快最稳，无浏览器开销）。"""
    import requests
    rows = []
    for cur in range(1, max_pages + 1):
        resp = requests.post(f"{API_BASE}/pageEs", headers=HEADERS,
                             json=_page_es_body(keyword, cur, from_ms, to_ms), timeout=20)
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        batch = data.get("list") or []
        if not batch:
            break
        rows.extend(batch)
        print(f"  [requests] 「{keyword}」第{cur}页 {len(batch)} 条 "
              f"接口总数 {data.get('totalCount')}", flush=True)
        if len(rows) >= int(data.get("totalCount") or 0):
            break
        time.sleep(LIST_DELAY)
    return rows


def _search_via_browser(keyword: str, max_pages: int, from_ms: str = "", to_ms: str = ""):
    """浏览器兜底档：无头优先，失败回退有头移屏。用页内 fetch 调同源接口。"""
    rows = []
    stats_mode = None
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "ymzec", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_HOME + "#/trade-info?noticeType=99&isbidding=all&tabKey=",
                              wait_until="domcontentloaded", timeout=45000)
                    time.sleep(6)
                    for cur in range(1, max_pages + 1):
                        res = page.evaluate(PAGE_FETCH_JS,
                                            json.dumps(_page_es_body(keyword, cur,
                                                                     from_ms, to_ms),
                                                       ensure_ascii=False))
                        data = (res or {}).get("data") or {}
                        batch = data.get("list") or []
                        if not batch:
                            break
                        rows.extend(batch)
                        print(f"  [{mode_name}] 「{keyword}」第{cur}页 {len(batch)} 条 "
                              f"接口总数 {data.get('totalCount')}", flush=True)
                        if len(rows) >= int(data.get("totalCount") or 0):
                            break
                        time.sleep(LIST_DELAY)
                    stats_mode = mode_name
                    break
            except Exception as e:
                print(f"  [{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats_mode is None:
        raise RuntimeError("云梦泽：直连与浏览器两种方式均失败，抓取中止")
    return rows


def _fetch_detail_requests(notice_id: str, notice_type) -> dict | None:
    """requests 直连详情接口。失败返回 None（调用方降级用列表数据）。"""
    import requests
    try:
        resp = requests.get(
            f"{API_BASE}/getByTradeId",
            headers=HEADERS,
            params={"id": notice_id, "noticeType": notice_type},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json().get("data") or {}
    except Exception as e:
        print(f"  详情接口失败 id={notice_id}: {str(e)[:100]}，降级用列表字段", flush=True)
        return None


def fetch(date_from: str, date_to: str, keywords: list | None = None) -> list:
    """抓取 [date_from, date_to] 窗口内、关键词搜索命中的公告，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    keywords = keywords or DEFAULT_KEYWORDS

    # 接口支持发布时间过滤（毫秒时间戳，实测生效）：窗口内搜索，避免白翻历史页
    from_ms = f"{int(datetime(df.year, df.month, df.day).timestamp() * 1000)}"
    to_dt = datetime(dt.year, dt.month, dt.day, 23, 59, 59)
    to_ms = f"{int(to_dt.timestamp() * 1000)}"

    records = []
    seen_ids = set()
    for kw in keywords:
        # 第一档 requests 直连，异常则第二档浏览器（无头→有头移屏）
        try:
            rows = _search_via_requests(kw, MAX_PAGES, from_ms, to_ms)
        except Exception as e:
            print(f"  [requests] 「{kw}」直连失败: {str(e)[:120]}，转浏览器档", flush=True)
            rows = _search_via_browser(kw, MAX_PAGES, from_ms, to_ms)

        for row in rows:
            notice_id = str(row.get("id") or row.get("noticeId") or "")
            if not notice_id or notice_id in seen_ids:
                continue
            publish_date = _ms_to_date(row.get("releaseTime"))
            if not in_window(publish_date, df, dt):
                continue
            seen_ids.add(notice_id)
            detail = _fetch_detail_requests(notice_id, row.get("noticeType"))
            records.append(_build_record(row, detail, fetch_time))
            time.sleep(DETAIL_DELAY)
        print(f"「{kw}」窗口内累计 {len(records)} 条", flush=True)

    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    parser.add_argument("--keywords", nargs="*", default=DEFAULT_KEYWORDS,
                        help="搜索关键词列表，默认内置五个业务词")
    args = parser.parse_args()
    records = fetch(args.date_from, args.date_to, args.keywords)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：抓到 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
