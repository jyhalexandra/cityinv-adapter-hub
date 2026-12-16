# -*- coding: utf-8 -*-
# 中国人寿保险集中采购平台（cpmsx.e-chinalife.com:8067）适配器
#
# 站点侦察结论（2026-12-16 实测，curl 与无头浏览器双通道验证）：
#   1. 服务器端渲染模板 + 页内 jQuery AJAX，无 WAF、无反爬拦截，证书为 DigiCert 签发的
#      *.e-chinalife.com 正规证书（curl 不带 -k 也能过），无头浏览器直接通过，
#      纯 HTTP 请求同样能拿到完整 JSON（侦察阶段已验证）。
#   2. 列表接口：POST /ocps/anncmnt/cms/api/dynamicData/queryContentPage
#      （bidding.js 里的 getData 函数，application/json）。
#      请求体：{"pageNo":1,"pageSize":N,"dto":{...}}，dto 固定 16 键：
#      siteId=725 / categoryId / bidType / province / city / county / publishDays /
#      purchaseMode / agentCompanyId / secondCompanyId / agentCompanyName /
#      secondCompanyName / mainCode / title / cgTitleParams / zjTitleParams。
#      少键也能返回，但保持与前端完全一致的 16 键最稳。
#   3. 栏目 categoryId（「集中采购」左侧导航，各 webfile 页 hidden input chunkId）：
#      221=采购公告（ywgg1）/ 214=候选人公示（ywgg4）/ 215=结果公告（ywgg5）/
#      253=变更公告（ywgg3）/ 222 疑似计划公告（近 7 天无数据）。
#      ywgg / ywgg7 的 chunkId 是「211,213,214,215,216,217,253,221,222」全栏目合集页。
#      截图筛的「采购公告」= 221，本脚本只抓 221；其余栏目含结果公示类，
#      由 common/screen_rule_engine.py 的 R1 规则拦截，无抓取价值。
#   4. 关键词搜索：dto.title 即页面右上「请输入查询关键字」框（cgTitleParams /
#      zjTitleParams 传同值效果相同，实测三键任一生效）。
#      搜索范围 = 标题（正文词「密封」探针 total=0，「外包」探针 total=141）；
#      整串包含匹配（LIKE 口径）：「菏泽 职工」带空格 total=0，非分词全文检索；
#      搜索结果仍按发布时间倒序，与无条件列表同序。
#      因此 15 词逐词搜索即可覆盖，无须担心词间组合。
#   5. 翻页：pageSize 实测 100 可用（50/100 都足额返回）；响应带 hasNext/pageCount/total，
#      按 total 算页数翻完即停；列表按发布时间倒序，翻到最旧一条早于窗口起始日即提前停。
#      publishDays 参数只有 1/7/30 几档（下拉框），窗口对不上，日期过滤全部本地做。
#   6. 列表接口的 rows 直接带：
#        title / publishDate（ISO 含 T）/ url（详情相对路径 /ywgg1/日期/{id}-final.html）/
#        agentCompanyName（采购单位，页面展示位）/ secondCompanyName（总/分公司）/
#        purchaseModeName（公开招标/单一来源…）/ bidType（10/30 编码，页面右侧标签）/
#        quoteEndTime（报价截止）/ tenderFileSaleEndTime、fileDownloadEndTime（文件获取截止）/
#        text（详情页完整 HTML 正文！）
#      详情直链 = https://cpmsx.e-chinalife.com:8067 + sitePthTempLocal 前缀
#      （/ocps/anncmnt/cms/default/webfile）+ url；裸拼域名会 404，已实测。
#   7. text 字段即详情正文 HTML，剥离标签后作 list_excerpt 留痕（截断防超长）；
#      剔除线索字段补全走 common/enrich_cull_details.py（本站已列入白名单 headless
#      通道，详情直链静态可达）。
#      【逐词搜索型特例】与 ccgp 同构：站点无「按日期列出全量」的开放通路，
#      只能按词搜（LIKE 口径），fetch 返回仅列表层词命中记录、matched_keywords 内嵌。
#   8. 15 词词表直接 import common/match_keywords.py（单一出处）。
#   9. 云端可达性（2026-12-16 上云前实测）：域名海外 DNS 有记录（36.112.5.120），
#      本机 HTTPS 200 直过（0.54s）。
# 流程：无头优先，失败回退有头窗口移出屏幕（用户指定顺序）。
import argparse
import html as html_mod
import json
import os
import re
import sys
import time
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date  # noqa: E402
from common.match_keywords import KEYWORDS  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国人寿集中采购平台"
SITE_URL = ("https://cpmsx.e-chinalife.com:8067/ocps/anncmnt-web/webfile/ywgg1/index.html")
API_PATH = "/ocps/anncmnt/cms/api/dynamicData/queryContentPage"
DETAIL_BASE = "https://cpmsx.e-chinalife.com:8067/ocps/anncmnt/cms/default/webfile"
SITE_ID = "725"
CATEGORY_ID = "221"   # 采购公告
PAGE_SIZE = 100       # 实测 100 足额返回
MAX_PAGES = 10        # 单关键词翻页上限（100 条/页，日常窗口第 1 页即可收工）
PAGE_SLEEP = 2        # 页间间隔秒
KEYWORD_SLEEP = 2     # 词间间隔秒

# dto 固定 16 键，与前端 bidding.js getData 完全一致（键序无关，键集合一致最稳）
DTO_BASE = {
    "siteId": SITE_ID, "categoryId": CATEGORY_ID,
    "bidType": "", "province": "", "city": "", "county": "",
    "publishDays": "", "purchaseMode": "",
    "agentCompanyId": "", "secondCompanyId": "",
    "agentCompanyName": "", "secondCompanyName": "",
    "mainCode": "", "title": "", "cgTitleParams": "", "zjTitleParams": "",
}

# 页内 fetch 调列表接口（与浏览器同源，自动带 Cookie；与移动适配器同款手法）
QUERY_JS = """async (b) => {
    const r = await fetch('/ocps/anncmnt/cms/api/dynamicData/queryContentPage', {
        method: 'POST',
        headers: {'Content-Type': 'application/json; charset=utf-8'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        return {ok: true, total: j.total, hasNext: j.hasNext,
                rows: j.rows || []};
    } catch(e) { return {ok: false, raw: t.slice(0, 200)}; }
}"""


def strip_html(raw: str) -> str:
    """详情正文 HTML → 纯文本（剥 script/style、剥标签、还原实体、合并空白）。"""
    if not raw:
        return ""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def text_excerpt(raw: str, limit=1500) -> str:
    """正文摘要（供 match_keywords 双层匹配与人工核验；截断留痕不编造）。"""
    return strip_html(raw)[:limit]


def norm_deadline(iso: str) -> str:
    """'2027-01-08T14:00:00.000+08:00' → '2027-01-08 14:00'；空值返回空串。"""
    if not iso:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", iso)
    return f"{m.group(1)} {m.group(2)}" if m else iso[:16].replace("T", " ")


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的采购公告（221 栏目，15 词逐词搜标题），
    返回 records 数组（仅保留 15 词命中记录，record_key=详情直链；
    逐词搜索型特例，同 ccgp：matched_keywords 内嵌）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_records = []
    stats = {"mode": None, "keywords": []}

    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "chinalife", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    # 进站：确认列表页在位（等同截图里「集中采购 → 采购公告」入口）
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(4)
                    if "中国人寿" not in (page.title() or ""):
                        raise RuntimeError(f"页面标题异常：{page.title()!r}")
                    # 探测：无条件查一页，接口通了才逐词跑
                    probe = page.evaluate(QUERY_JS, json.dumps(
                        {"pageNo": 1, "pageSize": 5, "dto": dict(DTO_BASE)},
                        ensure_ascii=False))
                    if not probe.get("ok"):
                        raise RuntimeError(f"列表接口探测失败：{str(probe.get('raw'))[:120]}")
                    print(f"  {SITE_NAME}[{mode_name}] 探测通过 total={probe.get('total')}，"
                          f"15 词逐词搜索开始", flush=True)

                    for kw in KEYWORDS:
                        kw_in_window = 0
                        pages_stat = []
                        for page_index in range(1, MAX_PAGES + 1):
                            body = json.dumps(
                                {"pageNo": page_index, "pageSize": PAGE_SIZE,
                                 "dto": dict(DTO_BASE, title=kw)},
                                ensure_ascii=False)
                            res = page.evaluate(QUERY_JS, body)
                            if not res.get("ok"):
                                pages_stat.append({"page": page_index, "error": "接口失败"})
                                break
                            rows = res["rows"]
                            if not rows:
                                pages_stat.append({"page": page_index, "rows": 0})
                                break
                            oldest = None
                            for r in rows:
                                pub_iso = (r.get("publishDate") or "")
                                d = parse_date(pub_iso.replace("T", " ")[:19])
                                if d and (oldest is None or d < oldest):
                                    oldest = d
                                if not (d and df <= d <= dt):
                                    continue
                                title = (r.get("title") or "").strip()
                                rel_url = (r.get("url") or "").strip()
                                if not title or not rel_url:
                                    continue
                                detail_url = DETAIL_BASE + rel_url
                                raw_text = r.get("text") or ""
                                record = {
                                    "title": title,
                                    "publish_date": d.isoformat(),
                                    "publish_time": pub_iso.replace("T", " ")[:19],
                                    "detail_url": detail_url,
                                    "record_key": detail_url,
                                    "doc_type": (r.get("categoryName") or "采购公告").strip(),
                                    "purchase_mode": (r.get("purchaseModeName") or "").strip(),
                                    "buyer": (r.get("agentCompanyName") or "").strip(),
                                    "parent_org": (r.get("secondCompanyName") or "").strip(),
                                    "deadline": norm_deadline(r.get("quoteEndTime")),
                                    "get_deadline": norm_deadline(r.get("fileDownloadEndTime")),
                                    "list_excerpt": text_excerpt(raw_text),
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                }
                                raw_records.append(record)
                                kw_in_window += 1
                            pages_stat.append({"page": page_index, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                            print(f"  [{mode_name}] 「{kw}」第{page_index}页 {len(rows)} 条 "
                                  f"最早{oldest} 窗口累计{kw_in_window}", flush=True)
                            # 列表按发布时间倒序：本页最旧已早于窗口起点，后面页更旧，提前停
                            if oldest and oldest < df:
                                break
                            # total 折算页数翻完即停
                            total = int(res.get("total") or 0)
                            if page_index * PAGE_SIZE >= total:
                                break
                            time.sleep(PAGE_SLEEP)
                        stats["keywords"].append({"kw": kw, "pages": pages_stat,
                                                  "in_window": kw_in_window})
                        time.sleep(KEYWORD_SLEEP)
                    stats["mode"] = mode_name
                    break  # 该模式整轮跑完即收工，不再换模式重跑
            except Exception as e:
                print(f"  {SITE_NAME}[{mode_name}] 异常，换模式再试: {str(e)[:160]}",
                      flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError(f"{SITE_NAME}：无头与移屏有头两种模式均失败，抓取中止")

    # 按 record_key（详情直链）去重：同一公告会被多个关键词搜出，
    # 模式重试留下的半程数据也在此收敛
    seen = set()
    records = []
    for r in raw_records:
        key = r["record_key"] or r["title"]
        if key in seen:
            continue
        seen.add(key)
        # 只保留 15 词命中（搜标题按词搜，天然全命中；此处兜住极少数异常）
        text_for_match = (r["title"] + " " + r.get("list_excerpt", "")).casefold()
        matched = [k for k in KEYWORDS if k.casefold() in text_for_match]
        if matched:
            r["matched_keywords"] = matched
            records.append(r)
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
