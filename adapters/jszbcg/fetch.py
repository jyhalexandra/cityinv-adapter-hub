# -*- coding: utf-8 -*-
# 江苏招标采购服务平台（www.jszbcg.com）适配器
# 按截图筛选条件：先按 15 词关键词逐词搜索公告，命中后进详情页提取关键字段。
# 2026-12-17 探测结论（全部实测验证）：
#   站点有两个独立数据池，关键词搜索必须两个池都跑：
#   A. 公告公示（工具发布）池：
#      列表 GET /api/DataGatewayApi/PublishBulletins（keyword 搜标题，pageSize≤100）
#      详情 GET /api/DataGatewayApi/PublishBulletin/BulletinType/<t>/ID/<32位hex>
#      正文以 PDF 附件呈现（signedPdfUrl），文本型 PDF 用 pymupdf 提取，扫描件提不到
#      bulletinType：0=资格预审/采购公告 1=招标/采购公告 2=候选人公示 3=结果 4=更正/废标
#   B. 交易公开（系统推送）池：省级平台对接推送的公告
#      列表 GET /api/DataSyncApi/HomeTenderBulletin（PascalCase 参数，keyword 搜标题）
#      详情 GET /api/DataSyncApi/TenderBulletin/id/<数字id> → bulletincontent HTML 全文
#      详情自带 HTML 正文，无 PDF 依赖；投标截止在 biddocreferendtime（YYYYMMDDHHMMSS）
#      同族接口：HomeQulifyBulletin/HomeWinCandidateBulletin/HomeWinBidBulletin/
#               AmendBulletin/HomePlanBulletin/HomePrivateBulletin
#   按项目口径只抓可行动类型：A 池 bulletinType 0/1，B 池招标公告（HomeTenderBulletin）+ 资格预审（HomeQulifyBulletin）
# 浏览器链路保留（与移动/电信适配器同构）：无头优先，探测失败回退有头移屏。
import argparse
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块（本文件在 adapters/jszbcg/ 下，三级向上到仓库根）
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from common.match_keywords import KEYWORDS  # noqa: E402

SITE_NAME = "江苏招标采购服务平台"
SITE_URL = "https://www.jszbcg.com/"
API_BASE = "https://www.jszbcg.com/api"
PAGE_SIZE = 100
MAX_PAGES = 10
# 逐词搜索间隔秒数（接口有频控迹象，留缓冲）
KEYWORD_INTERVAL = 2
# 要抓的公告类型（工具发布池）：资格预审公告(0) + 招标/采购公告(1)
BULLETIN_TYPES = [0, 1]
# 类型值 → 详情页路由用的类别名（bulletinDetails/:categoryName/:bulletinID）
TYPE_CATEGORY = {0: "资格预审公告", 1: "招标公告"}
# 系统推送池要抓的接口（可行动类型）：招标公告 + 资格预审公告
TRADING_SOURCES = [
    {"endpoint": "HomeTenderBulletin", "doc_type": "招标/采购公告(系统推送)",
     "category": "招标公告", "route_type": "TenderBulletin"},
    {"endpoint": "HomeQulifyBulletin", "doc_type": "资格预审公告(系统推送)",
     "category": "资格预审公告", "route_type": "QulifyBulletin"},
]


def http_get_json(path, retries=2):
    """GET 主站 API，返回 JSON；失败重试后抛出。"""
    url = API_BASE + path
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/131.0.0.0 Safari/537.36"),
                "Accept": "application/json, text/plain, */*",
                "Referer": SITE_URL,
            })
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"请求失败 {url}: {last_err}")


def search_list(bulletin_type, keyword, date_from, date_to):
    """工具发布池：按公告类型+关键词搜索窗口内公告列表。"""
    qs = ("bulletinType={t}&industryCode=&regionCode="
          "&startTime={df}+00%3A00%3A00&endTime={dt}+23%3A59%3A59"
          "&keyword={kw}&currentPage={pg}&pageSize={ps}&source=zbcg&Source=zbcg")
    records = []
    for page_no in range(1, MAX_PAGES + 1):
        path = ("/DataGatewayApi/PublishBulletins?"
                + qs.format(t=bulletin_type, df=date_from, dt=date_to,
                            kw=urllib.parse.quote(keyword), pg=page_no, ps=PAGE_SIZE))
        payload = http_get_json(path)
        data = payload.get("data") or {}
        rows = data.get("data") or []
        if not rows:
            break
        for r in rows:
            records.append(r)
        total_page = data.get("totalPage") or 1
        if page_no >= total_page:
            break
        time.sleep(1)
    return records


def search_trading(endpoint, keyword, date_from, date_to):
    """系统推送池：HomeTenderBulletin 等 Home 系接口，PascalCase 参数。
    服务器限窗口最晚 2025-10-20 起（更早直接报错），窗口参数由调用方保证。"""
    records = []
    for page_no in range(1, MAX_PAGES + 1):
        qs = (f"PageSize={PAGE_SIZE}&CurrentPage={page_no}&Source=zbcg"
              f"&StartDateTime={date_from}+00%3A00%3A00"
              f"&EndDateTime={date_to}+23%3A59%3A59"
              f"&Keyword={urllib.parse.quote(keyword)}")
        payload = http_get_json(f"/DataSyncApi/{endpoint}?{qs}")
        data = payload.get("data") or {}
        rows = data.get("data") or []
        if not rows:
            break
        for r in rows:
            records.append(r)
        total_number = data.get("totalNumber") or 0
        if page_no * PAGE_SIZE >= total_number:
            break
        time.sleep(1)
    return records


def fetch_detail(bulletin_type, bulletin_id):
    """工具发布池：取单条公告详情（元数据 + signedPdfUrl）。"""
    path = f"/DataGatewayApi/PublishBulletin/BulletinType/{bulletin_type}/ID/{bulletin_id}"
    payload = http_get_json(path)
    if not payload.get("success"):
        raise RuntimeError(f"详情接口返回失败 {path}: {payload.get('errorMessage')}")
    return payload.get("data") or {}


def fetch_trading_detail(numeric_id):
    """系统推送池：数字 id → DataSyncApi 详情，返回 data.data[0]（含 HTML 正文）。"""
    payload = http_get_json(f"/DataSyncApi/TenderBulletin/id/{numeric_id}")
    rows = ((payload.get("data") or {}).get("data")) or []
    return rows[0] if rows else {}


def extract_pdf_text(pdf_url):
    """下载 signedPdfUrl 并提取正文文本；扫描件提取不到时返回空串。"""
    import fitz  # pymupdf
    req = urllib.request.Request(pdf_url, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Referer": SITE_URL,
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        pdf_bytes = resp.read()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return "".join(page.get_text() for page in doc)
    finally:
        doc.close()


def strip_html(html):
    """HTML 正文转纯文本（系统推送池 bulletincontent 用）。"""
    import re
    text = re.sub(r"<[^>]+>", "\n", html or "")
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">")
                .replace("\u3000", " "))
    return text


def parse_compact_time(s):
    """20270112133000 → 2027-01-12 13:30:00；解析不出返回原值。"""
    s = str(s or "").strip()
    if len(s) == 14 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}:{s[12:14]}"
    return s or None


def extract_fields(detail, pdf_text):
    """从详情元数据 + 正文文本（HTML 去标签或 PDF 提取）里抓关键字段。
    预算分两个口径：budget_total（总价/预算/最高限价）、budget_unit（单价限价），
    抓到哪个存哪个，两个都有就都存；budget 字段为主展示口径（优先总价）。"""
    text = (pdf_text or "")
    fields = {
        "buyer": None,          # 采购人/招标人
        "agency": None,         # 招标代理机构
        "budget": None,         # 预算/限价（主展示：总价优先，无总价用单价）
        "budget_total": None,   # 总价口径：预算金额/最高限价（万元或元）
        "budget_unit": None,    # 单价口径：单价限价（含单位，如 0.032元/条）
        "deadline": None,       # 投标/报名截止时间
        "contact": None,        # 联系电话
    }
    import re

    # 采购人：优先元数据，缺失时从正文找「招 标 人/采购人：」
    m = re.search(r"(?:招标人|采购人|招\s*标\s*人|采购单位)[：:]\s*([^\n]{4,60})", text)
    if m:
        fields["buyer"] = m.group(1).strip()
    # 代理机构
    m = re.search(r"(?:招标代理机构|代理机构|采购代理机构)[：:]\s*([^\n]{4,60})", text)
    if m:
        fields["agency"] = m.group(1).strip()

    # 单价限价：0.032元/条、0.05 元/分钟 这类（数字小数点后常见 2-4 位 + 元/单位）
    UNIT_PAT = r"(?:条|分钟|千次|月|个|只|通|[GKM]B?)"
    m = re.search(r"(?:单价[^0-9]{0,10}限价|限价[^0-9]{0,6}单价|最高[^0-9]{0,4}单价"
                  r"|单价上限)[^0-9]{0,12}([0-9]+[.,][0-9]+|[0-9]+)\s*元?\s*/\s*(" + UNIT_PAT + r")",
                  text)
    if not m:
        # 宽兜底：任意「数字元/单位」且前文 14 字内出现过「限价/单价/控制」
        for mm in re.finditer(r"([0-9]+[.,][0-9]+|[0-9]+)\s*元\s*/\s*(" + UNIT_PAT + r")", text):
            ctx = text[max(0, mm.start() - 14):mm.start()]
            if any(w in ctx for w in ("限价", "单价", "控制", "上限", "不高")):
                m = mm
                break
    if m:
        fields["budget_unit"] = f"{m.group(1)}元/{m.group(2)}"

    # 总价口径：预算金额/最高限价/控制价 + 数字 + 万元/元（排除掉已识别的单价片段）
    text_for_total = text
    if fields["budget_unit"]:
        # 把单价短语替换成占位，避免「0.032元/条」被总价正则误吃
        text_for_total = re.sub(
            r"[0-9]+[.,][0-9]+\s*元?\s*/\s*(?:" + UNIT_PAT + r")", "＜单价＞", text)
    m = re.search(r"(?:预算金额|最高限价|采购预算|控制价|预算)[^0-9]{0,8}"
                  r"([0-9]+[.,][0-9]{3,}|[0-9]+[.,][0-9]{1,2}|[0-9]+)\s*(万元|万元整|元)", text_for_total)
    if m:
        value = m.group(1).strip().rstrip("，,")
        unit = "万元" if "万" in m.group(2) else "元"
        fields["budget_total"] = f"{value}{unit}"

    # 主展示口径：总价优先，无总价用单价
    fields["budget"] = fields["budget_total"] or fields["budget_unit"]

    # 截止时间（投标/响应文件递交截止）
    m = re.search(r"([0-9]{4}\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日[^，。\n]{0,12}"
                  r"[0-9]{1,2}\s*[时:：][0-9]{0,2}[分]?)[^\n]{0,10}(?:前|截止)", text)
    if not m:
        m = re.search(r"(?:递交|投标|响应)[^\n]{0,14}截止(?:时间)?[：:＝=]?\s*"
                      r"([0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?[^，。\n]{0,12})", text)
    if not m:
        # 兜底：「递交投标文件截止时间和开标时间：北京时间2026年12月25日上午09:30整」
        m = re.search(r"截止时间(?:和开标时间)?[：:＝=]?[^0-9\n]{0,10}"
                      r"([0-9]{4}\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日[^，。\n]{0,12}"
                      r"[0-9]{1,2}\s*[时:：][0-9]{0,2}[分]?)", text)
    if m:
        fields["deadline"] = re.sub(r"\s+", "", m.group(1))
    # 联系电话
    m = re.search(r"(?:电\s*话|联系电话|联系方式)[：:]\s*(1[3-9][0-9]{9}|0[0-9-−\-]{9,15})", text)
    if m:
        fields["contact"] = m.group(1).strip()
    return fields


def browser_probe():
    """无头浏览器进站探测：确认站点可达且接口同源代理正常。
    无头失败回退有头移屏一次（与移动/电信适配器同构）。"""
    from playwright.sync_api import sync_playwright
    probe_js = """async () => {
        const r = await fetch('/api/DataGatewayApi/BulletinCountStatistic', {credentials: 'include'});
        const t = await r.text();
        try { const j = JSON.parse(t); return {status: r.status, ok: !!j.success}; }
        catch(e) { return {status: r.status, ok: false, raw: t.slice(0, 120)}; }
    }"""
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "jszbcg", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(6)
                    res = page.evaluate(probe_js)
                    print(f"  [{mode_name}] 进站探测 status={res.get('status')} ok={res.get('ok')}",
                          flush=True)
                    if res.get("ok"):
                        return mode_name
            except Exception as e:
                print(f"  [{mode_name}] 异常: {str(e)[:120]}", flush=True)
                continue
    raise RuntimeError("江苏招标：无头与移屏有头两种模式均探测失败，抓取中止")


# 词命中台账（fetch 顺手落盘，run_pipeline 不读它；第二道门由 common/match_keywords.py 全量跑）
LAST_LEDGER = []


def fetch(date_from, date_to):
    """主入口：返回窗口内命中 15 词的记录数组（含详情关键字段）。
    两个数据池都跑：工具发布（PublishBulletins）+ 交易公开（Home*Bulletin）。
    原版返回 (records, ledger) 二元组；hub 契约 fetch 只返回 records 数组，
    台账保存在模块级 LAST_LEDGER。"""
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode = browser_probe()

    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)

    # 15 词逐词 × 两池可行动类型，逐词搜索（与「逐词搜索型」站点同口径）
    seen = {}          # record_key → record（同一公告多词命中时合并命中词）
    ledger = []
    for kw in KEYWORDS:
        hit_keys = []

        # 池 A：工具发布（公告公示）
        for bt in BULLETIN_TYPES:
            rows = search_list(bt, kw, date_from, date_to)
            for r in rows:
                d = parse_date(r.get("noticeSendTime"))
                if not in_window(d, df, dt):
                    continue
                bid = r.get("bulletinID")
                title = (r.get("bulletinName") or "").strip()
                if not bid or not title:
                    continue
                rec = seen.get(bid)
                if rec is None:
                    rec = {
                        "title": title,
                        "publish_date": d.isoformat() if d else None,
                        "detail_url": (SITE_URL + "#/bulletinDetails/"
                                       + urllib.parse.quote(TYPE_CATEGORY.get(bt, "招标公告"))
                                       + "/" + bid + "?bulletinType=" + str(bt)),
                        "record_key": bid,
                        "doc_type": {0: "资格预审/采购公告", 1: "招标/采购公告"}.get(bt, str(bt)),
                        "region": (r.get("regionName") or "").strip(),
                        "industry": (r.get("industryName") or "").strip(),
                        "source_site": SITE_NAME,
                        "source_pool": "工具发布(公告公示)",
                        "fetch_time": fetch_time,
                        "bulletin_type": bt,
                        "matched_keywords": [],
                    }
                    seen[bid] = rec
                if kw not in rec["matched_keywords"]:
                    rec["matched_keywords"].append(kw)
                hit_keys.append(bid)
            time.sleep(KEYWORD_INTERVAL)

        # 池 B：交易公开（系统推送）
        for src in TRADING_SOURCES:
            rows = search_trading(src["endpoint"], kw, date_from, date_to)
            for r in rows:
                # create_time 两种格式：ISO8601 带时区 或 'YYYY-MM-DD HH:MM:SS'
                d = parse_date(str(r.get("create_time") or "").replace("T", " ")[:19])
                if not in_window(d, df, dt):
                    continue
                nid = r.get("id")
                title = (r.get("bulletinName") or "").strip()
                if nid is None or not title:
                    continue
                key = f"trading_{nid}"
                rec = seen.get(key)
                if rec is None:
                    rec = {
                        "title": title,
                        "publish_date": d.isoformat() if d else None,
                        "detail_url": (SITE_URL + "#/bulletindetail/"
                                       + src["route_type"] + "/" + str(nid)),
                        "record_key": str(nid),
                        "doc_type": src["doc_type"],
                        "region": (r.get("regionName") or "").strip(),
                        "industry": (r.get("industryName") or "").strip(),
                        "tender_project_code": (r.get("tenderProjectCode")
                                                or r.get("tenderBulletinCode") or "").strip(),
                        "source_site": SITE_NAME,
                        "source_pool": "交易公开(系统推送)",
                        "fetch_time": fetch_time,
                        "trading_endpoint": src["endpoint"],
                        "matched_keywords": [],
                    }
                    seen[key] = rec
                if kw not in rec["matched_keywords"]:
                    rec["matched_keywords"].append(kw)
                hit_keys.append(key)
            time.sleep(KEYWORD_INTERVAL)

        ledger.append({"keyword": kw, "status": "已执行", "hit_count": len(set(hit_keys))})
        print(f"  [{mode}] 词「{kw}」命中 {len(set(hit_keys))} 条", flush=True)

    records = list(seen.values())
    print(f"去重后待详情补全 {len(records)} 条", flush=True)

    # 详情补全：两池双通道。系统推送池直接拿 HTML 全文；工具发布池走 PDF。
    enriched = []
    for idx, rec in enumerate(records):
        try:
            body_text = ""
            if rec.get("source_pool", "").startswith("交易公开"):
                detail = fetch_trading_detail(rec["record_key"])
                rec["bulletin_issue_time"] = parse_compact_time(detail.get("bulletinissuetime"))
                rec["deadline_structured"] = parse_compact_time(detail.get("biddocreferendtime"))
                if rec["deadline_structured"]:
                    rec["deadline"] = rec["deadline_structured"]
                html_content = detail.get("bulletincontent") or ""
                body_text = strip_html(html_content)
                rec["content_chars"] = len(body_text.strip())
                rec["content_source"] = "html正文" if body_text.strip() else "无正文"
                attach = detail.get("attachement") or {}
                rec["attachment_url"] = attach.get("downloadUrl")
            else:
                detail = fetch_detail(rec["bulletin_type"], rec["record_key"])
                rec["notice_send_time"] = (detail.get("noticeSendTime") or "").strip()
                rec["open_bid_time"] = (detail.get("openBidTime") or "").strip()
                rec["pdf_url"] = detail.get("signedPdfUrl") or None
                if rec["pdf_url"]:
                    try:
                        body_text = extract_pdf_text(rec["pdf_url"])
                        rec["content_chars"] = len(body_text)
                        rec["content_source"] = "pdf文本" if body_text.strip() else "pdf扫描件(无文本)"
                    except Exception as e:
                        rec["content_source"] = f"PDF提取失败: {str(e)[:80]}"
                        body_text = ""
                else:
                    rec["content_source"] = "无signedPdfUrl"
            fields = extract_fields(detail, body_text)
            for fk, fv in fields.items():
                if fv and not rec.get(fk):
                    rec[fk] = fv
            rec["body_excerpt"] = body_text[:600] if body_text else ""
            enriched.append(rec)
            buyer = rec.get("buyer") or "?"
            print(f"  详情[{idx+1}/{len(records)}] [{rec['doc_type']}] {rec['title'][:26]} "
                  f"采购人={buyer} 预算={rec.get('budget') or '?'} "
                  f"截止={rec.get('deadline') or '?'}", flush=True)
            time.sleep(1.5)
        except Exception as e:
            rec["detail_note"] = f"详情补全失败: {str(e)[:120]}"
            enriched.append(rec)
            print(f"  详情[{idx+1}] 失败 {rec['title'][:30]}: {str(e)[:80]}", flush=True)
    global LAST_LEDGER
    LAST_LEDGER = ledger
    return enriched


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default=os.path.join(WORK_DIR, "records.json"),
                        help="结果输出路径")
    args = parser.parse_args()
    records = fetch(args.date_from, args.date_to)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"site": SITE_NAME, "window": [args.date_from, args.date_to],
                   "records": records, "keyword_ledger": LAST_LEDGER},
                  f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：命中 {len(records)} 条（15词×工具发布+系统推送双池逐词搜索）→ {args.out}")


if __name__ == "__main__":
    main()
