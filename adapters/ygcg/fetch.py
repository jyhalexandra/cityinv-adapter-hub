# -*- coding: utf-8 -*-
# 深圳交易集团·深圳阳光采购平台（ygcg.szexgrp.com）适配器
# 范围：只抓「交易信息 → 公告类型=采购公告」（对应 fields 参数 jygg_gglxmc=采购公告），
#   采购方式/发布时间保持页面的「全部」默认态，其余公告类型（邀请函/变更公告/
#   候选人公示/结果公示等）一律不抓。
# 站点特征：服务端渲染 + 页内 XHR 混合。列表数据走页内 POST /api/v1/trade/content/page，
#   参数 channelId=4161、siteId=216；公告类型筛选项是 fields 数组：
#   [{"fieldName":"jygg_gglxmc","fieldValue":"采购公告"}]。
#   releaseTimeBegin/releaseTimeEnd 接受 'YYYY-MM-DD HH:mm:ss' 字符串（服务端真过滤）。
#   size=50 实测可用；响应 data.totalElements/totalPages 计算总页数。
#   无 WAF/验证码，无头一次过。
# 详情 URL 规则（页内点击捕获 window.open 得到）：
#   /jyxxDetails.htm?bidSectionNumber={标段号}&contentId={contentId}&code=cggg
#   直达 200，正文含项目名称/编号/地址/采购方式/资金来源/项目概况等。
# 流程：无头优先 → 失败回退「有头窗口移出屏幕」再试。
import argparse
import json
import os
import sys
import time
from datetime import date, datetime, time as dtime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "深圳阳光采购平台"
SITE_URL = "https://ygcg.szexgrp.com/jyxx"
PAGE_SIZE = 50
MAX_PAGES = 12           # 单日数百条时按最早日期截断，12 页×50=600 条余量

# 招标采购公告（渠道 4161=交易信息）
CHANNEL_ID = 4161
SITE_ID = 216
NOTICE_TYPE_FIELD = [{"fieldName": "jygg_gglxmc", "fieldValue": "采购公告"}]

SZ_FETCH_JS = """async (b) => {
    const r = await fetch('/api/v1/trade/content/page', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    return await r.text();
}"""


def window_bounds(date_from: str, date_to: str):
    """'YYYY-MM-DD' × 2 → (起始日 00:00:00, 结束日 23:59:59) 两个字符串。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    begin = datetime.combine(df, dtime.min).strftime("%Y-%m-%d %H:%M:%S")
    end = datetime.combine(dt, dtime.max).strftime("%Y-%m-%d %H:%M:%S")
    return begin, end


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内公告类型=采购公告的记录，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    begin_s, end_s = window_bounds(date_from, date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"mode": None, "pages": [], "probe": None}

    def body(num):
        return json.dumps({
            "channelId": CHANNEL_ID,
            "fields": NOTICE_TYPE_FIELD,
            "title": "", "bidSectionNumber": "", "purchaseCom": "",
            "releaseTimeBegin": begin_s, "releaseTimeEnd": end_s,
            "siteId": SITE_ID, "page": num, "size": PAGE_SIZE, "keyword": ""})

    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "ygcg", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(10)
                    # 探测：采购公告第 0 页
                    raw = page.evaluate(SZ_FETCH_JS, body(0))
                    try:
                        j = json.loads(raw)
                        data = (j.get("data") or {})
                        rows = data.get("content") or []
                    except ValueError:
                        rows, data = [], {}
                    stats["probe"] = {"mode": mode_name,
                                      "total": data.get("totalElements")}
                    if not rows:
                        head = (raw or "")[:200].replace("\n", " ")
                        print(f"  阳光采购[{mode_name}] 探测失败 原文头部: {head}", flush=True)
                        ctx.close()
                        continue
                    print(f"  阳光采购[{mode_name}] 探测通过 total={data.get('totalElements')}",
                          flush=True)
                    total_pages = int(data.get("totalPages") or 1)
                    for num in range(0, min(MAX_PAGES, total_pages)):
                        raw = page.evaluate(SZ_FETCH_JS, body(num))
                        try:
                            j = json.loads(raw)
                            data = j.get("data") or {}
                            rows = data.get("content") or []
                        except ValueError:
                            stats["pages"].append({"page": num, "error": "json"})
                            break
                        if not rows:
                            break
                        oldest = None
                        for r in rows:
                            d = parse_date((r.get("releaseTime") or "")[:10])
                            if d and (oldest is None or d < oldest):
                                oldest = d
                            if not in_window(d, df, dt):
                                continue
                            sec = r.get("bidSectionNumber") or ""
                            cid = r.get("contentId") or ""
                            if sec and cid:
                                detail = (f"https://ygcg.szexgrp.com/jyxxDetails.htm"
                                          f"?bidSectionNumber={sec}&contentId={cid}"
                                          f"&code=cggg")
                            else:
                                detail = SITE_URL
                            records.append({
                                "title": (r.get("noticeTitle")
                                          or r.get("bidSectionName") or "").strip(),
                                "publish_date": d.isoformat() if d else "",
                                "detail_url": detail,
                                "record_key": r.get("noticeId") or f"{cid}",
                                "doc_type": r.get("noticeTypeName") or "采购公告",
                                "region": r.get("projectRegion") or "",
                                "doc_code": sec,
                                "project_type": r.get("purchaseType") or "",
                                "purchase_method": r.get("purchaseMethod") or "",
                                "purchase_com": r.get("purchaseCom") or "",
                                "end_time": r.get("noticeEndTime") or "",
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                        stats["pages"].append({"page": num, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  阳光采购[{mode_name}] 第{num+1}页 {len(rows)} 条 "
                              f"窗口累计{len(records)}", flush=True)
                        time.sleep(2)
                    stats["mode"] = mode_name
                    ctx.close()
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  阳光采购[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("深圳阳光采购平台：无头与移屏有头两种模式均探测失败，抓取中止")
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
