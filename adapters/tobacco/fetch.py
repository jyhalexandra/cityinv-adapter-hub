# -*- coding: utf-8 -*-
# 中烟电子采购平台（cgjy.tobacco.com.cn）适配器
# 范围：只抓「招标公告」栏目（公告类型=招标公告、招标类型=全部），
#   变更/中标/结果类公告在其他栏目，按口径不抓。
# 站点特征：服务端渲染纯静态 HTML（与诚E招/中国通用招标网同构），无 WAF、无验证码：
#   列表 /zbNotice/index.jhtml，翻页 /zbNotice/index_{N}.jhtml（N=2..约1570），每页 11 条；
#   招标类型筛选是普通 URL 参数 ?typeId=101工程 / 102货物 / 103服务，默认「全部」。
#   条目：href=/zcfwzb|zchwzb|zcgczb/.../{id}.jhtml + em 类型标签 + 「发布日期: YYYY-MM-DD」
#   （冒号后带 &nbsp; 须清洗）。详情页 /{栏目}/{id}.jhtml 静态直达 200。
#   站内搜索 /search.jspx?q= 结果混全部公告类型且日期口径不同，不作主通路。
# 流程：无头优先 → 失败回退「有头窗口移出屏幕」再试。
# 词过滤不在本文件做：fetch 契约返回全量窗口记录，15 词命中交 common/match_keywords.py。
import argparse
import html as html_lib
import json
import os
import re
import sys
import time
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中烟电子采购平台"
BASE = "https://cgjy.tobacco.com.cn"
LIST_PATH = "/zbNotice/index.jhtml"   # 招标公告栏目（公告类型=招标公告，招标类型=全部）
MAX_PAGES = 40        # 最多翻页数（每页 11 条、单日约 30-40 条，40 页可覆盖一周回填；
                      # 单日窗口会按「最早日期 < date_from」提前截断，不多翻页）
INTERVAL = 2          # 两次翻页间隔秒数（站点无频控，2 秒仅作礼貌间隔）
PAGE_TIMEOUT = 45000

# 条目块：<li> 内同时含详情链接（/{栏目段}/{id}.jhtml）与「发布日期」才认；
# 顶部「公告类型/招标类型」筛选 tab 的 li 无日期且链接非详情格式，自然被排除。
RE_BLOCK = re.compile(r"<li>(.*?)</li>", re.S)
RE_LINK = re.compile(r'<a href="(/[a-z]+/\d+\.jhtml)"')
RE_TITLE = re.compile(r'class="span_hover"[^>]*title="([^"]+)"')
RE_TITLE_FALLBACK = re.compile(r'class="span_hover"[^>]*>([^<]+)<')
RE_EM = re.compile(r"<em[^>]*>([^<]*)</em>")
RE_PUB = re.compile(r"发布日期[：:](?:\s|&nbsp;)*(\d{4}-\d{2}-\d{2})", re.S)


# 把一页列表 HTML 解析成条目列表；只认同时带详情链接与发布日期的 li 块
def parse_list_html(html_text):
    rows = []
    for block in RE_BLOCK.findall(html_text):
        m = RE_LINK.search(block)
        d = RE_PUB.search(block)
        if not (m and d):
            continue
        mt = RE_TITLE.search(block) or RE_TITLE_FALLBACK.search(block)
        me = RE_EM.search(block)
        rows.append({
            "href": m.group(1),
            "title": html_lib.unescape(mt.group(1)).strip() if mt else "",
            "tender_type": html_lib.unescape(me.group(1)).strip() if me else "",
            "publish_date": parse_date(d.group(1)),
        })
    return rows


def list_url(num):
    return BASE + LIST_PATH if num == 1 else BASE + f"/zbNotice/index_{num}.jhtml"


# 抓取 [date_from, date_to] 窗口内「招标公告」全量记录，返回 records 数组
def fetch(date_from: str, date_to: str) -> list:
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    records = []
    seen = set()
    stats = {"mode": None, "pages": [], "probe": None}
    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "tobacco", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    # 探测：招标公告第 1 页
                    page.goto(list_url(1), wait_until="domcontentloaded", timeout=PAGE_TIMEOUT)
                    time.sleep(2)
                    rows = parse_list_html(page.content())
                    stats["probe"] = {"mode": mode_name, "rows": len(rows)}
                    if not rows:
                        print(f"  {SITE_NAME}[{mode_name}] 探测失败 rows=0", flush=True)
                        continue
                    print(f"  {SITE_NAME}[{mode_name}] 探测通过 {len(rows)} 条", flush=True)
                    for num in range(1, MAX_PAGES + 1):
                        if num > 1:
                            page.goto(list_url(num), wait_until="domcontentloaded",
                                      timeout=PAGE_TIMEOUT)
                            time.sleep(INTERVAL)
                        rows = parse_list_html(page.content())
                        if not rows:
                            stats["pages"].append({"page": num, "rows": 0})
                            break
                        oldest = None
                        for r in rows:
                            d = r["publish_date"]
                            if d is None:
                                continue
                            if oldest is None or d < oldest:
                                oldest = d
                            if not (df <= d <= dt):
                                continue
                            key = r["href"].rsplit("/", 1)[-1].split(".")[0]
                            if key in seen:
                                continue
                            seen.add(key)
                            records.append({
                                "title": r["title"],
                                "publish_date": d.isoformat(),
                                "detail_url": BASE + r["href"],
                                "record_key": key,
                                "doc_type": "招标公告",
                                "tender_type": r["tender_type"],   # 工程/货物/服务
                                "category": r["href"].strip("/").rsplit("/", 1)[0],
                                "source_site": SITE_NAME,
                                "fetch_time": fetch_time,
                            })
                        stats["pages"].append({"page": num, "rows": len(rows),
                                               "oldest": oldest.isoformat() if oldest else None})
                        print(f"  {SITE_NAME}[{mode_name}] 第{num}页 {len(rows)} 条 "
                              f"最早{oldest} 窗口累计{len(records)}", flush=True)
                        if oldest and oldest < df:
                            break
                    stats["mode"] = mode_name
                    break
            except Exception as e:
                stats["pages"].append({"mode": mode_name, "exception": str(e)[:200]})
                print(f"  {SITE_NAME}[{mode_name}] 异常回退: {str(e)[:120]}", flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError(f"{SITE_NAME}：无头与移屏有头两种模式均探测失败，抓取中止")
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
    print(f"{SITE_NAME}：窗口内公告 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
