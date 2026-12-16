# -*- coding: utf-8 -*-
# 中化数字化采购平台（e.sinochem.com）适配器
# 范围：只抓「公告大厅 → 采购项目公告 → 采购公告」栏目，即招标采购（Bid-01）
#   与非招标采购（UnBid-01）两种，其余栏目（采前预公告 Bid-10/UnBid-10/UnBid-06/
#   UnBid-00-103、资格预审 Bid-02、变更澄清 Bid-03/UnBid-03/Bid-09/UnBid-04、
#   终止 Bid-05/UnBid-02、中标候选人 Bid-04、采购结果 Bid-07/UnBid-05、
#   闲废竞价、平台服务公告）一律不抓。
# 站点特征：Vue SPA + 页内 XHR。列表数据走页内 POST
#   /sinochem-scm/gateway/obs/business/notice/outer/page/queryPageList，
#   请求体 model.combinationKeys=["Bid-01","UnBid-01"]，reqSource="1"；
#   接口不需要登录（localStorage 里 Authorization 为空串也能拿全量数据）。
#   分页 currentPage 从 1 起，limit=30；响应 data.totalCount/totalPage。
#   【重要】日期过滤参数实测无效（尝试过 startTime/endTime/beginTime/
#   publishTime/queryTime 等参数名，totalCount 均不变，服务端不过滤），
#   所以全站按发布时间倒序翻页，本地按 startTimeStr 落窗口过滤，
#   翻到早于窗口起始日的页即停。totalCount 12 万+，靠倒序+本地截断控制篇幅。
# 详情 URL 规则（点击「查看」弹出新标签实测得到）：
#   https://e.sinochem.com/#/notice/detail?noticeId={noticeId}
#   列表响应本身已带 title/发布时间/截止时间/采购人/需求类型/采购方式/PDF 链接。
# 流程：无头优先 → 失败回退「有头窗口移出屏幕」再试。
# 词过滤不在本文件做：fetch 契约返回全量窗口记录，15 词命中交 common/match_keywords.py。
import argparse
import json
import os
import sys
import time
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中化数字化采购平台"
SITE_URL = "https://e.sinochem.com/#/notice?combinationKeys=Bid-01,UnBid-01"
PAGE_SIZE = 30
MAX_PAGES = 40           # 40 页×30=1200 条余量；按最早日期截断兜底
PAGE_SLEEP = 1           # 页间间隔秒

# 只抓采购公告栏：招标采购 + 非招标采购
COMBINATION_KEYS = ["Bid-01", "UnBid-01"]

SINO_FETCH_JS = """async (b) => {
    const r = await fetch('/sinochem-scm/gateway/obs/business/notice/outer/page/queryPageList', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    return await r.text();
}"""


def body_page(page_no: int) -> str:
    """构造 queryPageList 请求体。currentPage 从 1 起。"""
    return json.dumps({
        "currentPage": page_no,
        "model": {"buCode": "", "requireTypes": [], "purchaseMethods": [],
                  "title": "", "purchaseCompanyName": "",
                  "combinationKeys": COMBINATION_KEYS, "reqSource": "1"},
        "limit": PAGE_SIZE, "pageSize": PAGE_SIZE,
        "start": (page_no - 1) * PAGE_SIZE})


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内采购公告（招标+非招标）全量记录。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"mode": None, "pages": [], "probe": None}

    def parse_rows(rows, page_no):
        """把一页接口记录转成输出记录，返回 (本页最早日期, 命中窗口条数)。"""
        oldest = None
        hit = 0
        for r in rows:
            # startTimeStr 如 '2026-12-15'；ISO 全量字段 startTime 带时区
            d = parse_date(r.get("startTimeStr") or (r.get("startTime") or "")[:10])
            if d and (oldest is None or d < oldest):
                oldest = d
            if not in_window(d, df, dt):
                continue
            hit += 1
            nid = r.get("noticeId") or ""
            detail = f"https://e.sinochem.com/#/notice/detail?noticeId={nid}" if nid \
                else SITE_URL
            records.append({
                "title": (r.get("title") or "").strip(),
                "publish_date": d.isoformat() if d else "",
                "detail_url": detail,
                "record_key": nid,
                "doc_type": r.get("noticeTypeName") or "采购公告",
                "plate_type": r.get("plateTypeName") or "",   # 招标公告/非招标公告
                "region": "",
                "doc_code": r.get("businessId") or "",
                "project_type": r.get("requireTypeDesc") or "",   # 物资/服务/工程
                "purchase_method": r.get("purchaseMethodDesc") or "",  # 询比/谈判/招标…
                "purchase_com": r.get("purchaseCompanyName") or "",
                "end_time": r.get("endTimeStr") or (r.get("endTime") or "")[:10],
                "pdf_url": r.get("pdfUrl") or r.get("preCaFileid") or "",
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
        return oldest, hit

    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "sinochem", headless=headless,
                             offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(12)
                    # 探测：第 1 页
                    raw = page.evaluate(SINO_FETCH_JS, body_page(1))
                    try:
                        j = json.loads(raw)
                        data = j.get("data") or {}
                        rows = data.get("root") or []
                    except ValueError:
                        rows, data = [], {}
                    stats["probe"] = {"mode": mode_name,
                                      "total": data.get("totalCount")}
                    if not rows:
                        head = (raw or "")[:200].replace("\n", " ")
                        print(f"  中化[{mode_name}] 探测失败 原文头部: {head}",
                              flush=True)
                        ctx.close()
                        continue
                    print(f"  中化[{mode_name}] 探测通过 total={data.get('totalCount')}",
                          flush=True)
                    total_pages = int(data.get("totalPage") or 1)
                    stop = False
                    for num in range(1, min(MAX_PAGES, total_pages) + 1):
                        # 第 1 页复用探测结果，省一次请求
                        if num == 1:
                            oldest, hit = parse_rows(rows, num)
                            page_rows = len(rows)
                        else:
                            raw = page.evaluate(SINO_FETCH_JS, body_page(num))
                            try:
                                j = json.loads(raw)
                                data = j.get("data") or {}
                                rows = data.get("root") or []
                            except ValueError:
                                stats["pages"].append({"page": num, "error": "json"})
                                break
                            page_rows = len(rows)
                            oldest, hit = parse_rows(rows, num)
                        stats["pages"].append({"page": num, "rows": page_rows,
                                               "hit": hit,
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  中化[{mode_name}] 第{num}页 {page_rows} 条 "
                              f"窗口命中{hit} 累计{len(records)}", flush=True)
                        # 倒序翻页：本页最早日期已早于窗口起始日，后续更早，停止
                        if oldest is not None and oldest < df:
                            print(f"  中化[{mode_name}] 第{num}页最早 {oldest} "
                                  f"早于窗口起始 {df}，停止翻页", flush=True)
                            stop = True
                        if not rows or stop:
                            break
                        time.sleep(PAGE_SLEEP)
                    stats["mode"] = mode_name
                    ctx.close()
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  中化[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("中化数字化采购平台：无头与移屏有头两种模式均探测失败，抓取中止")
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
