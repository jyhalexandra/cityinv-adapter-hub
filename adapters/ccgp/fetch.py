# -*- coding: utf-8 -*-
# 中国政府采购网（www.ccgp.gov.cn）适配器 · 真实 Chrome + CDP 挂载版
#
# 站点侦察结论（2026-12-14/15 实测）：
#   1. ccgp 无开放 JSON 接口。搜索走 search.ccgp.gov.cn/bxsearch（GET，HTML 结果页），
#      即首页右上角「采购公告 + 关键词 + 搜标题」表单的提交目标。
#   2. 反爬两道闸（血泪实测）：
#      a. 裸请求/无 Cookie →「频繁访问」拦截页；
#      b. Chrome for Testing 无头/移屏指纹（即便种了 Cookie）→ 直接 403 Forbidden
#         （PS-XNN WAF，12-14 曾把本机出口 IP 封了十几个小时）。
#      唯一通路（12-15 实测放行）：普通方式拉起真实 Google Chrome（subprocess、
#      零自动化注入、窗口移屏外）+ connect_over_cdp 挂载 —— 与联通瑞数同法。
#   3. bxsearch 表单参数：searchtype=1 搜标题 / 2 全文；page_index 页码；
#      bidSort=0；pinMu=0 品目不限；bidType=0 类型不限；kw=关键词；dbselect=bidx。
#      注意：GET 直链带的 start_time/end_time/timeType 会被服务端忽略，站点固定
#      返回「近 7 天」窗口，日期过滤全部在本地做。
#   4. 结果页结构：
#      - 总数：div 里「共找到 <span>N</span> 条内容」
#      - 列表：ul.vT-srch-result-list-bid > li，每 li：
#        a(href=详情URL, 标题，命中词被 <font color=red> 包裹) +
#        p(正文摘要) + span(发布时间 | 采购人：… | 代理机构：… | <strong>公告类型</strong> | 地区)
#      - 每页 10 条，不足一页时无分页条。
#   5. 频控：请求间隔 8s+ 起步（门槛低），被拦冷却 90s 重种 Cookie。
#      搜标题按 15 词逐词搜，命中词天然带出；标题里的 <font color=red> 标记
#      清洗后即为命中词，免费的白名单！
# 云机器（GitHub Actions）：runner 自带 google-chrome，find_chrome 直接可用；
#   PS-XNN 对数据中心 IP 的态度待云端实测（联通瑞数放行先例）。
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime
from urllib.parse import quote

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.date_utils import parse_date  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国政府采购网"
SITE_URL = "https://www.ccgp.gov.cn/index.shtml"
SEARCH_API = "//search.ccgp.gov.cn/bxsearch"

# 本机档案放系统临时区（各机独立，不进仓库）
PROFILE_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "ccgp_chrome_profile")
CANDIDATE_PORTS = [9265, 9295, 9325]   # 避开联通 9263/9293/9322 等常驻端口

# 15 词命中词表（与 common/match_keywords.py 一致；搜标题按词逐个搜）
KEYWORDS = [
    "短信", "短消息", "闪信", "异网", "阅信", "验证码", "5G消息",
    "物联网卡", "物联网通信", "物联卡", "车联网卡",
    "话费", "通讯费",
    "语音线路", "语音能力",
]

INTERVAL = 8            # 两次搜索请求间隔秒数下限
INTERVAL_JITTER = 4     # 随机抖动上限
COOLDOWN_ON_BLOCK = 90  # 命中拦截后的冷却秒数
MAX_PAGES = 10          # 单关键词翻页上限（每页 10 条，够覆盖窗口）

# 云机器（GitHub ubuntu-latest）预装 google-chrome；本机 macOS 找日常 Chrome
def find_chrome():
    for c in (shutil.which("google-chrome"), shutil.which("google-chrome-stable"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if c and os.path.exists(c):
            return c
    raise RuntimeError("找不到 Chrome 可执行文件（google-chrome / 日常 Chrome）")


def cdp_alive(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("Browser"))
    except Exception:
        return False


def port_free(port):
    """裸 socket 探测端口占用（与联通适配器同法，绕开代理环境变量干扰）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(s, "set_proxy"):
            s.set_proxy(None)
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) != 0


def launch_chrome():
    """普通方式拉起 Chrome：subprocess 直接启动，零自动化注入，参数保持干净。"""
    chrome = find_chrome()
    for port in CANDIDATE_PORTS:
        if not port_free(port):
            continue
        args = [chrome, f"--remote-debugging-port={port}",
                f"--user-data-dir={PROFILE_DIR}",
                "--no-first-run", "--no-default-browser-check",
                "--window-size=1440,900"]
        if sys.platform == "darwin":
            # 本机沙箱环境 Chrome 的沙箱/GPU 子进程起不来会整机退出（实测 stderr 铁证）
            args += ["--no-sandbox", "--disable-gpu",
                     "--window-position=-32000,-32000"]
        if sys.platform == "linux":
            args += ["--no-sandbox", "--disable-gpu"]      # CI 无特权沙箱需要
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            if cdp_alive(port):
                print(f"  ccgp 真实 Chrome 已启动 :{port}（pid {proc.pid}）", flush=True)
                return proc, f"http://127.0.0.1:{port}"
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()
    raise RuntimeError("Chrome 启动失败：候选端口都无法拉起")


def is_blocked(page):
    """检测「频繁访问」拦截页 / 403 Forbidden。"""
    try:
        title = page.title()
        if "403" in title or "频繁" in title:
            return True
        html = page.content()
        return ("频繁访问" in html[:4000]) or ("403 Forbidden" in html[:4000])
    except Exception:
        return True


def build_search_url(kw, page_index):
    """bxsearch 搜标题；时间参数服务端会忽略，日期过滤全在本地做。"""
    params = (
        f"searchtype=1&page_index={page_index}&bidSort=0&pinMu=0&bidType=0"
        f"&kw={quote(kw, safe='')}&dbselect=bidx"
    )
    return f"https:{SEARCH_API}?{params}"


def parse_total(page):
    """从「共找到 <span>N</span> 条内容」取总数；取不到返回 None。"""
    try:
        text = page.locator("div[style='font-size:14px']").first.inner_text()
    except Exception:
        return None
    m = re.search(r"共找到\s*(\d+)\s*条内容", text)
    return int(m.group(1)) if m else None


# 公告类型词（结果页 <strong> 包裹；inner_text 里会粘到代理机构段尾，
# 从竖线分段里识别更稳）
TYPE_WORDS = ["公开招标", "招标公告", "更正公告", "中标公告", "成交公告",
              "结果公告", "终止公告", "资格预审", "单一来源公告和公示",
              "竞争性谈判", "询价公告", "合同公告", "废标公告"]


def parse_list(page):
    """解析 ul.vT-srch-result-list-bid > li，返回行数组。"""
    items = page.locator("ul.vT-srch-result-list-bid li").all()
    rows = []
    for it in items:
        try:
            a = it.locator("a").first
            href = a.get_attribute("href") or ""
            title = (a.inner_text() or "").strip()
            if not title:
                continue
            title = re.sub(r"\s+", " ", title)
            span_text = ""
            try:
                span_text = it.locator("span").first.inner_text() or ""
            except Exception:
                pass
            span_text = re.sub(r"\s+", " ", span_text)
            row = {
                "title": title,
                "detail_url": href,
                "publish_time": "",
                "company": "",      # 采购人
                "agent": "",        # 代理机构
                "doc_type": "",     # 公告类型（strong）
                "region": "",       # 地区
            }
            m = re.search(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})", span_text)
            if m:
                row["publish_time"] = (f"{m.group(1)}-{int(m.group(2)):02d}"
                                       f"-{int(m.group(3)):02d}")
            mb = re.search(r"采购人[：:]\s*([^|]+?)\s*(?:代理机构|\|)", span_text)
            if mb:
                row["company"] = mb.group(1).strip()
            ma = re.search(r"代理机构[：:]\s*([^|]+?)(?:\s*\S*公告|\s*\S*公示|\|)", span_text)
            if ma:
                row["agent"] = ma.group(1).strip()
            segs = [s.strip() for s in span_text.split("|") if s.strip()]
            for seg in segs:
                for tw in TYPE_WORDS:
                    if tw in seg:
                        row["doc_type"] = tw
                        break
                if row["doc_type"]:
                    break
            if not row["doc_type"]:
                for st in it.locator("strong").all():
                    stt = (st.inner_text() or "").strip()
                    if stt:
                        row["doc_type"] = stt
                        break
            # 地区：从竖线分段里找「纯中文短段」；「服务/工程/货物」类目段与
            # 「非网上商城采购」标记段（藏在第二个 strong 里）都排除
            for seg in reversed(segs[1:]):
                if (re.fullmatch(r"[\u4e00-\u9fa5]{2,8}", seg)
                        and not re.search(r"采购人|代理机构|公告|公示|商城|服务|工程|货物", seg)):
                    row["region"] = seg
                    break
            rows.append(row)
        except Exception:
            continue
    return rows


def goto_search(page, kw, page_index):
    """跳到搜索结果页。返回 (被拦?, rows, total)。超时按被拦处理走冷却重试。"""
    url = build_search_url(kw, page_index)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        print(f"  ccgp 「{kw}」第{page_index}页 goto 异常：{str(e)[:80]}", flush=True)
        return True, [], None
    time.sleep(7)
    if is_blocked(page):
        return True, [], None
    rows = parse_list(page)
    total = parse_total(page)
    return False, rows, total


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告（15 词逐词搜标题，天然带命中词），
    返回 records 数组（仅保留词命中且日期在窗口内的记录）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    stats = {"pages": [], "blocked_events": []}
    proc, cdp = launch_chrome()
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(cdp)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            # 首页种 Cookie（真实 Chrome 首访即可放行，12-15 实测）；
            # 两次都被拦说明 IP 已被封禁，fast-fail 抛错（不静默返回空）
            page.goto(SITE_URL, wait_until="domcontentloaded", timeout=60000)
            time.sleep(8)
            if is_blocked(page):
                print("  ccgp 首页被拦（IP 封禁未解除），冷却后重试一次", flush=True)
                stats["blocked_events"].append({"where": "home"})
                time.sleep(COOLDOWN_ON_BLOCK)
                page.goto(SITE_URL, wait_until="domcontentloaded", timeout=60000)
                time.sleep(8)
                if is_blocked(page):
                    raise RuntimeError("ccgp 首页二次被拦（IP 封禁），抓取中止")
            print(f"  ccgp 首页通过 title={page.title()[:30]}", flush=True)

            raw_records = []
            for kw in KEYWORDS:
                kw_in_window = 0
                for page_index in range(1, MAX_PAGES + 1):
                    time.sleep(INTERVAL + (int(time.time()) % INTERVAL_JITTER))
                    blocked, rows, total = goto_search(page, kw, page_index)
                    if blocked:
                        print(f"  ccgp 「{kw}」第{page_index}页拦截，冷却 {COOLDOWN_ON_BLOCK}s", flush=True)
                        stats["blocked_events"].append({"kw": kw, "page": page_index})
                        time.sleep(COOLDOWN_ON_BLOCK)
                        try:
                            page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                            time.sleep(8)
                        except Exception:
                            pass
                        blocked, rows, total = goto_search(page, kw, page_index)
                        if blocked:
                            print(f"  ccgp 「{kw}」第{page_index}页二次拦截，弃抓", flush=True)
                            break
                    if not rows:
                        stats["pages"].append({"kw": kw, "page": page_index, "rows": 0})
                        break
                    for r in rows:
                        d = parse_date(r["publish_time"])
                        if d and not (df <= d <= dt):
                            continue
                        raw_records.append({
                            "title": r["title"],
                            "publish_date": d.isoformat() if d else "",
                            "detail_url": r["detail_url"],
                            "record_key": r["detail_url"],
                            "doc_type": r["doc_type"],
                            "region": r["region"],
                            "company": r["company"],
                            "agent": r["agent"],
                            "budget_price": "",
                            "notice_type": "采购公告",
                            "source_site": SITE_NAME,
                            "matched_keywords": [k for k in KEYWORDS if k in r["title"]],
                            "search_keyword": kw,
                            "fetch_time": fetch_time,
                        })
                        kw_in_window += 1
                    stats["pages"].append({"kw": kw, "page": page_index, "rows": len(rows),
                                           "total": total, "in_window_cum": kw_in_window})
                    print(f"  ccgp 「{kw}」第{page_index}页 {len(rows)} 条"
                          f"{'（共'+str(total)+'条）' if total else ''} 入窗累计{kw_in_window}",
                          flush=True)
                    # 每页 10 条：本页取完或整页都早于窗口起点即收工
                    if total and page_index * 10 >= total:
                        break
                    if rows and all(r["publish_time"] and r["publish_time"] < date_from
                                    for r in rows):
                        break
            browser.close()
    finally:
        time.sleep(1)
        proc.terminate()

    # 按 record_key（详情 URL）去重：同一公告会被多个关键词搜出
    seen = set()
    for r in raw_records:
        key = r["record_key"] or r["title"]
        if key in seen:
            continue
        seen.add(key)
        # 只保留 15 词命中（matched_keywords 非空）——搜标题按词搜，天然全命中，
        # 此过滤兜住「窗口内但标题无词」的极少数情况
        if r["matched_keywords"]:
            records.append(r)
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
