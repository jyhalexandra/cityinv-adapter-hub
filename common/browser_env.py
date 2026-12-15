# -*- coding: utf-8 -*-
# 公用浏览器环境：所有适配器的无头浏览器统一从这里启动。
# 提炼自 fetch_carriers_v2.py 实测通过的启动方式（防检测四要素）：
#   1. 实体 Chrome 路径（云机器用 GitHub 预装 Chrome；本机用环境变量 CHROME_PATH 指定）
#   2. --disable-blink-features=AutomationControlled 启动参数
#   3. add_init_script 隐藏 navigator.webdriver
#   4. 不覆盖 User-Agent（覆盖反而暴露）
# 无头优先，失败自动回退「有头窗口移出屏幕」，两种模式都试完才报错。
import os
import shutil
import time

# 清掉代理变量，避免本机代理干扰云机器；本地回环不走代理
for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

# 本机：环境变量 CHROME_PATH 指向 Chrome for Testing 实体路径；
# 未设时兜底找本机 Playwright 缓存里的 Chrome for Testing（macOS 布局），
# 再兜底云机器（GitHub ubuntu-latest）预装的 google-chrome。
_CFT_LOCAL = os.path.expanduser(
    "~/Library/Caches/ms-playwright/chromium-1234/chrome-mac-arm64/"
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing")
CHROME = (os.environ.get("CHROME_PATH") or shutil.which("google-chrome")
          or shutil.which("chromium")
          or (_CFT_LOCAL if os.path.isfile(_CFT_LOCAL) else ""))

INIT_HIDE_WEBDRIVER = "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"


def new_ctx(p, site, headless, offscreen=False, profile_base=None):
    """按站点开持久档案。p = playwright 实例，site = 站点名（用作档案目录名）。"""
    base = profile_base or os.environ.get("PROFILE_BASE", os.path.join(os.getcwd(), "profiles"))
    profile = os.path.join(base, site)
    opts = dict(
        headless=headless,
        executable_path=CHROME,
        args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    if offscreen:
        opts["args"] = opts["args"] + ["--window-position=-32000,-32000"]
    ctx = p.chromium.launch_persistent_context(profile, **opts)
    ctx.add_init_script(INIT_HIDE_WEBDRIVER)
    return ctx


def first_page(ctx):
    return ctx.pages[0] if ctx.pages else ctx.new_page()


def open_with_fallback(p, site, profile_base=None):
    """无头优先开站；失败回退有头窗口移出屏幕。
    返回 (persistent_context, page, 模式名)，调用方用完须 close ctx。"""
    for headless, offscreen in [(True, False), (False, True)]:
        mode = "headless" if headless else "headed_offscreen"
        try:
            ctx = new_ctx(p, site, headless=headless, offscreen=offscreen,
                          profile_base=profile_base)
            page = first_page(ctx)
            return ctx, page, mode
        except Exception:
            time.sleep(1)
    raise RuntimeError(f"{site}：无头与移屏有头两种模式均启动失败，检查 Chrome 路径 CHROME_PATH={CHROME}")
