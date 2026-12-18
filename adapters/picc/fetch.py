# -*- coding: utf-8 -*-
# 人保e采（ec.picc.com）适配器 —— 列表抓取型（A型，接口直调，无需浏览器）
# 站点侦察结论（2026-12-18 探针实测，详见 本地目录 人保e采_适配器_20261218/探测/）：
#   1. 列表页（ywgg1/4ywgg1/gyszj）是空壳 HTML + 页内 AJAX，数据接口：
#      POST https://ec.picc.com/cms/api/dynamicData/queryContentPage
#      JSON 体：{"pageNo":n,"pageSize":10,"dto":{siteId,categoryId,bidType,province,
#               city,county,publishDays,purchaseMode}}
#      8 个 dto 键全齐（bidType/purchaseMode 实测传空即可；与中信金控 15 键版本
#      不同，本站 dto 只收 8 键，多传不报错但保持最小集）。
#   2. 【A型实锤】publishDays 服务端真实过滤（近 N 天口径，锚点=今天）：
#      ywgg1(211)：空=1883 / 1=1 / 2=5 / 3=8 / 7=23 / 30=72。
#      pageSize 服务端上限 50（publishDays=30 时 total=72 只回 50 行可证）；
#      站方页面 pageSize=10，本适配器固定 10 最稳。
#   3. 【类目编号】siteId=725（页面 chunkSiteId），栏目→categoryId 映射
#      （逐一打开栏目页读 chunkId 隐藏字段实测）：
#      集中采购：211 采购公告(ywgg1) 214 候选人公示(ywgg4) 215 结果公告(ywgg5)
#                213 变更公告(ywgg3) 216 单一来源公示(ywgg6)
#      分散采购：251 采购公告(4ywgg1) 254 候选人公示(4ywgg4) 255 结果公告(4ywgg5)
#                253 变更公告(4ywgg3) 256 单一来源公示(4ywgg6)
#      供应商征集：201（gyszj，2026-12-18 total=0 与页面「暂无数据」一致，栏目保留）
#      任务范围=用户截图三模块：201 供应商征集 + 211 集中采购公告 + 251 分散采购公告。
#      其余类目（候选人公示/结果公告/变更/单一来源）不抓——结果公示类属 R1 一票剔，
#      变更/终止类走主站通知表口径可后补，首版按截图三模块收口。
#   4. 【时区】publishDate 带 +08:00 时区标记，即北京时间直读（与中信金控真 UTC
#      不同，不许 +8 平移）。判据：列表接口 publishDate=2026-12-17T19:47:56.888+08:00
#      与列表页展示日期 2026-12-17 一致；分散采购当日 15:20 的公告时间戳即北京时间
#      下午 3 点+，直读合理；quoteEndTime=09:30+08:00 与页面开标时间一致。
#   5. 记录字段：title/url/categoryName/publishDate/purchaseModeName/provinceName/
#      cityName/agentCompanyName/secondCompanyName/quoteEndTime/fileDownloadEndTime/
#      text（列表接口直接内嵌正文全文 HTML，详情页 text-part-text 容器同源——
#      实测详情页 68KB、容器唯一，列表层即拿全文，无需逐条开详情）。
#      集中采购 agentCompanyName=采购人（集团总部）、secondCompanyName 同值；
#      分散采购 agentCompanyName=分公司名、secondCompanyName=法人公司名。
#   6. 详情页地址 = https://ec.picc.com/cms/default/webfile + url
#      （url 形如 /ywgg1/20261217/<id>.html；分散采购 /4ywgg1/... 同规则）。
#      record_key=详情直链。
#   7. 筛选条件全空（8 键全空串除 siteId/categoryId），抓全量列表，15 词命中
#      交给链路第二道门（match_keywords），适配器本身不做词匹配。
#   8. 【频控】未发现：探针连打 30+ 请求全部通过，无验证码无封 IP。
#      保留 0.8 秒页间间隔（对政府国企类站点保持礼貌低频）。
#   9. 纯 HTTP 直调即可拿数据——本适配器零浏览器依赖。
#  10. 【站内搜索备用通道】（本次未用作主通道，探针已攻破留档）：
#      POST /cms/api/search/searchKeyWord，ES 语法特例：siteId 须传 "{725}"
#      （花括号包裹，search.js type2=elasticsearch 分支），categoryId 须传
#      不带 categoryId: 前缀的 OR 合集（见 SEARCH_CATEGORY_IDS），否则恒返 0。
#      「短信」total=25 与搜索页截图一致；结果行含 publishDate/url/text，
#      按发布日期倒序单调。列表型主通道已覆盖全量，此接口留作交叉验证备用。
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

# 仓库内结构：adapters/picc/ → 仓库根三层 dirname（fetch.py 用三层，与 jingneng 同法）
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402,F401  （管线约定保留）

SITE_NAME = "人保e采"
API_BASE = "https://ec.picc.com/cms/api/dynamicData/queryContentPage"
DETAIL_BASE = "https://ec.picc.com/cms/default/webfile"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SITE_ID = "725"
# 任务范围三模块（用户截图指定）：供应商征集 / 集中采购-采购公告 / 分散采购-采购公告
CATEGORIES = [
    ("201", "供应商征集"),
    ("211", "集中采购公告"),
    ("251", "分散采购公告"),
]
# 站内搜索备用通道参数（探针留档，主通道为列表抓取）
SEARCH_CATEGORY_IDS = ("201 OR 221 OR 222 OR 213 OR 214 OR 215 OR 216 OR 217 "
                       "OR 223 OR 224 OR 225 OR 226 OR 227 OR 228 OR 229 OR 230 "
                       "OR 231 OR 232 OR 233 OR 234 OR 245 OR 246 OR 247 OR 248 "
                       "OR 249 OR 250 OR 251 OR 252 OR 253 OR 254 OR 255 OR 256 OR 257")
PAGE_SIZE = 10         # 站方页面同值；服务端上限 50，固定 10 最稳
MAX_PAGES = 400        # 单类目单窗口翻页上限（分散采购 total 2.3 万，靠窗口早停收口）
PAGE_SLEEP = 0.8       # 页间间隔秒（无频控，保持低频礼貌）
REQ_TIMEOUT = 40       # 单请求超时秒
BJT = timezone(timedelta(hours=8))   # 北京时间 UTC+8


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
    # 接口时间 → 北京时间日期。publishDate 已带 +08:00 标记，直读不平移。
    # 解析不出抛异常（fast-fail，不带兜底）。
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", str(iso or ""))
    if not m:
        raise RuntimeError(f"人保e采 publishDate 格式异常：{iso!r}")
    return datetime.strptime(m.group(1), "%Y-%m-%d").date()


def bj_datetime(iso: str) -> str:
    # 接口时间 → 'YYYY-MM-DD HH:MM'（截止时间用）；空值返回空串。同样直读。
    if not iso:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", str(iso))
    if not m:
        return str(iso)[:16].replace("T", " ")
    return m.group(1) + " " + m.group(2)


def api_post(category_id: str, page_no: int, publish_days: str = "") -> dict:
    # POST JSON + 8 个 dto 键全齐。非 200 / JSON 解析失败 / code=-1 就地崩溃
    # （fast-fail，不带兜底）。
    dto = {"siteId": SITE_ID, "categoryId": category_id}
    for key in ("bidType", "province", "city", "county", "publishDays",
                "purchaseMode"):
        dto[key] = publish_days if key == "publishDays" else ""
    body = {"pageNo": page_no, "pageSize": PAGE_SIZE, "dto": dto}
    req = urllib.request.Request(
        API_BASE,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "User-Agent": UA,
            "Content-Type": "application/json; charset=utf-8",
            "Referer": "https://ec.picc.com/cms/default/webfile/ywgg1/index.html",
            "Origin": "https://ec.picc.com",
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("code") == -1 or "res" not in payload:
        raise RuntimeError(f"人保e采列表接口返回失败：{str(payload)[:200]}")
    return payload["res"]


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内的全量公告列表（服务端 publishDays 预过滤
    # + 本地北京日期复核），返回窗口内全部 records
    # （列表抓取型不做词匹配，15 词命中交给链路第二道门）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")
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
            res = api_post(category_id, page_no, publish_days)
            rows = res.get("rows") or []
            total = res.get("total")
            if not rows:
                pages_stat.append({"cat": category_id, "page": page_no,
                                   "rows": 0, "total": total})
                break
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
                file_dl_end = bj_datetime(t.get("fileDownloadEndTime"))
                records.append({
                    "title": str(t.get("title") or "").strip(),
                    "publish_date": pub.isoformat(),
                    "detail_url": detail_url,
                    "record_key": detail_url,
                    "doc_type": str(t.get("categoryName") or category_label).strip(),
                    "main_code": "",
                    "purchase_mode": str(t.get("purchaseModeName") or "").strip(),
                    "region": str(t.get("provinceName") or "").strip(),
                    "buyer": str(t.get("agentCompanyName") or "").strip(),
                    "agent": str(t.get("secondCompanyName") or "").strip(),
                    "deadline": quote_end or file_dl_end,
                    "list_excerpt": text_excerpt(t.get("text") or ""),
                    "source_site": SITE_NAME,
                    "fetch_time": fetch_time,
                })
            pages_stat.append({"cat": category_id, "page": page_no,
                               "rows": len(rows), "total": total,
                               "oldest": oldest.isoformat() if oldest else None,
                               "in_window_cum": len(records)})
            print(f"  人保e采 [{category_label}] 第{page_no}页 {len(rows)} 条 "
                  f"总数{total} 本页最早{oldest} 窗口内累计 {len(records)}", flush=True)
            # 早停：服务端按发布日期倒序翻页，页日期自新到旧推进；本页最早日期
            # 已早于窗口起点 = 深边越过，之后页日期单调更旧不可能回窗，即停。
            # （「本页零条入窗」单独作早停在历史窗口场景会误停：窗口=历史单日时
            #   前几页全是近几天公告、零入窗但窗口深处页还没翻到。）
            if oldest and oldest < df:
                break
            # 已翻完服务端总数即停止
            if total and page_no * PAGE_SIZE >= int(total):
                break
            time.sleep(PAGE_SLEEP)

    print(f"  人保e采 stats：窗口内去重 {len(records)} 条 / 翻页 {len(pages_stat)} 页",
          flush=True)
    return records


def fetch_detail_text(detail_url: str) -> str:
    # 详情页取正文纯文本（详情补全与人工核验用；失败抛异常由调用方处理）。
    # 详情页正文在 text-part-text 容器，列表接口 text 字段与之同源。
    req = urllib.request.Request(detail_url, headers={
        "User-Agent": UA,
        "Referer": "https://ec.picc.com/cms/default/webfile/index.html",
    })
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        raw = r.read().decode("utf-8", errors="replace")
    m = re.search(r'class="text-part-text[^"]*"[^>]*>(.*?)</div>', raw, re.S)
    if not m:
        raise RuntimeError(f"人保e采详情页正文容器未找到：{detail_url}")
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
