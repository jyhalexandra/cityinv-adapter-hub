# -*- coding: utf-8 -*-
# 中银三星人寿保险有限公司官网采购专栏（www.boc-samsunglife.cn，栏目 GW640）适配器
# —— UI 翻页 + CDP Network 域截响应体型（普通 Chrome + CDP 挂载）。
#
# 站点侦察结论（2026-12-24 探针与 diag 系列实测）：
#   1. 官网是 React(umi) SPA，列表数据走 POST /api/v1/bocsamsung/pc/component/
#      column/contentPageByColumnCode，响应是明文 JSON：
#      data.list[]{id, title, columnId, contentUrl(OSS 相对路径), showDate,
#      gmtCreated, resourceType, url}，按 showDate 倒序。
#   2. 接口有国密签名网关：请求体 sm4-cbc 加密成 {"en":hex} + 签名头四件套，
#      签名由 umi 拦截器在请求发出前注入。纯 HTTP 复刻签名全链路 401
#      （探测/probe_signed_api.py，12-24 两轮实测，复刻路线封死）；
#      「普通 Chrome + CDP」页内裸 fetch 也 401——绕过 umi 的 fetch
#      不带签名头。两条直调路线都不可行。
#      唯一通路：UI 翻页让页面自己发请求，CDP Network 域三段式截响应体——
#      requestWillBeSent 按 URL 记 requestId → loadingFinished 标记下载完成 →
#      Network.getResponseBody（base64 解码）拿明文 JSON（diag27 实证）。
#   3. 列表行不可点、无详情路由（diag14-26 实证：无 modal、无新 tab、
#      无 onClick 链、无 React fiber），正文全靠 OSS 附件：contentUrl 拼
#      https://www.boc-samsunglife.cn 前缀即匿名直链（12-24 curl 实测
#      200 OK application/pdf）。
#   4. 首屏并发多栏目请求（columnId=230 隐私声明、228 普法合规宣传等），
#      GW640 混在其中；按行内 columnId==640 过滤，噪声栏目旧日期会被
#      日期窗口自然丢弃（双保险）。
#   5. enrich 白名单通道 oss_doc：detail_url 即附件直链，docx/pdf 匿名
#      下载本地解析，零浏览器零成本（common/enrich_cull_details.py）。
#   6. 15 词命中与规则初审由链路第二道门负责，本适配器按日期窗口抓列表
#      （列表接口是栏目分页，无关键词参数，日期过滤在本地做）。
import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.date_utils import parse_date  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中银三星人寿官网"   # 与 enrich 详情补全白名单 key 一致
SITE_URL = "https://www.boc-samsunglife.cn/about?code=GW640"
SITE_HOST = "https://www.boc-samsunglife.cn"
LIST_API_KEYWORD = "contentPageByColumnCode"   # 列表接口 URL 识别串
GW_MIN_TOTAL = 100              # GW640 采购公告全栏约 1370 条（137 页×10），噪声栏目
                                # total=1/2（diag27 实测），total≥100 唯一识别 GW640 包
DOC_TYPE = "采购公告"           # GW640 专栏名，子表分流依据
CANDIDATE_PORTS = [9273, 9303, 9332]   # 自拉自用；避开联通 9263/9293/9322 与本机常驻口
PROFILE_DIR = "/tmp/samsunglife_chrome_profile"
MAX_PAGES = 15                  # 单班次翻页上限（倒序早停，日常 1 页收工）
PAGE_SLEEP = 1.5                # 页间间隔秒
WAIT_READY = 120                # 首屏 GW640 响应等待秒数
PAGE_WAIT = 25                  # 翻页后新响应等待秒数
NEXT_SEL = "li.ant-pagination-next"    # ant-design 翻页下一页按钮
MAC_CFT = ("/Users/jinyinhua/Library/Caches/ms-playwright/chromium-1234/"
           "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/"
           "Google Chrome for Testing")

for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"


def find_chrome():
    # 找一个真实的 Chrome 可执行文件：环境变量 → google-chrome → mac Chrome for Testing
    for cand in (os.environ.get("CHROME_PATH"), shutil.which("google-chrome"),
                 shutil.which("google-chrome-stable"),
                 MAC_CFT if os.path.exists(MAC_CFT) else None):
        if cand and os.path.exists(cand):
            return cand
    raise RuntimeError("找不到 Chrome 可执行文件（CHROME_PATH / google-chrome / Chrome for Testing）")


def cdp_alive(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("Browser"))
    except Exception:
        return False


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(s, "set_proxy"):
            s.set_proxy(None)
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) != 0


def launch_chrome():
    # 普通方式拉起 Chrome（subprocess 直启、零自动化注入，china_unicom 同构）
    chrome = find_chrome()
    for port in CANDIDATE_PORTS:
        if not port_free(port):
            continue
        args = [chrome, f"--remote-debugging-port={port}",
                f"--user-data-dir={PROFILE_DIR}",
                "--no-first-run", "--no-default-browser-check",
                "--window-size=1440,900"]
        if sys.platform == "darwin":
            args += ["--no-sandbox", "--disable-gpu",
                     "--window-position=-32000,-32000"]
        if sys.platform == "linux":
            args += ["--no-sandbox", "--disable-gpu"]
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            if cdp_alive(port):
                print(f"  三星人寿 普通 Chrome 已启动 :{port}（pid {proc.pid}）", flush=True)
                return proc, f"http://127.0.0.1:{port}"
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()
    raise RuntimeError("Chrome 启动失败：三个候选端口都无法拉起调试实例")


def parse_json(body):
    # 响应体 → data dict；空体/非 JSON/缺 data 一律返回 None（噪声包自然跳过）
    if not body:
        return None
    try:
        j = json.loads(body)
    except Exception:
        return None
    if not isinstance(j, dict):
        return None
    data = j.get("data")
    return data if isinstance(data, dict) else None


def body_has_gw(body):
    # 这包响应是不是 GW640 专栏数据（total≥100 唯一识别，噪声栏目 total=1/2）
    data = parse_json(body)
    if not data:
        return False
    total = data.get("total") or 0
    try:
        total = int(total)
    except Exception:
        return False
    return total >= GW_MIN_TOTAL and bool(data.get("list"))


def row_detail_url(t):
    # 列表行 → 附件直链：url 为完整 http 链接时直用；contentUrl 为 OSS 相对路径拼域名；
    # 都没有就留空（enrich 按 no_url 跳过详情），禁编造详情页地址
    url_field = t.get("url")
    if isinstance(url_field, str) and url_field.startswith("http"):
        return url_field
    content_url = t.get("contentUrl") or ""
    if isinstance(content_url, str) and content_url.strip():
        return SITE_HOST + (content_url if content_url.startswith("/") else "/" + content_url)
    return ""


def fetch(date_from: str, date_to: str) -> list:
    """抓取 GW640 专栏 [date_from, date_to] 窗口内的公告列表，返回 records 数组。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records, seen = [], set()
    stats = {"pages": [], "gw_responses": 0, "noise_responses": 0, "body_fail": 0}

    proc, cdp_url = launch_chrome()
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                cdp = ctx.new_cdp_session(page)
                cdp.send("Network.enable")
                inflight = {}      # requestId -> url（已发出、未取回）
                finished = set()   # 下载完成、待取响应体
                bodies = []        # 取回的响应体原文（含噪声栏目包）

                def on_request(e):
                    # 回调里只记账，不发 CDP 命令（sync API 回调内调用会死锁）
                    url = (e.get("request") or {}).get("url") or ""
                    if LIST_API_KEYWORD in url:
                        inflight[e["requestId"]] = url

                def on_finished(e):
                    rid = e.get("requestId")
                    if rid in inflight:
                        finished.add(rid)

                cdp.on("Network.requestWillBeSent", on_request)
                cdp.on("Network.loadingFinished", on_finished)

                def drain_bodies():
                    # 把下载完成的响应体取回来；base64 编码则解码；失败按空体占位计数
                    for rid in sorted(finished):
                        finished.discard(rid)
                        inflight.pop(rid, None)
                        try:
                            res = cdp.send("Network.getResponseBody", {"requestId": rid})
                            text = res.get("body") or ""
                            if res.get("base64Encoded"):
                                text = base64.b64decode(text).decode("utf-8", "replace")
                            bodies.append(text)
                        except Exception:
                            bodies.append("")
                            stats["body_fail"] += 1

                def wait_new_gw_body(base_len, timeout_seconds):
                    # 轮询等待出现新的含 GW640 行的响应包（从 base_len 之后算新包）。
                    # 必须用 page.wait_for_timeout 而非 time.sleep：同步 API 的 CDP
                    # 事件回调只在调用 Playwright API（greenlet 切换）时分发，
                    # 裸 time.sleep 会把事件永久压在队列里（12-24 dry-run 实证）。
                    deadline = time.time() + timeout_seconds
                    while time.time() < deadline:
                        drain_bodies()
                        if any(body_has_gw(b) for b in bodies[base_len:]):
                            return True
                        page.wait_for_timeout(500)
                    drain_bodies()
                    return any(body_has_gw(b) for b in bodies[base_len:])

                page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                if not wait_new_gw_body(0, WAIT_READY):
                    diag = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "samsunglife_diag.png")
                    page.screenshot(path=diag)
                    raise RuntimeError(f"首屏 {WAIT_READY} 秒未截到 GW640 列表响应，诊断截图 {diag}")
                print("  三星人寿 页面就绪，首屏列表响应已截获", flush=True)

                consumed = 0            # bodies 里已解析到第几个
                seen_page_nums = set()  # 已见过的响应 pageNum（翻页推进校验）
                page_no = 0
                stop = False
                while page_no < MAX_PAGES and not stop:
                    page_no += 1
                    batch = bodies[consumed:]
                    consumed = len(bodies)
                    rows_seen, in_window, oldest = 0, 0, None
                    for body in batch:
                        data = parse_json(body)
                        if not data:
                            continue
                        if not body_has_gw(body):
                            stats["noise_responses"] += 1
                            continue
                        stats["gw_responses"] += 1
                        # GW640 包内 list 全是该专栏的行，无需再按栏目过滤
                        gw_rows = [r for r in (data.get("list") or [])
                                   if isinstance(r, dict)]
                        pn = data.get("pageNum")
                        if page_no > 1 and pn in seen_page_nums:
                            raise RuntimeError(
                                f"翻页拿到重复 pageNum={pn}：前端疑似本地分页，"
                                f"截包路线推进不了数据页，需换策略")
                        seen_page_nums.add(pn)
                        for t in gw_rows:
                            rows_seen += 1
                            pub = parse_date(str(t.get("showDate")
                                                 or t.get("gmtCreated") or ""))
                            if pub and (oldest is None or pub < oldest):
                                oldest = pub
                            if pub is None or not (df <= pub <= dt):
                                continue
                            rid = str(t.get("id") or "")
                            if not rid:
                                continue
                            key = rid
                            if key in seen:
                                continue
                            seen.add(key)
                            records.append({
                                "title": str(t.get("title") or "").strip(),
                                "publish_date": pub.isoformat() if pub else "",
                                "detail_url": row_detail_url(t),
                                "record_key": key,
                                "doc_type": DOC_TYPE,
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                            in_window += 1
                    stats["pages"].append({"page": page_no, "gw_rows": rows_seen,
                                           "in_window_cum": in_window,
                                           "oldest": oldest.isoformat() if oldest else None,
                                           "page_num": sorted(seen_page_nums)[-1]
                                           if seen_page_nums else None})
                    print(f"  三星人寿 第{page_no}批 GW640 行 {rows_seen} 条 "
                          f"入窗累计{in_window} "
                          f"本批最早{oldest.isoformat() if oldest else '-'}", flush=True)
                    if oldest and oldest < df:
                        stop = True   # showDate 倒序，整页最早出窗即停
                        break
                    if page_no >= MAX_PAGES:
                        print(f"  三星人寿 达到翻页上限 {MAX_PAGES}，收工", flush=True)
                        break
                    # 翻页：下一页按钮存在且未置灰才点
                    btn = page.locator(NEXT_SEL).first
                    try:
                        btn.wait_for(state="attached", timeout=10000)
                    except Exception:
                        print("  三星人寿 未找到翻页按钮，按已抓数据收工", flush=True)
                        break
                    cls = btn.get_attribute("class") or ""
                    if "ant-pagination-disabled" in cls:
                        print("  三星人寿 已到尾页（下一页按钮置灰），收工", flush=True)
                        break
                    base_len = len(bodies)
                    btn.click()
                    if not wait_new_gw_body(base_len, PAGE_WAIT):
                        raise RuntimeError(
                            f"第{page_no}页翻页后 {PAGE_WAIT} 秒未见新列表响应")
                    time.sleep(PAGE_SLEEP)
            finally:
                try:
                    cdp.detach()
                except Exception:
                    pass
                browser.close()   # 只断开 CDP 连接，不关 Chrome 进程
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch_stats.json"),
              "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=1)
    print(f"  三星人寿 stats：窗口内 {len(records)} 条 / GW640 响应包 {stats['gw_responses']} "
          f"/ 噪声包 {stats['noise_responses']} / 取体失败 {stats['body_fail']}", flush=True)
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    args = parser.parse_args()
    records = fetch(args.date_from, args.date_to)
    with open(args.out, "w", encoding="utf-8", ) as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：抓到 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
