# -*- coding: utf-8 -*-
# 中国移动采购与招标网（b2b.10086.cn）适配器
# 进站后用页内 fetch 调站点自己的列表接口（与浏览器同源，自动带 Cookie），
# 无头优先，探测失败回退「有头窗口移出屏幕」再试一遍。
# 移植自 fetch_carriers_v2.py 的 fetch_mobile（2026-12-13 实测通过）。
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

SITE_NAME = "中国移动采购与招标网"
SITE_URL = "https://b2b.10086.cn/#/biddingProcurementBulletin?type=PROCUREMENT"
PAGE_SIZE = 50
MAX_PAGES = 12

MOBILE_FETCH_JS = """async (b) => {
    const r = await fetch('/api-b2b/api-sync-es/white_list_api/b2b/publish/queryList', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        return {code: j.code, list: (j.data && j.data.content) || [],
                total: (j.data && (j.data.totalElements || j.data.total)) || null};
    } catch(e) { return {code: -1, list: [], raw: t.slice(0, 200)}; }
}"""

MOBILE_BODY = {
    "name": "", "publishType": "PROCUREMENT", "publishOneType": "PROCUREMENT",
    "purchaseType": "", "companyType": "", "size": PAGE_SIZE, "current": 1,
    "sfactApplColumn5": "PC",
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
                with new_ctx(p, "china_mobile", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(8)
                    # 探测：第 1 页通了才继续翻
                    res = page.evaluate(MOBILE_FETCH_JS,
                                        json.dumps(dict(MOBILE_BODY, current=1), ensure_ascii=False))
                    stats["probe"] = {"mode": mode_name, "code": res.get("code")}
                    if res.get("code") != 0:
                        print(f"  移动[{mode_name}] 探测失败 code={res.get('code')}", flush=True)
                        continue
                    print(f"  移动[{mode_name}] 探测通过 total={res.get('total')}", flush=True)
                    for cur in range(1, MAX_PAGES + 1):
                        res = page.evaluate(MOBILE_FETCH_JS,
                                            json.dumps(dict(MOBILE_BODY, current=cur), ensure_ascii=False))
                        if res.get("code") != 0:
                            stats["pages"].append({"page": cur, "error": res.get("code")})
                            break
                        rows = res["list"]
                        if not rows:
                            break
                        oldest = None
                        for r in rows:
                            d = parse_date(r.get("publishDate"))
                            if d and (oldest is None or d < oldest):
                                oldest = d
                            if not in_window(d, df, dt):
                                continue
                            records.append({
                                "title": (r.get("name") or "").strip(),
                                "publish_date": d.isoformat(),
                                "detail_url": SITE_URL,
                                "record_key": r.get("uuid") or "",
                                "doc_type": (r.get("publishOneType_dictText")
                                             or r.get("publishType_dictText") or "").strip(),
                                "region": (r.get("companyTypeName") or "").strip(),
                                "deadline": (r.get("tenderSaleDeadline") or "").strip(),
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                        stats["pages"].append({"page": cur, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  移动[{mode_name}] 第{cur}页 {len(rows)} 条 最早{oldest} "
                              f"窗口累计{len(records)}", flush=True)
                        # 已翻过窗口起点，后面的页更旧，提前停
                        if oldest and oldest < df:
                            break
                        time.sleep(2)
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  移动[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("中国移动：无头与移屏有头两种模式均探测失败，抓取中止")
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
