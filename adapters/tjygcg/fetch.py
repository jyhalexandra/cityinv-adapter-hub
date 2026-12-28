# -*- coding: utf-8 -*-
# 天津阳光采购服务平台（cgo.tpre.cn/cgo-portal-view/procurement/index）适配器
# 站型：A 列表抓取型。Vue SPA，列表走纯 HTTP GET 公开接口，无鉴权、无瑞数/WAF，
#       urllib 直连可达（本机无头浏览器探针实证，接口响应带 publicTime 发布日期）。
# 列表接口：/cgo-portal-service/biz/full-site-search/anmuas/purchase/notice/page
#   参数：current(页码)、size(每页条数，实测 200 有效)、tender=true(招标采购页签)、
#         keyword(搜索框，留空=全部)、startDate/endDate(公告时间 YYYY-MM-DD，真过滤)、
#         orderBy/sortord(排序，可空)
#   响应：data.records[]{pkId, noticeTitle, publicTime, purchaseCode, noticeType,
#         purchaseNoticeType, purchaseType, source, ...}，data.total、data.pages
# 截图筛选条件对应：来源平台全部、公告类型全部、公告时间全部（日期由窗口给定）、
#         招标采购页签(tender=true)，搜索框留空(keyword='')。
# 详情：/cgo-portal-service/biz/purchase/notice/anmuas/details?pkId=<pkId>，
#       返回 noticeDetail HTML 正文；详情页 URL 为
#       /cgo-portal-view/procurementDetail?pkId=<pkId>（无头可渲染正文）。
# 15 词命中与规则初审由链路第二道门负责，本适配器只按日期窗口抓全量列表，不做词匹配。
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

# 仓库内：本文件在 adapters/tjygcg/，上三层到仓库根
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "天津阳光采购服务平台"
BASE = "https://cgo.tpre.cn"
LIST_API = BASE + "/cgo-portal-service/biz/full-site-search/anmuas/purchase/notice/page"
DETAIL_PAGE = BASE + "/cgo-portal-view/procurementDetail"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SIZE = 200          # 每页条数（前端分页控件上限即 200）
INTERVAL = 0.4      # 请求间隔秒数（站点无频控，礼貌间隔）
PAGE_TIMEOUT = 30
MAX_PAGES = 60      # 单班次翻页兜底上限（近几天窗口远用不满）

# purchaseNoticeType → 中文公告类型（子表分流与 R1 判定依据）
NOTICE_TYPE_CN = {
    "PURCHASE_NOTICE": "采购公告",
    "PURCHASE_PLAN": "采购计划",
    "QUALIFICATION_NOTICE": "资格预审公告公示",
    "MODIFY_NOTICE": "变更公告",
    "CANDIDATE_NOTICE": "候选人公示",
    "BIDDER_NOTICE": "中标公示",
    "OTHER_NOTICE": "异常",
}


def http_get_json(url: str) -> dict:
    """GET 一个 JSON 接口；业务码非 success 就地崩溃（fast-fail）。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=PAGE_TIMEOUT) as resp:
        body = json.loads(resp.read().decode("utf-8", "ignore"))
    if body.get("businessCode") != "success":
        raise RuntimeError(f"列表接口业务码异常：{body.get('businessCode')} {url}")
    return body["data"]


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内招标采购页签的全量公告列表。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    if df > dt:
        raise ValueError("date_from must not be after date_to")
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    seen = set()
    records = []
    stats = {"mode": "http_direct", "api": LIST_API, "tender": True,
             "startDate": date_from, "endDate": date_to, "pages": []}

    total = None
    pages = 1
    for current in range(1, MAX_PAGES + 1):
        qs = urllib.parse.urlencode({
            "current": current, "size": SIZE, "tender": "true",
            "keyword": "", "startDate": date_from, "endDate": date_to,
            "orderBy": "", "sortord": "",
            "_unique": int(time.time() * 1000),
        })
        data = http_get_json(f"{LIST_API}?{qs}")
        if total is None:
            total = data.get("total")
            pages = data.get("pages") or 1
        rows = data.get("records") or []
        in_win = 0
        for x in rows:
            pk = str(x.get("pkId") or "")
            pub = parse_date(str(x.get("publicTime") or "")[:10])
            if not pk or pub is None or not (df <= pub <= dt):
                continue
            if pk in seen:
                continue
            seen.add(pk)
            notice_code = str(x.get("purchaseNoticeType") or "")
            doc_type = NOTICE_TYPE_CN.get(notice_code, notice_code)
            records.append({
                "title": str(x.get("noticeTitle") or "").strip(),
                "publish_date": pub.isoformat(),
                "detail_url": f"{DETAIL_PAGE}?pkId={urllib.parse.quote(pk)}",
                "record_key": pk,
                "doc_type": doc_type,
                "category": doc_type,
                "notice_type_code": notice_code,
                "purchase_code": str(x.get("purchaseCode") or ""),
                "source_platform": str(x.get("source") or ""),
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            in_win += 1
        stats["pages"].append({"current": current, "rows": len(rows), "in_window": in_win})
        print(f"  {SITE_NAME} 第{current}/{pages}页 {len(rows)} 条，窗口内 {in_win} 条，累计 {len(records)}", flush=True)
        if current >= pages or not rows:
            break
        time.sleep(INTERVAL)

    stats["total"] = total
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch_stats.json"),
              "w", encoding="utf-8") as f:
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
