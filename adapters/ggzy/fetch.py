# -*- coding: utf-8 -*-
# 全国公共资源交易平台（www.ggzy.gov.cn）适配器
# 范围：交易公开 → 交易查询，按用户圈选口径：
#   发布时间=时间区间（窗口日）、数据来源=省平台（SOURCE_TYPE=1）、
#   业务类型=不限、信息类型=交易公告（DEAL_STAGE=0001，成交公示 0002 不抓）。
# 接口：POST /information/pubTradingInfo/getTradList（表单编码，页内 fetch 调用）。
#   参数语义（读页面 JS 确认）：DEAL_TIME 01当天/02近三天/03近十天/04近一月/05近三月/
#   06时间区间（须配 TIMEBEGIN/TIMEEND 'YYYY-MM-DD'，服务端真过滤闭区间）；
#   DEAL_PROVINCE 省级代码（110000~660000）；DEAL_STAGE 0001交易公告/0002成交公示；
#   FINDTXT 关键词；PAGENUMBER 页码从 1 起；每页固定 20 条。
#   响应 code: 200 正常 / 829 图形验证码 / 800 操作频繁 / 804 要求细化条件 / 400 参数错误。
# 硬限制：total 封顶 1000（pages 封顶 50）。全站单日公告量超 1000，直接按当天抓会丢数据，
#   对策=按 32 个省级代码分片抓再合并去重（实测广东单日 382 条/20 页，远低于上限）。
# 详情 URL：响应自带 url 字段 /information/deal/html/a/{省}/{类型}/{日期}/{id}.html，
#   直链 200 正文完整（实测）。
# 风控：无 WAF 无头一次过；请求间隔 3s 防触发 800/829；829 出现即中止本次运行
#   （页面上需人工输验证码，脚本侧无解，冷却后重跑）。829/800 中止不算失败：
#   已抓到的记录照常返回走链路（与联通验证码如实停止同口径）。
# 流程：无头优先 → 失败回退有头窗口移出屏幕。
# 15 词命中交由 common/match_keywords.py 统一复核（适配器只抓列表）。
import os
import sys
import time
import json
from datetime import datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "全国公共资源交易平台"
SITE_URL = "https://www.ggzy.gov.cn/deal/dealList.html"
PAGE_SIZE = 20            # 服务端固定 20，不可调
INTERVAL = 3.0            # 请求间隔（秒），防 800 频繁/829 验证码
MAX_PAGES_PER_PROV = 50   # 服务端 pages 封顶 50，等于不设额外限制

# 32 个省级代码（页面省份下拉框全量；660000=兵团）
PROVINCES = [
    "110000", "120000", "130000", "140000", "150000",
    "210000", "220000", "230000", "310000", "320000",
    "330000", "340000", "350000", "360000", "370000",
    "410000", "420000", "430000", "440000", "450000",
    "460000", "500000", "510000", "520000", "530000",
    "540000", "610000", "620000", "630000", "640000",
    "650000", "660000",
]

GGZY_FETCH_JS = """async (b) => {
    const r = await fetch('/information/pubTradingInfo/getTradList', {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'},
        body: b, credentials: 'include'
    });
    return await r.text();
}"""


def body(num, date_from, date_to, prov):
    return ("DEAL_STAGE=0001&SOURCE_TYPE=1&DEAL_TIME=06"
            f"&TIMEBEGIN={date_from}&TIMEEND={date_to}"
            f"&DEAL_PROVINCE={prov}&PAGENUMBER={num}")


def parse_resp(raw):
    """解析响应，返回 (code, rows, total, pages, message)。非 JSON 视为异常响应。"""
    try:
        j = json.loads(raw)
    except ValueError:
        return None, [], 0, 0, (raw or "")[:120]
    code = j.get("code")
    data = j.get("data") or {}
    rows = data.get("records") or []
    return (code, rows, int(data.get("total") or 0),
            int(data.get("pages") or 0), j.get("message") or "")


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内、省平台来源、交易公告的全量记录（不做词过滤，
    15 词命中由 common/match_keywords.py 统一处理），返回 records 数组。"""
    df = __import__("datetime").date.fromisoformat(date_from)
    dt = __import__("datetime").date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    stats = {"mode": None, "provinces": {}, "errors": [], "risk_abort": False}

    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "ggzy", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(8)

                    # 探测：广东第 1 页
                    raw = page.evaluate(GGZY_FETCH_JS, body(1, date_from, date_to, "440000"))
                    code, rows, total, pages, msg = parse_resp(raw)
                    if code != 200 or not rows:
                        print(f"  ggzy[{mode_name}] 探测失败 code={code} msg={msg}", flush=True)
                        ctx.close()
                        continue
                    print(f"  ggzy[{mode_name}] 探测通过 广东total={total}", flush=True)

                    for prov in PROVINCES:
                        prov_pages = 0
                        prov_records = 0
                        for num in range(1, MAX_PAGES_PER_PROV + 1):
                            raw = page.evaluate(GGZY_FETCH_JS,
                                                body(num, date_from, date_to, prov))
                            code, rows, total, pages, msg = parse_resp(raw)
                            if code == 829:
                                stats["errors"].append(
                                    {"province": prov, "page": num, "code": 829,
                                     "msg": "图形验证码，须人工过验后重跑"})
                                print(f"  ggzy[{mode_name}] 触发验证码(829) 中止", flush=True)
                                stats["risk_abort"] = True
                                break
                            if code == 800:
                                stats["errors"].append(
                                    {"province": prov, "page": num, "code": 800,
                                     "msg": "操作过于频繁，冷却后重跑"})
                                print(f"  ggzy[{mode_name}] 频繁限制(800) 中止", flush=True)
                                stats["risk_abort"] = True
                                break
                            if code != 200:
                                stats["errors"].append(
                                    {"province": prov, "page": num, "code": code, "msg": msg})
                                print(f"  ggzy[{mode_name}] {prov} 第{num}页 code={code} "
                                      f"msg={msg}", flush=True)
                                time.sleep(INTERVAL * 3)
                                continue
                            if not rows:
                                break
                            for r in rows:
                                rid = r.get("id") or ""
                                key = rid or (r.get("title") or "")
                                if key in seen:
                                    continue
                                seen.add(key)
                                d = parse_date(r.get("publishTime"))
                                if not in_window(d, df, dt):
                                    continue
                                u = r.get("url") or ""
                                detail = ("https://www.ggzy.gov.cn" + u) if u else SITE_URL
                                records.append({
                                    "title": (r.get("title") or "").strip(),
                                    "publish_date": d.isoformat() if d else "",
                                    "detail_url": detail,
                                    "record_key": rid,
                                    "doc_type": r.get("informationTypeText") or "交易公告",
                                    "region": r.get("provinceText") or "",
                                    "doc_code": r.get("tenderProjectCode") or "",
                                    "project_type": r.get("businessTypeText") or "",
                                    "purchase_method": "",
                                    "purchase_com": r.get("transactionSourcesPlatformText") or "",
                                    "end_time": "",
                                    "source_site": SITE_NAME,
                                    "fetch_time": fetch_time,
                                })
                                prov_records += 1
                            prov_pages = num
                            if pages and num >= pages:
                                break
                            time.sleep(INTERVAL)
                        stats["provinces"][prov] = {"pages": prov_pages,
                                                    "records": prov_records}
                        print(f"  ggzy[{mode_name}] {prov} {prov_pages}页 窗口{prov_records}",
                              flush=True)
                        if stats["risk_abort"]:
                            break
                        time.sleep(INTERVAL)

                    stats["mode"] = mode_name
                    ctx.close()
                    break
            except Exception as e:
                stats["errors"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  ggzy[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError("全国公共资源交易平台：无头与移屏有头两种模式均探测失败，抓取中止")
    if stats["risk_abort"]:
        print(f"  注意：中途触发风控提前中止，已抓窗口记录 {len(records)} 条；"
              f"冷却后重跑可补齐剩余省份", flush=True)
    print(f"  stats: {json.dumps(stats, ensure_ascii=False)}", flush=True)
    return records


def main():
    import argparse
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
