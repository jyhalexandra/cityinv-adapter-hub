# -*- coding: utf-8 -*-
# 金采网（www.cfcpn.com）适配器
# 进站后页内 fetch 调列表接口（表单参数，与浏览器同源自动带 Cookie）；
# 站点有接口频控：8 秒/请求，命中「访问过于频繁」等 65 秒重试。
# 无头优先，探测失败回退「有头窗口移出屏幕」再试一遍。
# 移植自 fetch_cfcpn.py（2026-12-13/14 实测通过）。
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

SITE_NAME = "金采网"
LIST_URL = ("http://www.cfcpn.com/jcw/sys/index/goUrl"
            "?url=modules/sys/login/list&column=cggg")
API_PATH = "/jcw/noticeinfo/noticeInfo/dataNoticeList"
# 栏目编号 → 名称；「全部公告」与四栏目重复，只抓四个具体栏目
NOTICE_TYPES = [("1", "采购公告"), ("2", "征集公告"),
                ("3", "更正公告"), ("4", "结果公告")]
PAGE_SIZE = 50          # 服务端上限 50，100 返回 0 条
MAX_PAGES = 12          # 单栏目最多翻页数（频控下按 8 秒/页，50 条/页足够日窗覆盖）
INTERVAL = 8            # 两次接口请求的间隔秒数（站点频控实测阈值以下）
BLOCK_WAIT = 65         # 命中「访问过于频繁」后的等待秒数（频控约 60 秒解除）
BLOCK_RETRY = 3         # 频控重试次数上限

CFCPN_FETCH_JS = """async (b) => {
    const r = await fetch('/jcw/noticeinfo/noticeInfo/dataNoticeList', {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                  'X-Requested-With': 'XMLHttpRequest'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        if (j.result === false) {
            return {blocked: true, message: j.message || ''};
        }
        return {blocked: false, rows: j.rows || [], total: j.total};
    } catch(e) { return {blocked: false, rows: [], error: String(e).slice(0, 200)}; }
}"""


def call_api(page, form_body, stats_log):
    """带间隔与频控重试的接口调用。返回 (rows, total)；
    频控重试耗尽时 rows=None（与「确实没有数据」的空列表区分）。"""
    body = "&".join(f"{k}={v}" for k, v in form_body.items())
    for attempt in range(1, BLOCK_RETRY + 1):
        time.sleep(INTERVAL)
        res = page.evaluate(CFCPN_FETCH_JS, body)
        if res.get("blocked"):
            print(f"    频控命中（第{attempt}次）：{res.get('message')}，等 {BLOCK_WAIT}s 重试",
                  flush=True)
            stats_log.append({"blocked": attempt, "message": res.get("message")})
            time.sleep(BLOCK_WAIT)
            continue
        return res.get("rows") or [], res.get("total")
    return None, None


def form_body(notice_type, page_no):
    # 不传日期参数：全量按时间倒序翻页，本地按窗口过滤（便于用「最早发布时间 < 窗口起点」提前停页）
    return {
        "noticeType": notice_type,
        "pageSize": PAGE_SIZE,
        "pageNo": page_no,
        "noticeState": "1",
        "isValid": "1",
        "orderBy": "publish_time+desc",
    }


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"mode": None, "pages": [], "probe": None}
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "cfcpn", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(6)
                    # 探测：全部公告第 1 页
                    rows, total = call_api(page, form_body("", 1), stats["pages"])
                    stats["probe"] = {"mode": mode_name, "rows": len(rows) if rows else 0,
                                      "total": total}
                    if not rows:
                        print(f"  金采网[{mode_name}] 探测失败 rows=0", flush=True)
                        continue
                    print(f"  金采网[{mode_name}] 探测通过 total={total}", flush=True)
                    for ntype, tname in NOTICE_TYPES:
                        for num in range(1, MAX_PAGES + 1):
                            rows, _ = call_api(page, form_body(ntype, num), stats["pages"])
                            if rows is None or not rows:
                                if rows is not None:
                                    stats["pages"].append({"type": tname, "page": num, "rows": 0})
                                break
                            oldest = None
                            for r in rows:
                                d = parse_date(r.get("publishTime"))
                                if d and (oldest is None or d < oldest):
                                    oldest = d
                                if not in_window(d, df, dt):
                                    continue
                                title = (r.get("noticeTitle") or "").strip()
                                rid = r.get("id") or ""
                                nt = str(r.get("noticeType") or ntype)
                                records.append({
                                    "title": title,
                                    "publish_date": d.isoformat(),
                                    "detail_url": (
                                        "http://www.cfcpn.com/jcw/sys/index/goUrl"
                                        f"?url=modules/sys/login/detail&column={nt}&searchVal={rid}"
                                    ),
                                    "record_key": rid,
                                    "doc_type": (r.get("purchaseTypeLable")
                                                 or r.get("purchaseTypeName") or "").strip(),
                                    "region": (r.get("area") or "").strip(),
                                    "company": (r.get("userName") or "").strip(),
                                    "notice_type": tname,
                                    "category": (r.get("labelAllId") or "").strip(),
                                    "notice_source": (r.get("noticeSource") or "").strip(),
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                })
                            stats["pages"].append({"type": tname, "page": num, "rows": len(rows),
                                                   "oldest": oldest.isoformat() if oldest else None})
                            print(f"  金采网[{mode_name}] {tname} 第{num}页 {len(rows)} 条 "
                                  f"最早{oldest} 窗口累计{len(records)}", flush=True)
                            if oldest and oldest < df:
                                break
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  金采网[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("金采网：无头与移屏有头两种模式均探测失败，抓取中止")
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
