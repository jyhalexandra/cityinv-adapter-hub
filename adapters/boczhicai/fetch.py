# -*- coding: utf-8 -*-
# 中银智采平台（ctpch.fmscop.bankofchina.com）适配器
# —— 列表抓取型（A型，纯 HTTP 直调，零浏览器依赖）
#
# 站点侦察结论（2026-12-17 探针实测，证据齐全）：
#   1. 前端是 Vue SPA（hash 路由 #/first-page），列表数据走匿名 JSON 接口，
#      无 WAF / 无验证码 / 无频控（连打 20+ 次全部 200）。无需浏览器。
#   2. 【接口】银行网关固定报文格式：请求体 = {"reqBody": 业务参数, "reqHeader": 固定头}
#      完整路径必须带系统码前缀 C08411SUP000（缺前缀报 EKHCE005 网关异常）：
#        集中采购专区(purchase1)：POST /pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeByType
#        分散采购专区(purchase2)：POST /pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNotice
#        详情：                   POST /pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeDetail
#   3. 【A型实锤·日期真过滤】createTime="起 00:00:00" + ts="止 23:59:59"
#      带时分秒时服务端真过滤（全量 1911 → 三天窗 8 条）；不带时分秒参数被忽略。
#      前端源码 sosoClickFn 同款口径：modifyTime[0]→createTime，modifyTime[1]→ts。
#   4. 【发布日期】列表行自带 ancmAncDt（"YYYY-MM-DD HH:MM:SS"），无需进详情。
#      类型 noticeType：1=采购公告 2=结果公示 3=结果公告（对齐站方下拉三项）。
#   5. 【orgType】1=总行 2=分行 3=综合经营公司及境外机构（恒 0 条，跳过）。
#      集中/分散两个专区都各抓 orgType 1+2 两遍。
#   6. 【总条数】集中全量 1911 / 分散全量 703（截至 2026-12-17）。
#      pageSize=50 放行；窗口翻页由服务端完成，早停用「本页零条入窗」。
#   7. 【详情】getNoticeDetail 传 {"pkNotice": id, "noticeType": 类型}，
#      正文在 ancmCntnt（HTML，首条实测 17775 字符）；附件引用 ancmAttached。
#      详情页地址（浏览器口径）：
#        集中/分散通用 #/first-page/detail?noticeType=<n>&pkNotice=<id>&purchaseType=0&page=1
#   8. 【TLS 坑】银行老网关要求 legacy renegotiation：Python 侧必须
#      CTX.options |= 0x4（SSL_OP_LEGACY_SERVER_CONNECT），否则握手即断。
#   9. 【报文头】reqHeader 照抄前端 365c 模块：globalSerNo = "C084110647U5A"
#      + 当天时间戳 + 7 位随机数；apiCode = 接口路径 /v1 之后的部分（≤50 字符）。
#  10. 筛选条件对齐截图：类型/地区/关键字全空，抓全量列表，
#      15 词命中交给链路第二道门（match_keywords），适配器本身不做词匹配。
import argparse
import json
import os
import random
import ssl
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "中银智采平台"
BASE = "https://ctpch.fmscop.bankofchina.com"
API_LIST_JZ = BASE + "/pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeByType"   # 集中
API_LIST_FS = BASE + "/pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNotice"         # 分散
API_DETAIL  = BASE + "/pcm/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeDetail"
DETAIL_URL_TMPL = BASE + "/#/first-page/detail?noticeType={ntype}&pkNotice={pk}&purchaseType=0&page=1"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# TLS：银行老网关要求放行 legacy renegotiation，缺了这个握手直接断
CTX = ssl.create_default_context()
CTX.options |= 0x4  # SSL_OP_LEGACY_SERVER_CONNECT

PAGE_SIZE = 50      # 服务端放行 50（实测 50 条/页正常返回）
MAX_PAGES = 60      # 单通道单窗口翻页上限（窗口 8 条量级，余量充足）
PAGE_SLEEP = 1.0    # 页间间隔秒（无频控，保持礼貌低频）
REQ_TIMEOUT = 40    # 单请求超时秒

_NOTICE_TYPE_NAMES = {"1": "采购公告", "2": "结果公示", "3": "结果公告"}


def _serial() -> str:
    # 照抄前端 365c 模块：C084110647U5A + 当天时间 + 7 位随机数字
    now = datetime.now()
    return ("C084110647U5A" + now.strftime("%Y%m%d%H%M%S")
            + "".join(str(random.randint(0, 9)) for _ in range(7)))


def api_post(url: str, body: dict, need_data_key: bool = True) -> dict:
    # 银行网关固定报文：reqBody 业务参数 + reqHeader 固定头。
    # 列表接口 respBody = {"data": [...], "totalRecord": N}；
    # 详情接口 respBody 字段平铺（ancmCntnt 等，无 data 键）→ 传 need_data_key=False。
    # 非 200 / JSON 解析失败 / respBody 结构不符就地崩溃（fast-fail）。
    api_code = url.split("/v1")[-1][1:][:50]
    payload = {
        "reqBody": body,
        "reqHeader": {
            "formatVer": "01", "globalSerNo": _serial(),
            "txnSerNo": "10000000000000000000",
            "requestTime": datetime.now().strftime("%Y%m%d %H:%M:%S.000"),
            "callCode": "A084110647U5A", "channelCode": "000100",
            "entityCode": "003", "targetSerCode": "C08411GWG100",
            "apiCode": api_code, "apiVer": "v1",
            "branchNo": "", "shardingType": "09", "shardingKey": "",
            "msgLvl": "1", "msgStatus": "1", "zipMethod": "01",
            "encryptFlag": "1", "encryptKeyVer": "0", "initialVector": "",
            "reserveField": "",
        },
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": UA,
                 "Referer": BASE + "/", "Origin": BASE, "token": ""},
        method="POST")
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT, context=CTX) as r:
        data = json.loads(r.read().decode("utf-8"))
    rb = data.get("respBody")
    if not isinstance(rb, dict) or (need_data_key and "data" not in rb):
        raise RuntimeError(f"{SITE_NAME} 接口返回异常：{json.dumps(data, ensure_ascii=False)[:300]}")
    return rb


def list_one_channel(api_url: str, org_type: str, date_from: str, date_to: str,
                     label: str) -> list:
    # 单通道抓取：orgType 固定，服务端日期过滤（createTime 起 / ts 止，带时分秒），
    # 翻页到「本页零条入窗」即停（排序为发布时间倒序，与管线早停口径一致）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    for page_no in range(1, MAX_PAGES + 1):
        rb = api_post(api_url, {
            "orgType": org_type, "pageSize": PAGE_SIZE, "pageNo": page_no,
            "ancmAncDt": "", "ancmHdlnCntnt": "", "noticeType": "",
            "areaCode": "",
            # 服务端真过滤的关键：起止必须带时分秒（不带会被整体忽略）
            "createTime": date_from + " 00:00:00",
            "ts": date_to + " 23:59:59",
        })
        rows = rb.get("data") or []
        total = rb.get("totalRecord")
        if not rows:
            break
        in_window = 0
        for t in rows:
            pub = parse_date(t.get("ancmAncDt"))
            if pub is None or not (df <= pub <= dt):
                continue  # 窗口外如实丢弃（服务端已过滤，此层为保险）
            rid = str(t.get("pkNotice") or "")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            ntype = str(t.get("noticeType") or "").strip()
            title = str(t.get("ancmHdlnCntnt") or "").strip()
            records.append({
                "title": title,
                "publish_date": pub.isoformat(),
                "publish_datetime": str(t.get("ancmAncDt") or "").strip(),
                "detail_url": DETAIL_URL_TMPL.format(
                    ntype=urllib.parse.quote(ntype), pk=urllib.parse.quote(rid)),
                "record_key": rid,
                "doc_type": _NOTICE_TYPE_NAMES.get(ntype, ntype),
                "notice_type_raw": ntype,
                "channel": label,          # 集中采购 / 分散采购
                "org_type": "总行" if org_type == "1" else "分行",
                "region": "",              # 列表层无地区字段，按管线口径留空
                "list_excerpt": "",
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            in_window += 1
        print(f"  {label} orgType={org_type} 第{page_no}页 {len(rows)} 条 "
              f"总数{total} 窗口内累计 {len(records)}", flush=True)
        if in_window == 0:
            break
        if len(rows) < PAGE_SIZE:   # 不足一页 = 已到末页
            break
        time.sleep(PAGE_SLEEP)
    return records


def fetch(date_from: str, date_to: str) -> list:
    # 抓 [date_from, date_to] 窗口内两个专区的全量公告（服务端日期过滤）。
    # 集中采购（getNoticeByType）与分散采购（getNotice）各抓总行+分行两遍，
    # pkNotice 全局去重；不做词匹配，15 词命中交给链路第二道门。
    all_records = []
    seen = set()
    channels = [
        (API_LIST_JZ, "集中采购"),
        (API_LIST_FS, "分散采购"),
    ]
    for api_url, label in channels:
        for org_type in ("1", "2"):
            rows = list_one_channel(api_url, org_type, date_from, date_to, label)
            for r in rows:
                if r["record_key"] in seen:
                    continue
                seen.add(r["record_key"])
                all_records.append(r)
    print(f"  {SITE_NAME} stats：两专区四通道窗口内去重合计 {len(all_records)} 条",
          flush=True)
    return all_records


def fetch_detail_text(record_key: str, notice_type: str = "1") -> str:
    # 详情接口取正文 HTML → 纯文本（详情补全与人工核验用；失败抛异常由调用方处理）。
    rb = api_post(API_DETAIL, {"pkNotice": record_key, "noticeType": notice_type},
                  need_data_key=False)
    html = rb.get("ancmCntnt") or ""
    if not html:
        return ""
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
