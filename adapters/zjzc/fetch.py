# -*- coding: utf-8 -*-
# 浙江政府采购网（zfcg.czt.zj.gov.cn）适配器
# 站点即政采云 luban 前端的「政府版」（siteId=110）；b.zhengcaiyun.cn 是同框架的
# 「企业版」（siteId=103），栏目编号互不通用，不要混淆。
# 防护与过法（2026-12-14 无头实测）：阿里云 WAF 只拦「非浏览器指纹的 POST」——
# curl 直接打返回 aliyun_waf_aa 挑战页，无头 Chrome 页内 fetch（同源带 Cookie）全过，
# 无验证码无频控。因此浏览器统一走 common/browser_env（防检测四要素），接口全走页内 fetch。
# 列表接口 POST /portal/category：
#   {"pageNo":N,"pageSize":15,"categoryCode":"<栏目编号>","isGov":true|false,
#    "excludeDistrictPrefix":["90","006011","H0","001111"],"_t":毫秒时间戳,
#    "publishDateBegin":"YYYY-MM-DD"}
#   publishDateBegin 服务端真实过滤（带上后 total 从 157379 降到 65），日期按天边界含当天；
#   排序发布时间倒序。详情 URL /site/detail?parentId=600007&articleId={urlencode}。
# 栏目口径（用户 2026-12-14 圈选，查父栏目即含全部子类，pathName 区分子类型）：
#   采购项目公告 110-978863 / 电子卖场公告 110-341071 / 框架协议公告 110-978920 /
#   其他政府采购公告 110-789803（均 isGov=true）+ 非政府采购公告 110-115691（isGov=false）。
#   排除：采购意向/意见征询/更正公告/采购结果公告/采购合同公告/履约验收/监管公告。
# 已知特性：同一条公告会挂多个栏目（实测 21 条跨栏目重复），按 record_key 全量去重。
import argparse
import json
import os
import sys
import time
from datetime import date, datetime
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import open_with_fallback  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "浙江政府采购网"
LIST_URL = ("https://zfcg.czt.zj.gov.cn/site/category"
            "?parentId=600007&childrenCode=ZcyAnnouncement")
# 目标栏目：(编号, isGov, 栏目名)
NOTICE_CATEGORIES = [
    ("110-978863", True, "采购项目公告"),
    ("110-341071", True, "电子卖场公告"),
    ("110-978920", True, "框架协议公告"),
    ("110-789803", True, "其他政府采购公告"),
    ("110-115691", False, "非政府采购公告"),
]
EXCLUDE_DISTRICT_PREFIX = ["90", "006011", "H0", "001111"]  # 与站点默认请求一致
PAGE_SIZE = 15          # 站点页面用的就是 15
MAX_PAGES = 60          # 单栏目翻页上限（正常窗口几天内远用不满）
INTERVAL = 2            # 两次接口请求间隔秒数


def ms_to_date(ms):
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000).date()
    except (ValueError, OSError):
        return None


# 页内 fetch 调站点自己的接口：与页面同源自动带 Referer/Cookie，可过阿里云 WAF
ZJ_FETCH_JS = """async (args) => {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 20000);
    try {
        const r = await fetch('/portal/category', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(args.body),
            credentials: 'include', signal: ctl.signal
        });
        const t = await r.text();
        if (t.indexOf('aliyun_waf_aa') !== -1 || t.indexOf('renderData') !== -1) {
            return {blocked: true, message: 'waf_challenge'};
        }
        const j = JSON.parse(t);
        const d = (j.result && j.result.data) || {};
        return {blocked: false, rows: d.data || [], total: d.total};
    } catch(e) { return {blocked: false, rows: [], error: String(e).slice(0, 200)}; }
    finally { clearTimeout(timer); }
}"""


def call_api(page, code, is_gov, page_no, date_from):
    """带间隔的接口调用。返回 (rows, total)；被 WAF 拦时 rows=None。"""
    time.sleep(INTERVAL)
    body = {
        "pageNo": page_no,
        "pageSize": PAGE_SIZE,
        "categoryCode": code,
        "isGov": is_gov,
        "excludeDistrictPrefix": EXCLUDE_DISTRICT_PREFIX,
        "_t": int(time.time() * 1000),
        "publishDateBegin": date_from.isoformat(),  # 服务端过滤窗口起点
    }
    res = page.evaluate(ZJ_FETCH_JS, {"body": body})
    if res.get("blocked"):
        print(f"  浙江政采 WAF 拦截：{res.get('message')}", flush=True)
        return None, None
    if res.get("error"):
        print(f"  浙江政采 解析异常：{res.get('error')}", flush=True)
        return [], None
    return res.get("rows") or [], res.get("total")


def build_record(r, cname, fetch_time):
    d = ms_to_date(r.get("publishDate"))
    aid = r.get("articleId") or ""
    opening = r.get("bidOpeningTime")
    return {
        "title": (r.get("title") or "").strip(),
        "publish_date": d.isoformat() if d else "",
        "detail_url": (
            "https://zfcg.czt.zj.gov.cn/site/detail"
            f"?parentId=600007&articleId={quote(aid, safe='')}"
        ),
        "record_key": aid,
        "doc_type": (r.get("pathName") or "").strip(),
        "region": (r.get("districtName") or "").strip(),
        "company": (r.get("author") or "").strip(),
        "project_name": (r.get("projectName") or "").strip(),
        "purchase_name": (r.get("purchaseName") or "").strip(),
        "catalog": (r.get("gpCatalogName") or "").strip(),
        "budget_price": (str(r.get("budgetPrice")) if r.get("budgetPrice") is not None else "").strip(),
        "bid_opening_time": (
            datetime.fromtimestamp(opening / 1000).strftime("%Y-%m-%d %H:%M:%S")
            if opening else ""
        ),
        "notice_type": cname,
        "source_site": SITE_NAME,
        "fetch_time": fetch_time,
    }


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回全量窗口记录（跨栏目去重后）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    records = []
    stats = {"mode": None, "pages": [], "probe": None}

    with sync_playwright() as p:
        ctx, page, mode = open_with_fallback(p, "zjzc")
        try:
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60000)
            time.sleep(8)
            # 探测：采购项目公告第 1 页
            rows, total = call_api(page, NOTICE_CATEGORIES[0][0],
                                   NOTICE_CATEGORIES[0][1], 1, df)
            stats["probe"] = {"mode": mode, "rows": len(rows) if rows else 0, "total": total}
            if rows is None:
                raise RuntimeError("浙江政采 首页探测被 WAF 拦截，按铁律中止链路")
            if not rows:
                print("  浙江政采 首页探测 0 条（窗口内无公告），继续跑其余栏目", flush=True)
            else:
                print(f"  浙江政采[{mode}] 探测通过 total={total}", flush=True)

            for code, is_gov, cname in NOTICE_CATEGORIES:
                seen_keys = set()
                fetched = 0
                truncated = False
                for num in range(1, MAX_PAGES + 1):
                    rows, total = call_api(page, code, is_gov, num, df)
                    if rows is None:
                        break
                    if not rows:
                        stats["pages"].append({"cat": cname, "page": num, "rows": 0})
                        break
                    fetched += len(rows)
                    page_max = None
                    n_new = 0
                    for r in rows:
                        d = ms_to_date(r.get("publishDate"))
                        if d and (page_max is None or d > page_max):
                            page_max = d
                        aid = r.get("articleId") or ""
                        if aid in seen_keys:
                            continue
                        seen_keys.add(aid)
                        if not (d and df <= d <= dt):
                            continue
                        records.append(build_record(r, cname, fetch_time))
                        n_new += 1
                    stats["pages"].append({
                        "cat": cname, "page": num, "rows": len(rows),
                        "in_window_new": n_new, "cum": len(records),
                        "page_max": page_max.isoformat() if page_max else None,
                    })
                    print(f"  浙江政采[{mode}] {cname} 第{num}页 {len(rows)} 条 "
                          f"新入窗{n_new} 累计{len(records)} 本页最新{page_max}", flush=True)
                    # 倒序列表：整页最新一条都早于窗口起点，后面页更旧，提前收工
                    if page_max and page_max < df:
                        break
                    # 接口返回的 total 已全部取完，正常收工
                    if total and fetched >= total:
                        break
                else:
                    truncated = True
                    print(f"  浙江政采 {cname} 达到 MAX_PAGES={MAX_PAGES} 截断", flush=True)
                if truncated:
                    stats["pages"].append({"cat": cname, "truncated": True,
                                           "max_pages": MAX_PAGES})
            stats["mode"] = mode
        finally:
            ctx.close()

    # 全量按 record_key 去重：同一条公告会挂载在多个栏目，
    # 首见栏目保留，后续重复丢弃；record_key 缺失时用标题兜底
    seen = set()
    uniq = []
    for r in records:
        key = r["record_key"] or r["title"]
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)

    if not uniq:
        raise RuntimeError("浙江政采进站失败：窗口内一条公告都没拿到（WAF 拦截？），按铁律中止链路")
    print(f"  浙江政采 stats：原始 {len(records)} 条 / 去重后 {len(uniq)} 条 / "
          f"模式 {stats['mode']} / 探测 {stats['probe']}", flush=True)
    return uniq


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
