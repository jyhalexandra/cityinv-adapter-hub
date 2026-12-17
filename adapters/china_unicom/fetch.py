# -*- coding: utf-8 -*-
# 中国联通采购与招标网（chinaunicombidding.cn）适配器 —— 逐词搜索型
# 该站有瑞数防护：能识别 Playwright 启动的浏览器（无头/有头移屏 12-13 实测都过不去），
# 对「普通方式启动的 Chrome + CDP 挂载」无感（12-13 借日常 Chrome 实测通过）。
# 因此本适配器不用 common/browser_env：自己用 subprocess 直接拉起一个普通 Chrome
# （零自动化注入，启动参数保持干净），再 connect_over_cdp 挂上去操作。
# 云机器没有屏幕：workflow 用 xvfb-run 提供虚拟显示器，Chrome 照常有头运行。
#
# 站点侦察结论（2026-12-17 十四轮探针实测）：
#   1. /bidInformation 页有搜索框（placeholder=请输入公告关键词），站方搜索接口为
#      POST /api/v1/bizAnno/getAnnoList，请求体 {"pageNo":n,"pageSize":10,
#      "modeNo":"BizAnnoVoMtable","annoName":"<词>"}，按公告标题搜索、覆盖全历史
#      （搜「短信」返回 18 条，含 2023 年公告；搜「验证码」0 条）。
#   2. 搜索结果按发布时间倒序、每页 10 条；响应 records 含 createDate/annoType/
#      provinceName/bidCompany/projectNo/bidNo/tenderEndDate 等全字段。
#   3. 被动监听该接口响应不可靠（六轮探针大量 0 捕获），本适配器改用页内
#      evaluate 直接调接口：fetch 跑在页面 JS 环境里自动带 Cookie 与瑞数动态
#      参数，无需监听、无需处理加密头（与邮政 lucene 通路同构，云端已验证的模式）。
#   4. 【逐词搜索型特例】与 ccgp/邮政/人寿同构：站点列表页只有「近三天」筛选、
#      无按日期列出全量的开放通路，旧列表抓取法在云端只能拿到第 1 页 10 条，
#      大量命中公告从未进过窗口；改为 15 词逐词搜索后，窗口覆盖由
#      createDate 本地过滤 + 倒序早停保证。fetch 返回仅列表层词命中记录、
#      matched_keywords 内嵌；match_keywords 第二道门仍全量跑。
#   5. 详情 URL 规则：https://www.chinaunicombidding.cn/#/noticeDetail?id=<id>。
#      卡片 DOM 无发布日期、标题无 href（round14 实证），全字段只能取自接口响应。
import argparse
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
from common.match_keywords import KEYWORDS  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国联通采购与招标网"
SITE_URL = "https://www.chinaunicombidding.cn/bidInformation"
API_URL = "https://www.chinaunicombidding.cn/api/v1/bizAnno/getAnnoList"
CANDIDATE_PORTS = [9263, 9293, 9322]   # 从头到尾只用自己拉起的实例，不挂别人的；
                                       # 刻意避开 9363/9393/9222（本机其他任务的常驻端口）
PROFILE_DIR = "/tmp/unicom_chrome_profile"
MAX_PAGES = 10                         # 单关键词翻页上限（每页 10 条；倒序早停日常 1-2 页收工）
PAGE_SLEEP = 1.5                       # 页间间隔秒
KEYWORD_SLEEP = 2                      # 词间间隔秒（瑞数站保持低频）
MAC_CFT = ("/Users/jinyinhua/Library/Caches/ms-playwright/chromium-1234/"
           "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/"
           "Google Chrome for Testing")

for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"


def find_chrome():
    """找一个真实的 Chrome 可执行文件：环境变量 → google-chrome → mac Chrome for Testing。"""
    for cand in (os.environ.get("CHROME_PATH"), shutil.which("google-chrome"),
                 shutil.which("google-chrome-stable"),
                 MAC_CFT if os.path.exists(MAC_CFT) else None):
        if cand and os.path.exists(cand):
            return cand
    raise RuntimeError("找不到 Chrome 可执行文件（CHROME_PATH / google-chrome / Chrome for Testing）")


def cdp_alive(port):
    """探测 127.0.0.1:port 是否已有 Chrome 调试端口在听。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("Browser"))
    except Exception:
        return False


def port_free(port):
    """裸 socket 探测端口占用；显式绕过代理环境变量（代理会把 127.0.0.1
    的 connect_ex 变成「连代理成功」，误判所有端口被占）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(s, "set_proxy"):
            s.set_proxy(None)   # Windows 语义；mac/linux 无代理时是空操作
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) != 0


def launch_chrome():
    """普通方式拉起 Chrome：subprocess 直接启动，无任何自动化框架参与。
    启动参数保持与日常 Chrome 一致的干净程度（不注入、不改 UA、不加自动化 flag）。
    不挂已有实例：别的调试端口 Chrome 状态不可控（页面停留位置、瑞数挑战状态都未知），
    12-14 真跑实测挂残留实例会撞白屏挑战页。"""
    chrome = find_chrome()
    for port in CANDIDATE_PORTS:
        if not port_free(port):
            continue
        args = [chrome, f"--remote-debugging-port={port}",
                f"--user-data-dir={PROFILE_DIR}",
                "--no-first-run", "--no-default-browser-check",
                "--window-size=1440,900"]
        if sys.platform == "darwin":
            # 本机沙箱环境里 Chrome 的沙箱与 GPU 子进程起不来会导致整机退出
            # （stderr 实证：sandbox initialization failed → GPU process isn't usable. Goodbye）
            args += ["--no-sandbox", "--disable-gpu",
                     "--window-position=-32000,-32000"]   # mac 试跑不弹窗挡视线
        if sys.platform == "linux":
            args += ["--no-sandbox", "--disable-gpu"]      # CI 无特权沙箱需要
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            if cdp_alive(port):
                print(f"  联通 普通 Chrome 已启动 :{port}（pid {proc.pid}）", flush=True)
                return proc, f"http://127.0.0.1:{port}"
            if proc.poll() is not None:
                break   # 进程自己退了，换下一个端口
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()
    raise RuntimeError("Chrome 启动失败：三个候选端口都无法拉起调试实例")


# 页内 fetch 调站方搜索接口（与页面 JS 同款通路，自动带 Cookie 与瑞数动态参数）
SEARCH_JS = """async (b) => {
    const r = await fetch('https://www.chinaunicombidding.cn/api/v1/bizAnno/getAnnoList', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        const d = (j && j.data) || {};
        return {total: (d.total === undefined ? null : d.total),
                pages: (d.pages === undefined ? null : d.pages),
                current: (d.current === undefined ? null : d.current),
                list: d.records || [], raw: null};
    } catch(e) { return {total: null, pages: null, current: null, list: [], raw: String(t).slice(0, 200)}; }
}"""


def matched_in(title):
    """标题里的 15 词命中（与 common/match_keywords.py 同口径：casefold）。
    联通站方搜索按公告标题匹配，返回记录标题必含至少一个搜索词；
    本函数是第二道核对，口径一致不会误杀。"""
    text = (title or "").casefold()
    return [k for k in KEYWORDS if k.casefold() in text]


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告（15 词逐词搜），
    返回已去重且列表层 15 词命中的 records 数组（逐词搜索型特例，同 ccgp/邮政）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_records = []
    stats = {"keywords": [], "api_raw_fail": 0}

    proc, cdp_url = launch_chrome()
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                # 瑞数挑战页先落白屏，几秒到几十秒后自动跳转真实首页；
                # 轮询等搜索框出现（最长 120 秒），出现即认为挑战已过
                box = page.locator("input[placeholder='请输入公告关键词']")
                waited = 0
                while box.count() == 0 and waited < 120:
                    time.sleep(5)
                    waited += 5
                if box.count() == 0:
                    diag = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "unicom_diag.png")
                    page.screenshot(path=diag)
                    raise RuntimeError(f"瑞数拦截或页面改版：搜索框 120 秒未出现，诊断截图 {diag}")
                time.sleep(3)   # 首屏渲染收尾
                print(f"  联通 页面就绪，15 词逐词搜索开始", flush=True)

                for kw in KEYWORDS:
                    kw_in_window = 0
                    pages_stat = []
                    for page_index in range(1, MAX_PAGES + 1):
                        body = json.dumps({"pageNo": page_index, "pageSize": 10,
                                           "modeNo": "BizAnnoVoMtable", "annoName": kw},
                                          ensure_ascii=False)
                        res = None
                        for attempt in range(2):   # 偶发抖动重试一次，仍失败就地崩溃
                            res = page.evaluate(SEARCH_JS, body)
                            if res.get("total") is not None:
                                break
                            time.sleep(3)
                        if res.get("total") is None:
                            stats["api_raw_fail"] += 1
                            raise RuntimeError(
                                f"联通搜索接口异常（词「{kw}」第{page_index}页）："
                                f"响应非预期结构 raw={(res.get('raw') or '')[:150]}")
                        rows = res.get("list") or []
                        if not rows:
                            pages_stat.append({"page": page_index, "rows": 0,
                                               "total": res.get("total")})
                            break
                        oldest = None
                        for t in rows:
                            pub = parse_date(t.get("createDate"))
                            if pub and (oldest is None or pub < oldest):
                                oldest = pub
                            if pub is None or not (df <= pub <= dt):
                                continue   # 搜索覆盖全历史，窗口外如实丢弃
                            rid = str(t.get("id") or "")
                            if not rid:
                                continue
                            raw_records.append({
                                "title": (t.get("annoName") or "").strip(),
                                "publish_date": pub.isoformat(),
                                "detail_url": f"https://www.chinaunicombidding.cn/#/noticeDetail?id={rid}",
                                "record_key": rid,
                                "doc_type": (t.get("annoType") or "").strip(),
                                "region": (t.get("provinceName") or "").strip(),
                                "company": (t.get("bidCompany") or "").strip(),
                                "project_no": (t.get("projectNo") or "").strip() if t.get("projectNo") else "",
                                "bid_no": (t.get("bidNo") or "").strip() if t.get("bidNo") else "",
                                "deadline": (t.get("tenderEndDate") or "").strip() if t.get("tenderEndDate") else "",
                                "source_site": SITE_NAME,
                                "search_keyword": kw,
                                "fetch_time": fetch_time,
                            })
                            kw_in_window += 1
                        pages_stat.append({"page": page_index, "rows": len(rows),
                                           "total": res.get("total"),
                                           "oldest": oldest.isoformat() if oldest else None,
                                           "in_window_cum": kw_in_window})
                        print(f"  联通 「{kw}」第{page_index}页 {len(rows)} 条 "
                              f"总数{res.get('total')} 入窗累计{kw_in_window}", flush=True)
                        # 排序实证并非严格按 createDate 分段（「短信」第1页混有 2023
                        # 与 2026 记录），不能用「本页最早早于窗口」早停；
                        # 改用「本页零入窗才停」，多翻一页换不漏抓
                        if kw_in_window == 0:
                            print(f"  联通 「{kw}」第{page_index}页 0 条入窗，停止翻页"
                                  f"（本页最早 {oldest}）", flush=True)
                            break
                        time.sleep(PAGE_SLEEP)
                    stats["keywords"].append({"kw": kw, "pages": pages_stat,
                                              "in_window": kw_in_window})
                    time.sleep(KEYWORD_SLEEP)
            finally:
                try:
                    page.close()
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

    # 按 record_key（公告 id）去重：同一公告会被多个关键词搜出，
    # 命中词按记录回填（标题层匹配，与 match_keywords 同口径）
    merged = {}
    for r in raw_records:
        if r["record_key"] not in merged:
            merged[r["record_key"]] = r
    records = []
    for r in merged.values():
        hits = matched_in(r["title"])
        if not hits:
            continue   # 站方接口理论上按标题搜；此分支若出现说明搜索行为改变，如实丢弃
        r["matched_keywords"] = hits
        records.append(r)

    kw_fail = [s["kw"] for s in stats["keywords"] if s["in_window"] == 0]
    print(f"  联通 stats：词命中去重 {len(records)} 条 / 0命中词 {len(kw_fail)} 个 "
          f"{kw_fail} / 接口异常 {stats['api_raw_fail']} 次", flush=True)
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
