# -*- coding: utf-8 -*-
# 中国联通采购与招标网（chinaunicombidding.cn）适配器
# 该站有瑞数防护：能识别 Playwright 启动的浏览器（无头/有头移屏 12-13 实测都过不去），
# 对「普通方式启动的 Chrome + CDP 挂载」无感（12-13 借日常 Chrome 实测通过）。
# 因此本适配器不用 common/browser_env：自己用 subprocess 直接拉起一个普通 Chrome
# （零自动化注入，启动参数保持干净），再 connect_over_cdp 挂上去，网络层被动监听拿数据。
# 云机器没有屏幕：workflow 用 xvfb-run 提供虚拟显示器，Chrome 照常有头运行。
# 已知边界（如实）：
#   1. 站点自带「近三天」筛选，窗口早于 3 天前的公告站点侧不返回，本适配器只做日窗；
#   2. 第 2 页起翻页若遇验证码拦截，不绕过，如实停在已取得的页数并记入 stats。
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

from common.date_utils import parse_date, in_window  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国联通采购与招标网"
SITE_URL = "https://www.chinaunicombidding.cn/bidInformation"
CANDIDATE_PORTS = [9263, 9293, 9322]   # 从头到尾只用自己拉起的实例，不挂别人的；
                                       # 刻意避开 9363/9393/9222（本机其他任务的常驻端口）
PROFILE_DIR = "/tmp/unicom_chrome_profile"
MAX_PAGES = 8                          # 「近三天」最多尝试翻到第 8 页
PAGE_WAIT = 12                         # 单次翻页等 getAnnoList 响应的秒数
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


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表（站点侧固定返回近三天，窗口再本地过滤）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    all_rows = {}
    pages_seen = {}
    stats = {"pages_fetched": 0, "captcha_seen": False}

    def harvest(resp):
        """网络层被动监听：只收 getAnnoList 的响应，不注入任何脚本。"""
        if "getAnnoList" not in resp.url:
            return
        try:
            body = resp.json()
        except Exception:
            return
        if not (isinstance(body, dict) and isinstance(body.get("data"), dict)):
            return
        d = body["data"]
        pages_seen[d.get("current")] = pages_seen.get(d.get("current"), 0) + 1
        for r in d.get("records", []):
            rid = r.get("id")
            if rid and rid not in all_rows:
                all_rows[rid] = r

    proc, cdp_url = launch_chrome()
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.on("response", harvest)
            try:
                page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                # 瑞数挑战页先落白屏，几秒到几十秒后自动跳转真实首页；
                # 轮询等「近三天」按钮出现（最长 90 秒），出现即认为挑战已过
                near = page.locator("text=近三天")
                waited = 0
                while near.count() == 0 and waited < 90:
                    time.sleep(5)
                    waited += 5
                if near.count() == 0:
                    diag = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "unicom_diag.png")
                    page.screenshot(path=diag)
                    raise RuntimeError(f"瑞数拦截或页面改版：「近三天」按钮 90 秒未出现，诊断截图 {diag}")
                time.sleep(3)   # 首屏渲染收尾
                near.first.click()
                time.sleep(8)
                stats["pages_fetched"] = 1
                print(f"  联通 近三天第1页 累计 {len(all_rows)} 条", flush=True)

                # 第 2 页起翻页：滚动分页器入视口再点；连续 2 页无响应就如实停止（不绕验证码）
                fail_streak = 0
                for pg in range(2, MAX_PAGES + 1):
                    if "vaptcha" in page.content().lower():
                        stats["captcha_seen"] = True
                        print("  联通 检测到验证码拦截，停止翻页（不绕过，已取得数据照常走链路）", flush=True)
                        break
                    before = len(all_rows)
                    ok = False
                    for attempt in range(2):
                        try:
                            with page.expect_response(
                                    lambda r: "getAnnoList" in r.url, timeout=PAGE_WAIT * 1000):
                                page.locator(".ant-pagination").first.scroll_into_view_if_needed()
                                item = page.locator(f".ant-pagination-item[title='{pg}']")
                                target = item if item.count() else page.locator(".ant-pagination-next")
                                target.first.click()
                            time.sleep(1)
                            if len(all_rows) > before:
                                ok = True
                                break
                        except Exception:
                            time.sleep(2)
                    if ok:
                        fail_streak = 0
                        stats["pages_fetched"] = pg
                        print(f"  联通 近三天第{pg}页 累计 {len(all_rows)} 条", flush=True)
                    else:
                        fail_streak += 1
                        print(f"  联通 第{pg}页 无响应（连续失败 {fail_streak} 次）", flush=True)
                        if fail_streak >= 2:
                            print("  联通 连续两页无响应，停止翻页，如实按已取得页数继续", flush=True)
                            break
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

    if not all_rows:
        raise RuntimeError("联通进站失败：一条公告都没拿到（瑞数拦截？），按铁律中止链路")

    records = []
    for r in all_rows.values():
        d = parse_date(r.get("createDate"))
        if not in_window(d, df, dt):
            continue
        rid = str(r.get("id") or "")
        records.append({
            "title": (r.get("annoName") or "").strip(),
            "publish_date": d.isoformat(),
            "detail_url": f"https://www.chinaunicombidding.cn/#/noticeDetail?id={rid}",
            "record_key": rid,
            "doc_type": (r.get("annoType") or "").strip(),
            "region": (r.get("provinceName") or "").strip(),
            "company": (r.get("bidCompany") or "").strip(),
            "project_no": (r.get("projectNo") or "").strip(),
            "bid_no": (r.get("bidNo") or "").strip(),
            "deadline": (r.get("tenderEndDate") or "").strip(),
            "source_site": SITE_NAME,
            "fetch_time": fetch_time,
        })
    print(f"  联通 stats：去重 {len(all_rows)} 条 / 窗口 {len(records)} 条 / "
          f"页数 {stats['pages_fetched']} / 验证码拦截 {stats['captcha_seen']} / "
          f"pages_seen {pages_seen}", flush=True)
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
