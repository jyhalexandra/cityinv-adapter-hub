# -*- coding: utf-8 -*-
# 适配器标准入口模板：每个网站适配器照这个结构写 fetch(date_from, date_to)。
# 适配器只做三件事：
#   1. 进站：browser_env.open_with_fallback 打开目标网站
#   2. 翻页拿列表：把列表页公告抓成 records（字段见 RECORD_EXAMPLE）
#   3. 返回 records —— 之后的 15 词命中、规则初审、写表闸门全由公用代码接手
#
# 本地试跑：
#   python3 fetch.py --date-from 2026-12-13 --date-to 2026-12-13
import argparse
import json
import os
import sys

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import open_with_fallback  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "示例网站"
SITE_URL = "https://example.com/bulletin/list"

# 每条记录至少含 title + publish_date + detail_url，其余可选
RECORD_EXAMPLE = {
    "title": "XX集团短信平台采购公告",
    "publish_date": "2026-12-13",
    "detail_url": "https://example.com/bulletin/12345",
    "list_excerpt": "",       # 列表页摘要（如有）
    "source_site": SITE_NAME,
}


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告列表，返回 records 数组。
    具体网站的翻页与字段提取逻辑写在这里；各网站不同，逐站实现。"""
    records = []
    with sync_playwright() as p:
        ctx, page, mode = open_with_fallback(p, SITE_NAME)
        try:
            page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            # ↓↓↓ 以下为占位：换成目标网站真实的翻页与提取代码 ↓↓↓
            # rows = page.query_selector_all(".bulletin-item")
            # for row in rows:
            #     records.append({
            #         "title": row.query_selector(".title").inner_text().strip(),
            #         "publish_date": row.query_selector(".date").inner_text().strip()[:10],
            #         "detail_url": page.url,
            #         "source_site": SITE_NAME,
            #     })
        finally:
            ctx.close()
    # 窗口过滤：只留发布日期在窗口内的记录
    kept = [r for r in records if date_from <= str(r.get("publish_date", ""))[:10] <= date_to]
    return kept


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
