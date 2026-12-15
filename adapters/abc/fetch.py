# -*- coding: utf-8 -*-
# 中国农业银行农银e采平台（jc.abchina.com.cn）适配器
# 范围：只抓「招标专区 → 招标(资审)公告」栏（messageType=3），不含变更/中标结果。
# 站点特征：Vue SPA（hash 路由），列表走页内 POST /gateway/puc/portalMessage/queryInviteMessageForEie；
#   beginTime/endTime 是毫秒时间戳（服务端真过滤，闭区间）；无 WAF/验证码，无头一次过。
#   详情 URL 可直接拼：/puc/#/noticeDetail?messageId={messageId}（currentPage 可省，
#   公告正文全量渲染，双击列表标题开新标签即此地址）。
#   详情正文由 POST /gateway/puc/portalMessage/queryPortalMessageDetailForEie
#   按 messageId 加载，正文含招标编号/项目简介等，列表层拿不到的字段在正文里有。
# 流程：无头优先 → 探测失败回退「有头窗口移出屏幕」再试。
import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, time as dtime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国农业银行·农银e采平台"
SITE_URL = "https://jc.abchina.com.cn/puc/#/biddingPage"
PAGE_SIZE = 50
MAX_PAGES = 12           # 每日量约 25 条，12 页余量充足
RE = "<font[^>]*>|</font>"   # 标题里的 <font color=red>[重发公告]</font> 清洗用

# 招标(资审)公告；变更=4、中标结果公示=5，按用户要求不抓
MESSAGE_TYPE = "3"

ABC_FETCH_JS = """async (b) => {
    const r = await fetch('/gateway/puc/portalMessage/queryInviteMessageForEie', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    return await r.text();
}"""

# projectType 字典（首屏与接口对照实测）
PROJECT_TYPES = {1: "货物", 2: "服务", 3: "工程"}


def day_bounds_ms(d):
    """date → 当日 00:00:00 与 23:59:59 的毫秒时间戳（本地时区，与站点行为对齐）。"""
    start = int(datetime.combine(d, dtime.min).timestamp() * 1000)
    end = int(datetime.combine(d, dtime.max).timestamp() * 1000)
    return start, end


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的招标(资审)公告，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    begin_ms, end_ms = day_bounds_ms(df)[0], day_bounds_ms(dt)[1]
    records = []
    stats = {"mode": None, "pages": [], "probe": None}
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "abc", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(10)
                    # 探测：招标(资审)公告第 1 页
                    raw = page.evaluate(ABC_FETCH_JS, json.dumps({
                        "pageInfo": {"current": 1, "size": PAGE_SIZE},
                        "beginTime": begin_ms, "endTime": end_ms,
                        "cOidOrgunit": None, "messageType": MESSAGE_TYPE,
                        "publishColumn": 2}))
                    try:
                        j = json.loads(raw)
                        v = j.get("value") or {}
                        rows = v.get("records") or []
                    except ValueError:
                        rows, v = [], {}
                    stats["probe"] = {"mode": mode_name, "total": v.get("total")}
                    if not rows:
                        head = (raw or "")[:200].replace("\n", " ")
                        print(f"  农行[{mode_name}] 探测失败 原文头部: {head}", flush=True)
                        ctx.close()
                        continue
                    print(f"  农行[{mode_name}] 探测通过 total={v.get('total')}", flush=True)
                    total_pages = int(v.get("pages") or 1)
                    for num in range(1, min(MAX_PAGES, total_pages) + 1):
                        raw = page.evaluate(ABC_FETCH_JS, json.dumps({
                            "pageInfo": {"current": num, "size": PAGE_SIZE},
                            "beginTime": begin_ms, "endTime": end_ms,
                            "cOidOrgunit": None, "messageType": MESSAGE_TYPE,
                            "publishColumn": 2}))
                        try:
                            j = json.loads(raw)
                            v = j.get("value") or {}
                            rows = v.get("records") or []
                        except ValueError:
                            stats["pages"].append({"page": num, "error": "json"})
                            break
                        if not rows:
                            break
                        oldest = None
                        for r in rows:
                            d = parse_date((r.get("startTime") or "")[:10])
                            if d and (oldest is None or d < oldest):
                                oldest = d
                            if not in_window(d, df, dt):
                                continue
                            title = r.get("messageTitle") or ""
                            # 标题里的红字标注是 HTML，清洗成纯文本
                            title = re.sub(RE, "", title).strip()
                            ptype = PROJECT_TYPES.get(r.get("projectType"), "")
                            mid = r.get("messageId") or ""
                            detail = (f"https://jc.abchina.com.cn/puc/#/noticeDetail"
                                      f"?messageId={mid}") if mid else SITE_URL
                            records.append({
                                "title": title,
                                "publish_date": d.isoformat() if d else "",
                                "detail_url": detail,
                                "record_key": mid,
                                "doc_type": "招标(资审)公告",
                                "region": "",
                                "doc_code": "",
                                "project_type": ptype,
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                        stats["pages"].append({"page": num, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  农行[{mode_name}] 第{num}页 {len(rows)} 条 窗口累计{len(records)}",
                              flush=True)
                        time.sleep(2)
                    stats["mode"] = mode_name
                    ctx.close()
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  农行[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("农银e采：无头与移屏有头两种模式均探测失败，抓取中止")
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
