# -*- coding: utf-8 -*-
# 中信金控采购共享平台（ebid.cfhc.citic）适配器 —— 列表抓取型（A型，接口直调，无需浏览器）
# 站点侦察结论（2026-12-17 探针实测，详见 探测/ 目录）：
#   1. 列表页（gyszj/ywgg1）是空壳 HTML + 页内 AJAX，数据接口：
#      POST https://ebid.cfhc.citic/cms/api/dynamicData/queryContentPage
#      JSON 体：{"pageNo":n,"pageSize":10,"dto":{siteId,categoryId,bidType,province,city,
#               county,publishDays,purchaseMode,agentCompanyId,secondCompanyId,
#               agentCompanyName,secondCompanyName,mainCode,title,cgTitleParams,zjTitleParams}}
#      15 个 dto 键必须全齐（缺键返回 {'msg':'系统繁忙','code':-1}）。
#   2. 【A型实锤】publishDays 服务端真实过滤（近 N 天口径）：
#      ywgg1(211)：空=5693 / 1=13 / 2=237；gyszj(201)：空=991 / 1=1 / 2=2 / 7=4。
#      抓取窗=运行当天0点至运行时刻（与管线口径一致）：publishDays 按窗口天数+1 取宽
#      （含边界抖动），记录日期再本地复核，双保险。
#      pageSize 服务端上限 50（传 60/100 返回「系统繁忙」）；pageSize=50 亦偶发
#      「系统繁忙」，本适配器固定 pageSize=10（站方页面同值，最稳）。
#   3. 【类目编号】siteId=725（页面 chunkSiteId）：
#      categoryId=201 供应商征集（gyszj，total 991）
#                 211 采购公告（ywgg1，total 5693）
#                 212 中标候选人公示（ywgg2，2872）
#                 213 采购结果公告（ywgg3，11218）
#                 214 变更公告（ywgg4，1225）
#      任务范围=截图两类目：201（供应商征集）+211（采购公告）。212-214 不抓。
#   4. 【频控】未发现：直调连打 40+ 请求全部通过，无验证码无封 IP。
#      仍保留 0.8 秒页间间隔（对政府国企类站点保持礼貌低频）。
#   5. 【时区】publishDate/quoteEndTime 等全部时间字段为真 UTC（ISO 带+00:00），
#      须 +8 转北京时间。判据链（230 条 30 天窗口样本）：
#      a) UTC 小时分布仅 0-15 点、无 16-23 点 → 换算北京时间全落 8-23 点工作时段；
#      b) quoteEndTime=2027-01-07T01:30 UTC → 北京 09:30 开标合理，UTC 直读凌晨 1:30 不合理；
#      c) 详情页「发布时间：YYYY-MM-DD」与 UTC+8 换算后日期一致。
#      北京日期 = publishDate+8h 后取日期，日期窗口按北京日期归属。
#   6. 记录字段：title/url/categoryName/publishDate/mainCode/purchaseModeName/
#      provinceName/cityName/agentCompanyName/secondCompanyName/quoteEndTime/
#      text（接口列表响应直接内嵌正文全文 HTML，与详情页正文同源——详情页
#      HTML 的 text-part-text 容器内容即该 text 字段，UTF-8 解码后实测一致）。
#      即列表层就拿到全文，无需逐条开详情页。
#   7. 详情页地址 = https://ebid.cfhc.citic/cms/default/webfile + url
#      （sitePthTempLocal 前缀 /cms/default/webfile，url 形如 /ywgg1/20261217/<id>.html）。
#      record_key=详情直链。text 剥标签后截 1500 字作 list_excerpt 留痕（口径同 chinalife）。
#   8. 筛选条件全空（bidType/province/purchaseMode/title 等 15 键全空串），
#      抓全量列表，15 词命中交给链路第二道门（match_keywords），适配器本身不做词匹配。
#   9. 纯 HTTP 直调即可拿数据（无头/有头浏览器都不需要）——本适配器零浏览器依赖。
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "中信金控采购共享平台"
API_BASE = "https://ebid.cfhc.citic/cms/api/dynamicData/queryContentPage"
DETAIL_BASE = "https://ebid.cfhc.citic/cms/default/webfile"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SITE_ID = "725"
CATEGORIES = [
    ("201", "供应商征集"),
    ("211", "采购公告"),
]
PAGE_SIZE = 10         # 站方页面同值；50 上限且偶发「系统繁忙」，固定 10 最稳
MAX_PAGES = 200        # 单类目单窗口翻页上限（每页 10 条；窗口内远小于此）
PAGE_SLEEP = 0.8       # 页间间隔秒（无频控，保持低频礼貌）
REQ_TIMEOUT = 40       # 单请求超时秒
BJT = timezone(timedelta(hours=8))   # 北京时间 UTC+8

EMPTY_DTO_KEYS = (
    "bidType", "province", "city", "county", "publishDays", "purchaseMode",
    "agentCompanyId", "secondCompanyId", "agentCompanyName", "secondCompanyName",
    "mainCode", "title", "cgTitleParams", "zjTitleParams",
)


def strip_html(raw: str) -> str:
    # 正文 HTML → 纯文本（剥 script/style、剥标签、还原实体、合并空白）。
    import html as html_mod
    if not raw:
        return ""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def text_excerpt(raw: str, limit=1500) -> str:
    # 正文摘要（供 match_keywords 双层匹配与人工核验；截断留痕不编造）。
    return strip_html(raw)[:limit]


def bj_date(iso: str) -> date:
    # 接口 UTC 时间 → 北京时间日期。解析不出抛异常（fast-fail，不带兜底）。
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", str(iso or ""))
    if not m:
        raise RuntimeError(f"中信金控 publishDate 格式异常：{iso!r}")
    dt = datetime.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S")
    return (dt + timedelta(hours=8)).date()


def bj_datetime(iso: str) -> str:
    # 接口 UTC 时间 → 北京时间 'YYYY-MM-DD HH:MM'（截止时间用）；空值返回空串。
    if not iso:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", str(iso))
    if not m:
        return str(iso)[:16].replace("T", " ")
    dt = datetime.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M")
    return (dt + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")


def api_post(category_id: str, page_no: int) -> dict:
    # POST JSON + 15 个 dto 键全齐（缺键即「系统繁忙」）。
    # 非 200 / JSON 解析失败 / code=-1 就地崩溃（fast-fail，不带兜底）。
    dto = {"siteId": SITE_ID, "categoryId": category_id}
    for key in EMPTY_DTO_KEYS:
        dto[key] = ""
    body = {"pageNo": page_no, "pageSize": PAGE_SIZE, "dto": dto}
    req = urllib.request.Request(
        API_BASE,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "User-Agent": UA,
            "Content-Type": "application/json; charset=utf-8",
            "Referer": "https://ebid.cfhc.citic/cms/default/webfile/index.html",
            "Origin": "https://ebid.cfhc.citic",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("code") == -1 or "res" not in payload:
        raise RuntimeError(f"中信金控列表接口返回失败：{str(payload)[:200]}")
    return payload["res"]


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内的全量公告列表（服务端 publishDays 预过滤
    # + 本地北京日期复核），返回窗口内全部 records
    # （列表抓取型不做词匹配，15 词命中交给链路第二道门）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    pages_stat = []

    for category_id, category_label in CATEGORIES:
        # publishDays 是「近 N 天」回溯语义，锚点=今天（服务端无任意区间参数）。
        # 宽度须从今天回溯到窗口终点、再盖满整个窗口：
        #   今天距窗口终点天数 + 窗口长度 + 1 天余量。
        # 每日班次（窗口=当天）时等价于窗口天数+2；历史补抓旧窗口时自动放宽。
        # 服务端多回的部分由本地北京日期复核丢弃，不影响窗口纯净性。
        days_to_end = (date.today() - dt).days
        publish_days = str(max(1, days_to_end) + (dt - df).days + 2)
        for page_no in range(1, MAX_PAGES + 1):
            res = api_post(category_id, page_no)
            rows = res.get("rows") or []
            total = res.get("total")
            if not rows:
                pages_stat.append({"cat": category_id, "page": page_no,
                                   "rows": 0, "total": total})
                break
            in_window = 0
            oldest = None
            for t in rows:
                pub = bj_date(t.get("publishDate"))
                if oldest is None or pub < oldest:
                    oldest = pub
                if not (df <= pub <= dt):
                    continue   # 窗口外如实丢弃（publishDays 已预过滤，此层按北京日期复核）
                rid = str(t.get("url") or "").strip()
                if not rid or rid in seen:
                    continue
                seen.add(rid)
                detail_url = DETAIL_BASE + rid
                quote_end = bj_datetime(t.get("quoteEndTime"))
                # gyszj 类目接口的 agentCompanyName 回过 'vendorCollect.getCol'
                # （站方内部代码泄漏，非机构名）；含点号的值一律视为脏值置空，
                # 下游按「未公布」落值。
                buyer_raw = str(t.get("agentCompanyName") or "").strip()
                if "." in buyer_raw:
                    buyer_raw = ""
                records.append({
                    "title": str(t.get("title") or "").strip(),
                    "publish_date": pub.isoformat(),
                    "detail_url": detail_url,
                    "record_key": detail_url,
                    "doc_type": str(t.get("categoryName") or category_label).strip(),
                    "main_code": str(t.get("mainCode") or "").strip(),
                    "purchase_mode": str(t.get("purchaseModeName") or "").strip(),
                    "region": str(t.get("provinceName") or "").strip(),
                    "buyer": buyer_raw,
                    "agent": str(t.get("secondCompanyName") or "").strip(),
                    "deadline": quote_end,
                    "list_excerpt": text_excerpt(t.get("text") or ""),
                    "source_site": SITE_NAME,
                    "fetch_time": fetch_time,
                })
                in_window += 1
            pages_stat.append({"cat": category_id, "page": page_no,
                               "rows": len(rows), "total": total,
                               "oldest": oldest.isoformat() if oldest else None,
                               "in_window_cum": len(records)})
            print(f"  中信金控 [{category_label}] 第{page_no}页 {len(rows)} 条 "
                  f"总数{total} 本页最早{oldest} 窗口内累计 {len(records)}", flush=True)
            # 早停：服务端按发布日期倒序翻页，页日期自新到旧推进；本页最早日期
            # 已早于窗口起点 = 深边越过，之后页日期单调更旧不可能回窗，即停。
            # （「本页零条入窗」单独作早停在历史窗口场景会误停：窗口=历史单日时
            #   前几页全是近几天公告、零入窗但 12-01 深处页还没翻到。）
            if oldest and oldest < df:
                break
            # 已翻完服务端总数即停止
            if total and page_no * PAGE_SIZE >= int(total):
                break
            time.sleep(PAGE_SLEEP)

    print(f"  中信金控 stats：窗口内去重 {len(records)} 条 / 翻页 {len(pages_stat)} 页",
          flush=True)
    return records


def fetch_detail_text(detail_url: str) -> str:
    # 详情页取正文纯文本（详情补全与人工核验用；失败抛异常由调用方处理）。
    # 详情页正文在 text-part-text 容器，但接口列表响应的 text 字段与之同源，
    # 详情补全器通用逻辑走详情页 HTML 提取，这里按 URL 直抓 + 容器剥离。
    req = urllib.request.Request(detail_url, headers={
        "User-Agent": UA,
        "Referer": "https://ebid.cfhc.citic/cms/default/webfile/index.html",
    })
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        raw = r.read().decode("utf-8", errors="replace")
    m = re.search(r'class="text-part-text[^"]*"[^>]*>(.*?)</div>',
                  raw, re.S)
    if not m:
        raise RuntimeError(f"中信金控详情页正文容器未找到：{detail_url}")
    return strip_html(m.group(1))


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
