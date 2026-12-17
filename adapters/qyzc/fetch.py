# -*- coding: utf-8 -*-
# 黔云招采电子招标采购交易平台（贵州省公共资源交易云，www.e-qyzc.com）适配器
#
# 抓取方式（2026-12-17 探针定型：A 列表抓取型 + businessName 关键词过滤）：
#   列表：POST /api/saas-portal/noauth/trans/trade/pageEs
#         请求体 pageNum/pageSize + releaseStartTime/releaseEndTime（毫秒时间戳，服务端真实过滤，
#         实测 2025 年窗口返回 2025-12-15~17 的 771 条，2026 年窗口返回 765 条，日期隔离干净）
#         + businessName 关键词（ES 检索，覆盖标题与正文项目名）
#   详情：GET  /api/saas-portal/noauth/trans/trade/getByTradeId?id=<id>&noticeType=<类型>
#         招标公告正文在 data.biddingNotice（projectOverview 项目概况 / qualificationRequirement 资格要求
#         / contactPerson 联系人 / contactNumber 电话 / bidEndTime 投标截止等 127 个字段），
#         另有公告签章文件 PDF 直链（signatureFileDto.downLoadUrl，OSS 预签名 30 分钟有效）
#
# 定型证据（curl 直调实测，2026-12-17）：
#   1. 纯 HTTP 直连可访问（无反爬、无加密参数、无 Cookie 校验），零浏览器依赖。
#      前端 axios 封装把 URL 拼成 baseUrl + "/api" + secondPath + 接口路径，
#      secondPath 常量 = "saas-portal"，故真实前缀为 /api/saas-portal。
#      直接打 /noauth/trans/... 或 /saas-portal/noauth/trans/... 都 404。
#   2. 该站是 ES 检索型：列表按发布时间倒序，totalCount 无窗口时恒显示 10000
#      （Elasticsearch from+size 万条上限，pageNum=1500 报「未知的系统错误」）。
#      全量翻页翻不到头，但日期窗口参数服务端真实生效，窗口内条数远小于万条
#      （3 天窗口 782 条，8 天窗口 1798 条/36 页），翻页可完整覆盖 → A 列表抓取型。
#   2b. 双方法交叉验证（8 天窗口 12-10~12-17）：
#       全量翻页法（空关键词翻满 1798 行 → 本地 15 词标题匹配）命中 6 条；
#       逐词搜索法（businessName 逐词调接口）命中 6 条，两条法结果集完全一致。
#   3. 查询体里 noticeType / purchaseMode 参数均不生效（传 1 仍混返回全部类型，
#      真实浏览器点「招标公告」tab 时请求体确实带 noticeType:1，服务端忽略之），
#      页面「公告类型=招标公告」的过滤靠前端完成 → 适配器抓全类型，公告类型
#      由列表行 noticeType 字段原样保留，类型筛选交给链路第二道门（规则引擎）。
#      列表行 noticeType 语义（前端 394.js noticeTypeMap）：
#      1招标公告 2变更公告 3候选人公示 4中标结果公示 5异常公示 6询价公告
#      7开标结果 8候选人变更 9中标结果变更 10最高限价公示 12合同公示
#      13交易证明 15邀请函 16变更邀请函 17征集结果公示
#   4. businessName 关键词 ES 检索真实生效：「短信」全历史 64 条（最早 2023-07），
#      8 天窗口内 6 条。检索字段含标题与项目名（businessName/purchaseProjectName）。
#   5. 列表行 noticeType 与标题文案可能错位（标题叫「XX询比采购公告」的行
#      noticeType 可能是 4=中标结果公示），类型以 noticeType 字段为准，标题仅作参考。
#
# 与云梦泽 ymzec 同平台模板（saas_zl_portal），但接口前缀与字段落位不同：
#   ymzec 前缀 /bid-api/api/truelore-business-support，本站 /api/saas-portal。
#
# 用法：
#   python3 fetch.py --date-from 2026-12-17 --date-to 2026-12-17
#   python3 fetch.py --date-from 2026-12-10 --date-to 2026-12-17 --keywords 短信 话费
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime

# 仓库内运行：从本文件三级向上即仓库根（adapters/qyzc/ → adapters/ → 仓库根），
# 词表单一出处 common/match_keywords.py。
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
from common.match_keywords import KEYWORDS  # noqa: E402

SITE_NAME = "黔云招采电子招标采购交易平台"
SITE_HOME = "https://www.e-qyzc.com/"
API_BASE = "https://www.e-qyzc.com/api/saas-portal/noauth/trans/trade"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_SIZE = 50
MAX_PAGES = 40        # 单词单窗口翻页上限（每页 50 条 = 2000 条；8 天窗口实测 1798 条/36 页）
PAGE_SLEEP = 1.2      # 页间间隔秒
KEYWORD_SLEEP = 1.5   # 词间间隔秒
REQ_RETRY = 2
RETRY_COOLDOWN = 8

NOTICE_TYPE_NAMES = {
    1: "招标公告", 2: "变更公告", 3: "候选人公示", 4: "中标结果公示",
    5: "异常公示", 6: "询价公告", 7: "开标结果公告", 8: "候选人公示-变更公示",
    9: "中标结果公示-变更公示", 10: "最高投标限价公示", 11: "最高投标限价公示-变更公示",
    12: "合同公示", 13: "交易证明", 14: "交易证明-变更公示",
    15: "邀请函", 16: "变更邀请函", 17: "征集结果公示",
}


def _ms_to_dt(ms):
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000)
    except (ValueError, OSError):
        return None


def page_es(keyword: str, page_num: int, from_ms: str, to_ms: str) -> dict:
    # 请求体字段与真实浏览器抓包一致（ noticeType/purchaseMode 等留空串，
    # 服务端本来就不认这些参数，留空与页面「全部」行为一致）。
    body = json.dumps({
        "pageNum": page_num,
        "pageSize": PAGE_SIZE,
        "releaseEndTime": to_ms,
        "releaseStartTime": from_ms,
        "bidEndTimeStart": "",
        "bidEndTimeEnd": "",
        "noticeType": "",
        "purchaseMode": "",
        "sasacPurchaseDirectory": "",
        "tradingCenterTransactionDirectory": "",
        "publishStatus": "",
        "accordingLawTender": None,
        "platformIdList": [],
        "businessName": keyword,
    }).encode("utf-8")
    last_err = None
    for attempt in range(REQ_RETRY + 1):
        try:
            req = urllib.request.Request(f"{API_BASE}/pageEs", data=body, headers={
                "Content-Type": "application/json",
                "Origin": SITE_HOME.rstrip("/"),
                "Referer": SITE_HOME,
                "User-Agent": UA,
            })
            with urllib.request.urlopen(req, timeout=40) as r:
                d = json.loads(r.read().decode("utf-8"))
            if not d.get("success"):
                raise RuntimeError(f"接口返回失败: {d.get('errCode')} {d.get('errMessage')}")
            return d.get("data") or {}
        except Exception as exc:
            last_err = exc
            if attempt < REQ_RETRY:
                time.sleep(RETRY_COOLDOWN)
    raise RuntimeError(f"黔云招采 pageEs 连续 {REQ_RETRY + 1} 次失败：{last_err}")


def matched_in(title: str) -> list:
    # 标题 15 词命中（与 common/match_keywords.py 同口径：casefold）。
    text = (title or "").casefold()
    return [k for k in KEYWORDS if k.casefold() in text]


def fetch_detail(record_key: str, notice_type) -> dict:
    # 详情接口返回 14 个子块，正文按公告类型落位（实测）：
    #   招标/询价/谈判公告 → biddingNotice（projectOverview/qualificationRequirement/
    #     bidEndTime/tenderDocGetEndTime/联系人）
    #   候选人公示(nt=3/8) → bidCandidateAnnounce（winBidCandidateList 得分/报价、
    #     qualificationRequirement、projectOverview、公示截止 endTime）
    #   中标结果公示(nt=4/9) → bidResultAnnounce（bidderForPlatFormDTOList 中标人+中标价、
    #     contactPerson/Number、supplierBasicRequirement）
    # 其余类型（变更/异常/合同等）对应子块结构未实测，原样保留整个 dict 供下游分析。
    req = urllib.request.Request(
        f"{API_BASE}/getByTradeId?id={record_key}&noticeType={notice_type}",
        headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d.get("data") or {}


def fetch_detail_text(record_key: str, notice_type) -> str:
    # 详情正文聚合纯文本（项目概况 + 资格要求 + 供应商要求），供正文级关键词复核。
    data = fetch_detail(record_key, notice_type)
    parts = []
    for block_key in ("biddingNotice", "bidCandidateAnnounce", "bidResultAnnounce"):
        block = data.get(block_key) or {}
        if not isinstance(block, dict) or not block:
            continue
        for key in ("projectOverview", "qualificationRequirement", "supplierBasicRequirement",
                    "biddingScope", "winBidPrinciple"):
            val = str(block.get(key) or "").strip()
            if val:
                parts.append(val)
        if block_key == "bidResultAnnounce":
            for b in (block.get("bidderForPlatFormDTOList") or []):
                name = str(b.get("bidderName") or "").strip()
                price = b.get("winBidPrice")
                if name:
                    parts.append(f"中标候选人：{name}" + (f" 中标价：{price}" if price else ""))
        if block_key == "bidCandidateAnnounce":
            for b in (block.get("winBidCandidateList") or []):
                name = str(b.get("bidderName") or "").strip()
                if name:
                    parts.append(f"候选人：{name}")
    return "\n".join(parts)


def detail_url(notice_id, notice_type) -> str:
    # 浏览器可打开的人类阅读详情页（SPA 路由）。
    return f"{SITE_HOME}#/trade-info-detail?id={notice_id}&noticeType={notice_type}&publishStatus=2"


def fetch(date_from: str, date_to: str, keywords: list = None) -> list:
    # keywords 缺省用 common/match_keywords.py 的 15 词（run_pipeline 两参调用兼容）。
    keywords = keywords or list(KEYWORDS)
    # 抓取 [date_from, date_to] 窗口内、关键词命中的公告（A 列表型：日期窗口交给
    # 服务端过滤 + businessName 关键词过滤，本地再做标题 15 词命中确认）。
    # ES from+size 万条上限：窗口内总条数（全类型）超 10000 时深翻页报
    # 「未知的系统错误」。日班窗口 1-3 天实测 780 条左右，远低于上限；
    # 补抓历史时按 7 天切片由调用方控制（_iter_windows）。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    from_ms = str(int(datetime(df.year, df.month, df.day).timestamp() * 1000))
    to_ms = str(int(datetime(dt.year, dt.month, dt.day, 23, 59, 59).timestamp() * 1000))

    raw = {}
    stats = []
    for kw in keywords:
        kw_pages = []
        kw_rows = 0
        total = 0
        for page_num in range(1, MAX_PAGES + 1):
            data = page_es(kw, page_num, from_ms, to_ms)
            total = data.get("totalCount") or 0
            rows = data.get("list") or []
            if not rows:
                break
            # ES 万条上限防御：窗口 total 逼近 10000 说明日期窗过大，
            # 深翻页会失败——报错终止（fast-fail），提示调用方缩小窗口。
            if int(total) >= 9500:
                raise RuntimeError(
                    f"窗口 [{date_from} ~ {date_to}] 内公告总数 {total} 逼近 ES 万条上限，"
                    f"翻页将截断。请缩小日期窗口后重试。")
            for row in rows:
                rid = str(row.get("id") or "")
                if not rid:
                    continue
                if rid not in raw:
                    raw[rid] = {"row": row, "keywords": set()}
                raw[rid]["keywords"].add(kw)
            kw_rows += len(rows)
            kw_pages.append(page_num)
            print(f"  「{kw}」第{page_num}页 {len(rows)} 条 服务端总数 {total} 累计 {kw_rows}",
                  flush=True)
            if kw_rows >= int(total):
                break
            time.sleep(PAGE_SLEEP)
        stats.append({"kw": kw, "pages": len(kw_pages), "rows": kw_rows, "total": total})
        time.sleep(KEYWORD_SLEEP)

    records = []
    for rid, item in raw.items():
        row = item["row"]
        title = str(row.get("businessName") or "").strip()
        # ES 检索字段含项目名等，标题 15 词不命中的记录如实丢弃（列表层口径）；
        # 标题未命中但项目名命中的先保留进 list_excerpt 信号，交给第二道门判断。
        hits = matched_in(title)
        project_name = str(row.get("purchaseProjectName") or "").strip()
        proj_hits = matched_in(project_name)
        if not hits and not proj_hits:
            continue

        notice_type = row.get("noticeType")
        release = _ms_to_dt(row.get("releaseTime"))
        bid_end = _ms_to_dt(row.get("bidEndTime"))
        doc_deadline = _ms_to_dt(row.get("tenderDocGetEndTime"))
        deadline = None
        for cand in (doc_deadline, bid_end):
            if cand:
                deadline = cand.strftime("%Y-%m-%d %H:%M")
                break

        records.append({
            "title": title,
            "publish_date": release.strftime("%Y-%m-%d") if release else "",
            "publish_time": release.strftime("%H:%M") if release else "",
            "detail_url": detail_url(rid, notice_type) if rid else SITE_HOME,
            "record_key": rid,
            "doc_type": NOTICE_TYPE_NAMES.get(notice_type, f"类型{notice_type}"),
            "notice_type": notice_type,
            "buyer": str(row.get("tendererName") or "").strip() or "未公布",
            "agent": str(row.get("tenderAgencyName") or "").strip() or "未公布",
            "purchase_name": str(row.get("purchaseName") or "").strip() or "未公布",
            "project_name": project_name,
            "project_code": str(row.get("purchaseProjectCode") or "").strip(),
            "section_name": str(row.get("bidSectionName") or "").strip(),
            "section_code": str(row.get("bidSectionCode") or "").strip(),
            "deadline": deadline or "未公布",
            "region": "贵州",
            "source_site": SITE_NAME,
            "matched_keywords": sorted(hits or proj_hits),
            "keyword_source": "标题" if hits else ("项目名" if proj_hits else ""),
            "search_keywords": sorted(item["keywords"]),
            "fetch_time": fetch_time,
        })

    # 发布时间倒序输出，便于人工核对
    records.sort(key=lambda r: r["publish_date"] + " " + (r.get("publish_time") or ""),
                 reverse=True)
    print(f"  黔云招采 stats：关键词行去重 {len(raw)} 条 → 标题/项目名15词命中 {len(records)} 条",
          flush=True)
    for s in stats:
        print(f"    词「{s['kw']}」 {s['pages']}页 {s['rows']}行 服务端total {s['total']}",
              flush=True)
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    parser.add_argument("--keywords", nargs="*", default=list(KEYWORDS),
                        help="搜索关键词列表，默认 common/match_keywords.py 的 15 词")
    parser.add_argument("--no-detail", action="store_true",
                        help="不调详情接口（跳过正文补筛，速度更快）")
    args = parser.parse_args()

    records = fetch(args.date_from, args.date_to, args.keywords)

    # 正文级补筛：对「项目名命中但标题未命中」的记录拉详情正文复核，
    # 正文里 15 词仍无一命中才丢弃（保守：避免 ES 项目名字段虚命中）。
    # 标题命中的记录也拉详情补全字段（联系人/中标人/公示截止），失败降级保留列表字段。
    if not args.no_detail:
        kept = []
        for r in records:
            try:
                data = fetch_detail(r["record_key"], r["notice_type"])
                block = None
                for k in ("biddingNotice", "bidCandidateAnnounce", "bidResultAnnounce"):
                    if isinstance(data.get(k), dict) and data[k]:
                        block = data[k]
                        break
                if block:
                    r["contact_person"] = str(block.get("contactPerson") or "").strip() or "未公布"
                    r["contact_number"] = str(block.get("contactNumber") or "").strip() or "未公布"
                    if block.get("signatureFileDto", {}).get("downLoadUrl"):
                        r["official_pdf"] = block["signatureFileDto"]["downLoadUrl"]
                    # 公示期截止（候选人/结果公示的公示截止时间）
                    end_dt = _ms_to_dt(block.get("endTime"))
                    if end_dt and r["doc_type"] in ("候选人公示", "中标结果公示",
                                                    "候选人公示-变更公示", "中标结果公示-变更公示"):
                        r["deadline"] = end_dt.strftime("%Y-%m-%d %H:%M")
                body_text = fetch_detail_text(r["record_key"], r["notice_type"])
                if body_text:
                    r["body_excerpt"] = body_text[:500]
                if r["keyword_source"] != "标题":
                    hits = matched_in(body_text)
                    if hits:
                        r["matched_keywords"] = sorted(set(r["matched_keywords"]) | set(hits))
                    else:
                        print(f"  正文复核剔除：{r['title'][:40]}", flush=True)
                        continue
            except Exception as exc:
                # 详情拉取失败时保守保留（有真实列表行背书），不编造正文
                print(f"  详情拉取失败保留 {r['record_key']}: {str(exc)[:80]}", flush=True)
            kept.append(r)
            time.sleep(1.0)
        records = kept

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：命中 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
