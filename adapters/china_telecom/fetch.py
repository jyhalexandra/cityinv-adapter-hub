# -*- coding: utf-8 -*-
# 中国电信阳光采招网（caigou.chinatelecom.com.cn）适配器
# 进站后页内 fetch 调站点列表接口，逐类型栏目翻页（e2no 招标 / xi9s 询比 / e3erht 谈判），
# 无头优先，探测失败回退「有头窗口移出屏幕」再试一遍。
# 移植自 fetch_carriers_v2.py 的 fetch_telecom（2026-12-13 实测通过）。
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

SITE_NAME = "中国电信阳光采招网"
SITE_URL = "https://caigou.chinatelecom.com.cn/ctscPortal"
PAGE_SIZE = 50
MAX_PAGES = 12
MAX_PAGES_TALK = 25      # 谈判采购公告量大，页数放宽保证单日窗口覆盖

# 类型代码 → 栏目名
TELECOM_TYPES = [("e2no", "招标公告"), ("xi9s", "询比公告"), ("e3erht", "谈判采购公告")]

TELECOM_FETCH_JS = """async (b) => {
    const r = await fetch('/portal/base/announcementJoin/queryListNew', {
        method: 'POST',
        headers: {'Content-Type': 'application/json;charset=UTF-8'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        const pi = (j.data && j.data.pageInfo) || {};
        return {code: j.code, list: pi.list || [], total: pi.total};
    } catch(e) { return {code: -1, list: [], raw: t.slice(0, 200)}; }
}"""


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
                with new_ctx(p, "china_telecom", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(8)
                    # 探测：招标公告第 1 页
                    res = page.evaluate(TELECOM_FETCH_JS,
                                        json.dumps({"pageNum": 1, "pageSize": 20, "type": "e2no"}))
                    stats["probe"] = {"mode": mode_name, "code": res.get("code")}
                    if res.get("code") != 200:
                        print(f"  电信[{mode_name}] 探测失败 code={res.get('code')}", flush=True)
                        continue
                    print(f"  电信[{mode_name}] 探测通过 e2no total={res.get('total')}", flush=True)
                    for tcode, tname in TELECOM_TYPES:
                        max_pg = MAX_PAGES_TALK if tcode == "e3erht" else MAX_PAGES
                        for num in range(1, max_pg + 1):
                            res = page.evaluate(TELECOM_FETCH_JS,
                                                json.dumps({"pageNum": num, "pageSize": PAGE_SIZE,
                                                            "type": tcode}))
                            if res.get("code") != 200:
                                stats["pages"].append({"type": tname, "page": num,
                                                       "error": res.get("code")})
                                break
                            rows = res["list"]
                            if not rows:
                                break
                            oldest = None
                            for r in rows:
                                d = parse_date(r.get("createDate") or r.get("pStartDate"))
                                if d and (oldest is None or d < oldest):
                                    oldest = d
                                if not in_window(d, df, dt):
                                    continue
                                records.append({
                                    "title": (r.get("docTitle") or "").strip(),
                                    "publish_date": d.isoformat(),
                                    "detail_url": SITE_URL,
                                    "record_key": r.get("idDocCode") or r.get("id") or "",
                                    "doc_type": (r.get("docType") or tname).strip(),
                                    "region": (r.get("provinceName") or "").strip(),
                                    "doc_code": (r.get("docCode") or "").strip(),
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                })
                            stats["pages"].append({"type": tname, "page": num, "rows": len(rows),
                                                   "oldest": oldest.isoformat() if oldest else None})
                            print(f"  电信[{mode_name}] {tname} 第{num}页 {len(rows)} 条 最早{oldest} "
                                  f"窗口累计{len(records)}", flush=True)
                            if oldest and oldest < df:
                                break
                            time.sleep(2)
                        time.sleep(2)
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  电信[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("中国电信：无头与移屏有头两种模式均探测失败，抓取中止")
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
