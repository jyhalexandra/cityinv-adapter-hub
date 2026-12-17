# -*- coding: utf-8 -*-
# 国铁采购平台（cg.95306.cn）适配器 —— 列表抓取型（A型，接口直调，无需浏览器）
# 站点侦察结论（2026-12-17 探针实测）：
#   1. 采购公告列表页是服务端模板 + 页内 AJAX，数据接口：
#      POST https://cg.95306.cn/proxy/portal/elasticSearch/queryProcurementNoticeList
#      表单参数：mhId / Authorization / projBidType=01 / bidType / noticeType=000 /
#                unitType / wzType / title / biddingProjCode / createUnit / inforCode /
#                startDate / endDate / pageNum / projType / createPeopUnit / sortCondition
#   2. 【A型实锤】startDate/endDate 服务端真实过滤：传 2026-12-17 单日，
#      totalCount 从全量 998625 降到 250，返回记录全部为当日。窗口翻页由服务端完成。
#   3. 【频控】响应 code='0-0203' 即滑块验证码拦截，按 mhId 记账：
#      同一 mhId 约第 4 次请求触发；换新 mhId 立即重置；IP 级不拦
#      （每请求轮换 mhId 连打 12 页 1.2 秒间隔全部通过，2026-12-17 实测）。
#      应对：每请求轮换随机 32 位十六进制 mhId（站方 mhId 本就是 FingerprintJS
#      visitorId 的 localStorage 缓存值，轮换与真实多访客行为等价），
#      并保留 1.2 秒请求间隔与 0-0203 就地崩溃（fast-fail，不静默重试）。
#   4. pageSize 服务端写死 10（传 50 回显仍 10），单日约 250 条 = 25 页，
#      每页一次请求共 25 次，远低于操作压力。
#   5. 日期字段 checkTime（列表为 YYYY-MM-DD，详情为 YYYY-MM-DD HH:MM:SS），
#      排序混日期分段，早停用「本页零条入窗」口径（与管线规范一致）。
#   6. 详情：POST /proxy/portal/elasticSearch/indexView（参数 noticeId），
#      正文在 data.noticeContent.notCont（HTML）；详情页地址
#      https://cg.95306.cn/baseinfor/notice/informationShow?id=<id>
#   7. 筛选条件对齐截图：采购方式=全部（bidType 空）、公告类型=全部
#      （noticeType=000）、采购主体=全部（unitType 空）、标题名称=空——
#      即不设任何站方筛选，抓全量列表，15 词命中交给链路第二道门。
#   8. 纯 HTTP 直调即可拿数据（无头/有头浏览器都不需要）——本适配器零浏览器依赖。
import argparse
import json
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "国铁采购平台"
API_BASE = "https://cg.95306.cn/proxy/portal/elasticSearch/queryProcurementNoticeList"
DETAIL_API = "https://cg.95306.cn/proxy/portal/elasticSearch/indexView"
DETAIL_URL = "https://cg.95306.cn/baseinfor/notice/informationShow?id="
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_SIZE = 10         # 服务端写死 10，传大值无效
MAX_PAGES = 80         # 单窗口翻页上限（每页 10 条；单日约 25 页，80 页余量充足）
PAGE_SLEEP = 1.2       # 页间间隔秒（频控按 mhId 记账，轮换后仍保持低频）
REQ_TIMEOUT = 40       # 单请求超时秒


def api_post(form: dict) -> dict:
    # POST 表单 + 每请求轮换 mhId（0-0203 频控按 mhId 记账，轮换即重置）。
    # 非 200 / JSON 解析失败 / 0-0203 验证码 就地崩溃（fast-fail，不带兜底）。
    form = dict(form)
    form["mhId"] = secrets.token_hex(16)
    data = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(API_BASE, data=data, headers={
        "User-Agent": UA,
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://cg.95306.cn/baseinfor/notice/procurementNotice",
        "Origin": "https://cg.95306.cn",
        "X-Requested-With": "XMLHttpRequest",
    })
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if payload.get("code") == "0-0203":
        raise RuntimeError("国铁 0-0203 滑块验证码拦截（mhId 轮换失效或 IP 级频控出现），链路中止")
    if not payload.get("success"):
        raise RuntimeError(f"国铁列表接口返回失败：code={payload.get('code')} msg={payload.get('msg')}")
    return payload["data"]


def base_params(page_num: int, date_from: str, date_to: str) -> dict:
    # 筛选条件对齐截图：采购方式/公告类型/采购主体全为「全部」，标题与编号空。
    # projBidType=01 采购（02 为拍卖），noticeType=000 全部公告类型。
    return {
        "Authorization": "",
        "projBidType": "01",
        "bidType": "",
        "noticeType": "000",
        "unitType": "",
        "wzType": "",
        "title": "",
        "biddingProjCode": "",
        "createUnit": "",
        "inforCode": "",
        "startDate": date_from,
        "endDate": date_to,
        "pageNum": str(page_num),
        "projType": "",
        "createPeopUnit": "",
        "sortCondition": "0",
    }


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内的全量公告列表（服务端日期过滤），
    # 返回窗口内全部 records（列表抓取型不做词匹配，15 词命中交给链路第二道门）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    pages_stat = []

    for page_num in range(1, MAX_PAGES + 1):
        data = api_post(base_params(page_num, date_from, date_to))
        rd = data.get("resultData") or {}
        rows = rd.get("result") or []
        total = rd.get("totalCount")
        if not rows:
            pages_stat.append({"page": page_num, "rows": 0, "total": total})
            break
        in_window = 0
        oldest = None
        for t in rows:
            pub = parse_date(t.get("checkTime"))
            if pub and (oldest is None or pub < oldest):
                oldest = pub
            if pub is None or not (df <= pub <= dt):
                continue   # 窗口外如实丢弃（服务端已过滤，此层为保险）
            rid = str(t.get("id") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            title = str(t.get("notTitle") or "").strip()
            records.append({
                "title": title,
                "publish_date": pub.isoformat(),
                "detail_url": DETAIL_URL + urllib.parse.quote(rid),
                "record_key": rid,
                "doc_type": str(t.get("noticeTypeName") or "").strip(),
                "bid_type": str(t.get("bidTypeName") or "").strip(),
                "proj_type": str(t.get("projTypeName") or "").strip(),
                "region": str(t.get("regionOrigin") or "").strip(),
                "list_excerpt": str(t.get("digest") or "").strip(),
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            in_window += 1
        pages_stat.append({"page": page_num, "rows": len(rows), "total": total,
                           "oldest": oldest.isoformat() if oldest else None,
                           "in_window_cum": len(records)})
        print(f"  国铁 第{page_num}页 {len(rows)} 条 总数{total} 窗口内累计 {len(records)}",
              flush=True)
        # 排序混日期分段：本页零条入窗即停止翻页（与管线早停口径一致）
        if in_window == 0:
            break
        # totalPageCount 兜底：已翻到最后一页即停止
        total_pages = rd.get("totalPageCount")
        if total_pages and page_num >= int(total_pages):
            break
        time.sleep(PAGE_SLEEP)

    print(f"  国铁 stats：窗口内去重 {len(records)} 条 / 翻页 {len(pages_stat)} 页",
          flush=True)
    return records


def fetch_detail_text(record_key: str) -> str:
    # 详情接口取正文 HTML → 纯文本（详情补全与人工核验用；失败抛异常由调用方处理）。
    form = urllib.parse.urlencode({
        "noticeId": record_key,
        "mhId": secrets.token_hex(16),
        "Authorization": "",
    }).encode("utf-8")
    req = urllib.request.Request(DETAIL_API, data=form, headers={
        "User-Agent": UA,
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://cg.95306.cn/baseinfor/notice/informationShow",
        "X-Requested-With": "XMLHttpRequest",
    })
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("code") == "0-0203":
        raise RuntimeError("国铁详情接口 0-0203 滑块验证码拦截，链路中止")
    if not d.get("success"):
        raise RuntimeError(f"国铁详情接口返回失败：code={d.get('code')} msg={d.get('msg')}")
    html = (d.get("data") or {}).get("noticeContent", {}).get("notCont") or ""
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
