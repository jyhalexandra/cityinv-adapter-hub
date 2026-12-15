# -*- coding: utf-8 -*-
# 华润守正 EdgeOne 挑战一次性人工通过脚本：弹可见窗口，等真人勾选「确认您是真人」，
# 通过后 Cookie 落 hub 档案 profiles/szecp，后续自动化访问直接放行。
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

URL = "https://www.szecp.com.cn/"


def main():
    with sync_playwright() as p:
        ctx = new_ctx(p, "szecp", headless=False, offscreen=False)
        page = first_page(ctx)
        page.goto(URL, wait_until="domcontentloaded", timeout=45000)
        try:
            page.bring_to_front()
        except Exception:
            pass
        print("已打开华润守正首页，请在弹出的浏览器窗口里勾选「确认您是真人」...", flush=True)
        deadline = time.time() + 600
        passed = False
        while time.time() < deadline:
            try:
                t = page.title()
            except Exception:
                time.sleep(2)
                continue
            if "Security" not in t and "验证" not in t:
                passed = True
                break
            time.sleep(3)
        print("挑战通过" if passed else "5 分钟内未通过，退出", flush=True)
        if passed:
            time.sleep(5)
            ctx.close()
            print("Cookie 已写入档案 profiles/szecp，后续自动化可直接放行。", flush=True)


if __name__ == "__main__":
    main()
