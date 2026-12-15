# -*- coding: utf-8 -*-
# 华润守正采购交易平台（www.szecp.com.cn）适配器
# 站点特征：腾讯云 EdgeOne WAF 挑战（首页强制人机验证勾选框，通过后 Cookie 放行），
#   列表数据走 GET /rcms-external-rest/content/getSZExtData?channelIds={cid}&pageNo=N&pageSize=M，
#   返回 XML（非 JSON），详情 URL 规则 /{栏目路径}/{YYYY-MM-DD}/{contentId}.html。
# 流程：无头 → 有头窗口移出屏幕 → 有头可见窗口，三档递进；
#   2026-12-14 深夜实测：只有「可见窗口」一档能过 EdgeOne 挑战（移出屏幕的窗口
#   渲染被系统节流，挑战判定不放行），该档最长等 120 秒，期间自动点击
#   「确认您是真人」复选框（坐标点击，最多 3 次）。
#   云机器（GitHub Actions）无屏幕：workflow 用 xvfb-run 提供虚拟显示器，
#   可见窗口档渲染进虚拟屏，表现待云端实测。
#   浏览器档案 profiles/szecp 持久化挑战 Cookie：首次通过后，后续访问直接放行。
import argparse
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "华润守正采购交易平台"
SITE_URL = "https://www.szecp.com.cn/"
PAGE_SIZE = 50
MAX_PAGES = 12            # 每栏目最多翻页数（50条/页 × 12页 = 600条，单日窗口足够）
CHALLENGE_WAIT_HEADLESS = 30   # 无头模式挑战等待：实测 EdgeOne 对无头必拦，30 秒足够判定
CHALLENGE_WAIT_HEADED = 120    # 有头模式挑战等待：多数直接放行，偶需人工勾选
CHECK_CLICK_MAX = 3            # 可见窗口档自动点击复选框的次数上限
# 复选框坐标：iframe (140, 212.8, 330×70) 内左上复选框，页面上约 (158, 248)
CHECK_XY = (158, 248)

# 栏目 → channelId（2026-12-14 网络层实测）
COLUMNS = [
    ("26909", "招标公告", "first_zbgg"),
    ("26910", "更正公告", "first_gbgg"),
    ("26911", "中标候选人公示", "first_zbhxwgs"),
    ("26912", "中标公告", "first_zbgg1"),
    ("26913", "终止公告", "first_zbgg2"),
    ("26915", "采购公告", "first_cggg"),
    ("26917", "变更公告", "first_bggg"),
    ("26918", "结果公告", "first_jggg"),
]

# 页内 fetch 列表接口；返回 XML 原文
SZECP_FETCH_JS = """async (url) => {
    const r = await fetch(url, {credentials: 'include'});
    return await r.text();
}"""


def wait_challenge_pass(page, max_wait, allow_click=False):
    """若落在 EdgeOne Security Verification 页，等待其通过；返回是否通过。
    allow_click=True 时（可见窗口档），每隔一段对复选框坐标补一次鼠标点击。"""
    deadline = time.time() + max_wait
    clicked = 0
    next_click = time.time() + 8
    while time.time() < deadline:
        try:
            title = page.title()
        except Exception:
            time.sleep(2)
            continue
        if "Security" not in title and "验证" not in title:
            return True
        if allow_click and clicked < CHECK_CLICK_MAX and time.time() >= next_click:
            try:
                page.mouse.move(CHECK_XY[0], CHECK_XY[1])
                time.sleep(0.4)
                page.mouse.click(CHECK_XY[0], CHECK_XY[1])
                clicked += 1
                print(f"    已点击真人复选框第 {clicked} 次", flush=True)
            except Exception as ce:
                print(f"    复选框点击异常: {str(ce)[:80]}", flush=True)
            next_click = time.time() + 15
        time.sleep(5)
    return "Security" not in page.title()


def parse_resp(text):
    """把 getSZExtData 的返回解析成 {totalCount, rows}；实测同一接口 JSON 与 XML
    两种格式都会出现，这里按首字符判别后分别解析。失败返回 None。"""
    if not text:
        return None
    s = text.strip()
    try:
        if s.startswith("{"):
            j = json.loads(s)
            if str(j.get("code")) != "S1A00000":
                return None
            data = j.get("data") or {}
            return {"totalCount": int(data.get("totalCount") or 0),
                    "rows": data.get("data") or []}
        root = ET.fromstring(s)
        if root.findtext("code") != "S1A00000":
            return None
        data = root.find("data")
        if data is None:
            return None
        rows = []
        outer = data.find("data")
        if outer is not None:
            # XML 里每条记录是最内层 <data>，子元素平铺
            for row in outer.findall("data"):
                rows.append({child.tag: (child.text or "") for child in row})
        return {"totalCount": int(data.findtext("totalCount") or 0), "rows": rows}
    except (ET.ParseError, ValueError, KeyError):
        return None


def fetch(date_from: str, date_to: str, modes=None) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。
    modes：模式栈覆盖（main 的 --probe-mode 传入），默认三档递进。"""
    modes = modes or [(True, False, False), (False, True, False), (False, False, True)]
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"mode": None, "pages": [], "probe": None}
    with sync_playwright() as p:
        for headless, offscreen, visible in modes:
            if headless:
                mode_name = "headless"
            else:
                mode_name = "headed_visible" if visible else "headed_offscreen"
            try:
                with new_ctx(p, "szecp", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(8)
                    wait_sec = CHALLENGE_WAIT_HEADLESS if headless else CHALLENGE_WAIT_HEADED
                    if not wait_challenge_pass(page, wait_sec, allow_click=visible):
                        stats["probe"] = {"mode": mode_name, "challenge": "timeout"}
                        print(f"  守正[{mode_name}] EdgeOne 挑战 {wait_sec} 秒未通过", flush=True)
                        ctx.close()
                        continue
                    time.sleep(3)
                    # 探测：招标公告第 1 页
                    probe_url = (f"{SITE_URL}rcms-external-rest/content/getSZExtData"
                                 f"?channelIds=26909&pageNo=1&pageSize={PAGE_SIZE}")
                    raw = page.evaluate(SZECP_FETCH_JS, probe_url)
                    parsed = parse_resp(raw)
                    if not parsed or not parsed.get("rows"):
                        # 页内 fetch 被拦时通常是又落回挑战页或返回 HTML，落地原始片段供排查
                        head = (raw or "")[:200].replace("\n", " ")
                        stats["probe"] = {"mode": mode_name, "ok": False, "raw_head": head}
                        print(f"  守正[{mode_name}] 探测失败 原文头部: {head}", flush=True)
                        ctx.close()
                        continue
                    stats["probe"] = {"mode": mode_name, "ok": True,
                                      "total": parsed.get("totalCount")}
                    print(f"  守正[{mode_name}] 探测通过 招标公告 total={parsed.get('totalCount')}",
                          flush=True)
                    for cid, cname, cpath in COLUMNS:
                        for num in range(1, MAX_PAGES + 1):
                            url = (f"{SITE_URL}rcms-external-rest/content/getSZExtData"
                                   f"?channelIds={cid}&pageNo={num}&pageSize={PAGE_SIZE}")
                            raw = page.evaluate(SZECP_FETCH_JS, url)
                            parsed = parse_resp(raw)
                            if not parsed:
                                stats["pages"].append({"col": cname, "page": num, "error": "parse"})
                                break
                            rows = parsed["rows"]
                            if not rows:
                                break
                            oldest = None
                            for r in rows:
                                d = parse_date(r.get("publishDate"))
                                if d and (oldest is None or d < oldest):
                                    oldest = d
                                if not in_window(d, df, dt):
                                    continue
                                content_id = str(r.get("contentId") or "")
                                pub_day = (r.get("publishDate") or "")[:10]
                                detail = (f"{SITE_URL}{cpath}/{pub_day}/{content_id}.html"
                                          if content_id and pub_day else SITE_URL)
                                records.append({
                                    "title": (r.get("title") or "").strip(),
                                    "publish_date": d.isoformat() if d else "",
                                    "detail_url": detail,
                                    "record_key": content_id,
                                    "doc_type": cname,
                                    "region": (r.get("location") or "").strip(),
                                    "doc_code": (r.get("number") or "").strip(),
                                    "business_unit": (r.get("businessUnit") or "").strip(),
                                    "purchase_type": (r.get("purchaseType") or "").strip(),
                                    "deadline": (r.get("deadline") or "").strip(),
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                })
                            stats["pages"].append({"col": cname, "page": num, "rows": len(rows),
                                                   "oldest": oldest.isoformat() if oldest else None})
                            print(f"  守正[{mode_name}] {cname} 第{num}页 {len(rows)} 条 最早{oldest} "
                                  f"窗口累计{len(records)}", flush=True)
                            if oldest and oldest < df:
                                break
                            time.sleep(2)
                        time.sleep(2)
                    stats["mode"] = mode_name
                    ctx.close()
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  守正[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("华润守正：无头/移屏有头/可见窗口三档均探测失败，抓取中止")
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    parser.add_argument("--probe-mode", default="auto",
                        choices=["auto", "visible"],
                        help="auto=三档递进；visible=只跑可见窗口档（本机调试用，"
                             "云上/xvfb 保持 auto）")
    args = parser.parse_args()
    modes = None
    if args.probe_mode == "visible":
        modes = [(False, False, True)]
    records = fetch(args.date_from, args.date_to, modes=modes)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：抓到 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
