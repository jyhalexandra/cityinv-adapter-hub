# -*- coding: utf-8 -*-
# 西南联合产权交易所阳光采购平台（swueecg.com）适配器 —— 列表抓取型（A型，接口直调，零浏览器依赖）
# 站点侦察结论（2026-12-17 探针实测）：
#   1. 前端是 Vue SPA（blade 框架），公告数据全走公开 JSON 接口：
#      列表  POST https://swueecg.com/api/purchasing/search   （JSON 体，综合查询页同款）
#      详情  GET  https://swueecg.com/api/purchasing/detail?id=<uuid>&searchType=<列表行的 noticeType 值>
#      详情页地址（浏览器可读）  https://swueecg.com/#/purchase/tradeDetail?id=<uuid>&activeIndex=3&noticeTypes=<noticeType>
#   2. 【必带头】Client-Id: swuee（前端 axios 拦截器统一注入；缺失报
#      {"code":500,"msg":"客户端请求未授权"}）——2026-12-17 实测定位。
#   3. 【A型实锤】startDate 服务端真实过滤（格式 "YYYY-MM-DD 00:00:00"，仅下沿 ≥ 语义，
#      无上沿参数）：传 2026-12-17 → total=214；传 2026-12-16 → total=421；不传 → total=111005。
#      上沿由本地 recTime 闭区间过滤完成。
#   4. 【size 写死 20】传 50/200 均只回 20 条；分页 current 正常，排序 recTime 严格倒序。
#      早停口径：本页最早 recTime 早于窗口下沿即停（服务端只保下沿，倒序翻页
#      先经过「今天的」新记录再到窗口段，仅凭零入窗停会把前日段漏掉——
#      12-16 单日回验 0 条实测踩坑后修正）。
#   5. 列表行自带发布时间 recTime（YYYY-MM-DD HH:MM:SS）；另有 startTime/enrollEndTime/openTime。
#      record_key = id（uuid）。公告类型 noticeType（GKZBGG/BXGG/GZGG/ZBHXRGS…）+
#      searchType（NON_ZBGG/NON_ZBHXRGG/NON_CQBYGG…）双字段原样保留。
#   6. 详情：GET /api/purchasing/detail?id=<uuid>&searchType=<noticeType 值>（2026-12-17 实测
#      searchType=BXGG 命中；传列表 searchType 前缀 NON_ZBGG 反而 500——细节以详情页
#      路由 query.noticeTypes=列表行 noticeType 为准）。正文 data.publishData.content
#      （HTML，样例 4.5 万字符），另带 bid_call_budget 预算 / bid_call_tender_end 报名截止 /
#      purchaser_mode 采购方式 / buyer_name 联系人 / proj_number 项目编号。
#   7. 反爬：纯 HTTP 直连可通，无 WAF、无验证码、无 Cookie 校验；连续 8 次请求未触发频控。
#      保持 1.2 秒请求间隔作礼貌低频。
#   8. 筛选条件对齐截图：全部栏目（purchasingType/searchType/purchaserMode 均空 = 不设筛选，
#      关键词 key 空），抓全量列表，15 词命中交给链路第二道门。
#   9. 纯 HTTP 直调即可拿数据——本适配器零浏览器依赖（与国铁/贵州同型）。
import argparse
import json
import os
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "西南联合产权交易所阳光采购平台"
API_BASE = "https://swueecg.com/api/purchasing/search"
DETAIL_API = "https://swueecg.com/api/purchasing/detail"
DETAIL_URL_TPL = "https://swueecg.com/#/purchase/tradeDetail?id={id}&activeIndex=3&noticeTypes={nt}"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_SIZE = 20         # 服务端写死 20（传大值无效，2026-12-17 实测）
MAX_PAGES = 120        # 单窗口翻页上限（每页 20 条；单日约 11 页，120 页余量充足）
PAGE_SLEEP = 1.2       # 页间间隔秒（无频控实测，仅礼貌低频）
REQ_TIMEOUT = 40       # 单请求超时秒

HEADERS = {
    "User-Agent": UA,
    "Content-Type": "application/json",
    "Client-Id": "swuee",          # 前端拦截器注入的必带头，缺它报「客户端请求未授权」
    "Referer": "https://swueecg.com/",
    "Origin": "https://swueecg.com",
}

# 列表 noticeType → 中文名（前端 app.js 内 noticeNatureList/filters 映射还原，未知值不猜名）
NOTICE_TYPE_NAMES = {
    "GKZBGG": "公开招标公告", "YBZBGG": "邀请招标公告", "ZBGG1": "招标预审公告",
    "ZBGG2": "采购公告", "ZBGG": "采购公告", "CQBYGG": "澄清补遗公告",
    "ZBHXRGG": "中标候选人公示", "ZBHXRGS": "中标候选人公示",
    "JGGG": "结果公告", "ZJYCGG": "终结（异常）公告", "JJGG": "竞价公告",
    "BXGG": "询比采购公告", "GZGG": "更正公告",
}

# 采购方式代码 → 中文名（前端 app.js formatPurchaserMode 映射还原）
PURCHASE_MODE_NAMES = {
    "1": "公开招标", "2": "邀请招标", "3": "谈判采购", "24": "谈判采购",
    "4": "询价采购", "5": "询价采购", "10": "询价采购", "6": "直接采购",
    "25": "直接采购", "7": "框架协议采购", "8": "竞争性谈判", "9": "单一来源采购",
    "11": "竞争性磋商", "14": "遴选公告", "15": "公开比选", "16": "其他项目",
    "17": "网络竞价", "18": "库内直接比价", "20": "竞价采购", "1017": "竞价采购",
    "22": "库内竞价采购", "21": "库内谈判采购", "23": "询比采购",
    "1003": "库内综合比选", "1004": "询比采购", "jtnbcgflag": "集团内部采购",
}

_TAG_RE = re.compile(r"<[^>]+>")


def api_post(body: dict) -> dict:
    # POST JSON + 必带头。非 200 / code!=200 / JSON 解析失败就地崩溃（fast-fail，不带兜底）。
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(API_BASE, data=data, headers=HEADERS, method="POST")
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if payload.get("code") != 200:
        raise RuntimeError(f"西南联交所列表接口返回失败：code={payload.get('code')} msg={payload.get('msg')}")
    return payload.get("data") or {}


def list_body(page_num: int, start_date: str) -> dict:
    # 筛选条件对齐截图：全部栏目全为空（不设站方筛选），startDate 传窗口起点 0 点。
    # key 空 = 不带关键词（15 词命中交给链路第二道门，适配器不做词匹配）。
    return {
        "purchasingType": "",
        "purchaserMode": "",
        "defineBidType": "",
        "agentName": "",
        "searchType": "",
        "startDate": start_date,
        "size": PAGE_SIZE,
        "current": page_num,
        "key": "",
    }


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内的全量公告列表（服务端日期过滤 + 本地闭区间兜底），
    # 返回窗口内全部 records（列表抓取型不做词匹配，15 词命中交给链路第二道门）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    pages_stat = []

    start_date = f"{date_from} 00:00:00"
    for page_num in range(1, MAX_PAGES + 1):
        data = api_post(list_body(page_num, start_date))
        rows = data.get("records") or []
        total = data.get("total")
        if not rows:
            pages_stat.append({"page": page_num, "rows": 0, "total": total})
            break
        in_window = 0
        oldest = None
        for t in rows:
            pub = parse_date(t.get("recTime"))
            if pub and (oldest is None or pub < oldest):
                oldest = pub
            if pub is None or not (df <= pub <= dt):
                continue   # 窗口外如实丢弃（服务端已过滤，此层为兜底）
            rid = str(t.get("id") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            nt = str(t.get("noticeType") or "").strip()
            mode_code = str(t.get("purchasingMode") or "").strip()
            records.append({
                "title": str(t.get("title") or "").strip(),
                "publish_date": pub.isoformat(),
                "detail_url": DETAIL_URL_TPL.format(id=rid, nt=nt),
                "record_key": rid,
                "doc_type": NOTICE_TYPE_NAMES.get(nt, nt or "未公布"),
                "notice_type_raw": nt,
                "search_type_raw": str(t.get("searchType") or "").strip(),
                "project_name": str(t.get("projectName") or "").strip(),
                "project_code": str(t.get("projectCode") or "").strip(),
                "buyer": str(t.get("companyName") or "").strip(),
                "purchase_mode": PURCHASE_MODE_NAMES.get(mode_code, mode_code or "未公布"),
                "enroll_end_time": str(t.get("enrollEndTime") or "").strip(),
                "open_time": str(t.get("openTime") or "").strip(),
                "region": "西南地区（未细分）",
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            in_window += 1
        pages_stat.append({"page": page_num, "rows": len(rows), "total": total,
                           "oldest": oldest.isoformat() if oldest else None,
                           "in_window_cum": len(records)})
        print(f"  西南联交所 第{page_num}页 {len(rows)} 条 总数{total} 窗口内累计 {len(records)}",
              flush=True)
        # 排序严格倒序 + 服务端下沿过滤（≥startDate）：
        #   本页「零条入窗」分两种情形，处理不同：
        #   a) 页内记录仍新于窗口下沿（oldest > date_to 不成立但 oldest >= df）——
        #      说明还在「窗口上限之前」的新记录段（date_to 之后到现在），继续翻；
        #   b) 页内最早记录已早于窗口下沿（oldest < df）——窗口已翻穿，停止。
        #   仅凭零入窗就停会把「前日发布」的记录整段漏掉（12-16 单日回验 0 条实测踩坑）。
        if oldest is not None and oldest < df:
            break
        # 已翻过服务端总数即停止
        if total is not None and page_num * PAGE_SIZE >= int(total):
            break
        time.sleep(PAGE_SLEEP)

    print(f"  西南联交所 stats：窗口内去重 {len(records)} 条 / 翻页 {len(pages_stat)} 页",
          flush=True)
    return records


def fetch_detail(record_key: str, notice_type: str = "") -> dict:
    # 详情接口取结构化字段（详情补全与人工核验用；失败抛异常由调用方处理）。
    # searchType 参数取列表行 noticeType 原值（2026-12-17 实测 BXGG 命中 200）。
    query = urllib.parse.urlencode({"id": record_key, "searchType": notice_type,
                                    "n": "0.1"})
    req = urllib.request.Request(f"{DETAIL_API}?{query}", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if payload.get("code") != 200:
        raise RuntimeError(f"西南联交所详情接口返回失败：code={payload.get('code')} msg={payload.get('msg')}")
    return payload.get("data") or {}


def fetch_detail_text(record_key: str, notice_type: str = "") -> str:
    # 详情正文 HTML → 纯文本（bs4 去标签；publishData.content 为整段公告正文）。
    d = fetch_detail(record_key, notice_type)
    pd = d.get("publishData") or {}
    html = str(pd.get("content") or "")
    if not html:
        return ""
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "lxml").get_text("\n", strip=True)


def main():
    import urllib.parse  # noqa: F401  (fetch_detail 内使用)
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
