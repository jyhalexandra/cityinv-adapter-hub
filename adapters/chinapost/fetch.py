# -*- coding: utf-8 -*-
# 中国邮政集团有限公司官网（www.chinapost.com.cn）适配器
#
# 站点侦察结论（2026-12-16 实测）：
#   1. 采购公告栏目 /cn/category/1813/137294-1.htm 为服务端渲染，无 WAF、无反爬拦截；
#     顶部搜索框表单 name=searchform1，提交跳 /cn/folder/1813/921135-1.htm#q=关键词。
#   2. 搜索结果页由页面 JS 调站方 lucene 接口加载：
#      POST https://guanli.chinapost.com.cn/api/a_lucene/search.do
#      参数 path=1813128171（layui.router 解析 script src # 后的第 2 段，全站搜索共用）、
#      q=关键词、page=页码；返回 {code, count, data:[{title,content,url,ctime}]}。
#      code=0 放行；title/content 带 <b> 高亮标签须清洗；url 为相对路径。
#   3. 结果按发布时间倒序、每页固定 20 条（count=总数，laypage limit=20 同口径）；
#      ctime 格式 'YYYY-MM-DD HH:MM'，common/date_utils.parse_date 可直接解析。
#   4. 详情页为静态 HTML（/cn/report/YYMM/{id}-1.htm），正文容器 div.new_text；
#      项目编号/预算/截止时间/开标时间等关键信息均在正文。
#      按项目惯例 fetch 只抓列表（带 fetch_time + list_excerpt），详情补全走
#      common/enrich_cull_details.py（本站已列入白名单 headless 通道）。
#   5. 15 词逐词搜索，词表 import common/match_keywords.py（单一出处）；
#      lucene 是全文检索（标题+正文都可能命中），content 即命中正文的摘要片段。
#      【保留口径 2026-12-18 用户拍板】列表标题命中搜索词才进第二道门；
#      仅正文（摘要）撞上通用词的公告（如信用查询操作说明里的「验证码」）
#      只在运行日志留痕、不进表，避免剔除表被通用词噪音刷屏。
#      【逐词搜索型特例】与 ccgp 同构：站点无「按日期列出全量」的开放通路，
#      只有搜索能翻全站（含邮储银行/中邮保险等子板块公告），因此 fetch 返回
#      仅标题词命中记录、matched_keywords 内嵌；采购相关性与剔除收敛
#      交 common/screen_rule_engine.py 规则初审。
#   6. 云端可达性（2026-12-16 上云前实测）：主站与搜索接口域名海外 DNS 均有记录
#      （CDN 多节点），本机 HTTPS 200 直过。
# 流程：无头优先，失败回退有头窗口移出屏幕（用户指定顺序）。
import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime
from urllib.parse import quote

# 允许从仓库根的 common/ 导入公用模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from common.browser_env import new_ctx, first_page  # noqa: E402
from common.date_utils import parse_date  # noqa: E402
from common.match_keywords import KEYWORDS  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SITE_NAME = "中国邮政集团官网"
SITE_URL = "https://www.chinapost.com.cn/cn/category/1813/137294-1.htm"
SEARCH_PAGE_URL = "https://www.chinapost.com.cn/cn/folder/1813/921135-1.htm"
SEARCH_PATH_ID = "1813128171"   # script.js# 后 layui.router 解析出的 path[1]，全站搜索共用
MAX_PAGES = 10        # 单关键词翻页上限（每页 20 条；日常一天窗口第 1 页即可收工）
PAGE_SLEEP = 1.5      # 页间间隔秒
KEYWORD_SLEEP = 2     # 词间间隔秒

# 页内 fetch 调站点自己的搜索接口（与页面 JS 同款通路，自动带 Cookie 与 Referer）
SEARCH_JS = """async (b) => {
    const r = await fetch('https://guanli.chinapost.com.cn/api/a_lucene/search.do', {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'},
        body: b, credentials: 'include'
    });
    const t = await r.text();
    try {
        const j = JSON.parse(t);
        return {code: j.code, count: j.count, list: j.data || [], msg: j.msg || null};
    } catch(e) { return {code: -1, count: null, list: [], raw: t.slice(0, 200)}; }
}"""


def clean_highlight(s):
    """清洗 lucene 高亮标签 <b></b> 与零宽字符，合并空白。"""
    s = re.sub(r"</?b>", "", s or "")
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def matched_in(title, excerpt):
    """15 词命中，标题与摘要分开判（2026-12-18 用户拍板口径）：
    标题命中才进第二道门；仅摘要（正文）撞词的公告留痕不入表。"""
    t = title.casefold()
    x = (t + " " + excerpt.casefold())
    title_hits = [k for k in KEYWORDS if k.casefold() in t]
    excerpt_hits = [k for k in KEYWORDS if k.casefold() in x]
    return title_hits, excerpt_hits


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告（15 词逐词搜），
    返回已去重且列表层 15 词命中的 records 数组（逐词搜索型特例，同 ccgp）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_records = []
    stats = {"mode": None, "keywords": []}

    with sync_playwright() as p:
        for headless, offscreen in [(True, False), (False, True)]:
            mode_name = "headless" if headless else "headed_offscreen"
            try:
                with new_ctx(p, "chinapost", headless=headless, offscreen=offscreen) as ctx:
                    page = first_page(ctx)
                    # 先开采购公告栏目（等同真实用户从栏目页走搜索入口）
                    page.goto(SITE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(3)
                    if 'name="searchform1"' not in page.content():
                        raise RuntimeError("采购公告栏目页未见搜索表单，页面加载异常")
                    # 再到搜索结果页（与搜索框提交后的落点一致），页内 JS 通路就绪
                    page.goto(SEARCH_PAGE_URL, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(2)
                    if 'fsearch' not in page.content():
                        raise RuntimeError("搜索结果页未见 fsearch 脚本，页面加载异常")
                    print(f"  {SITE_NAME}[{mode_name}] 页面就绪，15 词逐词搜索开始",
                          flush=True)

                    for kw in KEYWORDS:
                        kw_in_window = 0
                        pages_stat = []
                        for page_index in range(1, MAX_PAGES + 1):
                            body = f"path={SEARCH_PATH_ID}&q={quote(kw, safe='')}&page={page_index}"
                            res = page.evaluate(SEARCH_JS, body)
                            if res.get("code") != 0:
                                pages_stat.append({"page": page_index,
                                                   "error": res.get("code"),
                                                   "raw": (res.get("raw") or "")[:100]})
                                print(f"  [{mode_name}] 「{kw}」第{page_index}页 "
                                      f"接口异常 code={res.get('code')}", flush=True)
                                break
                            rows = res.get("list") or []
                            if not rows:
                                pages_stat.append({"page": page_index, "rows": 0})
                                break
                            oldest = None
                            for t in rows:
                                title = clean_highlight(t.get("title"))
                                excerpt = clean_highlight(t.get("content"))
                                pub = parse_date(t.get("ctime"))
                                if pub and (oldest is None or pub < oldest):
                                    oldest = pub
                                if pub is None or not (df <= pub <= dt):
                                    continue
                                durl = (t.get("url") or "").strip()
                                if durl.startswith("/"):
                                    durl = "https://www.chinapost.com.cn" + durl
                                raw_records.append({
                                    "title": title,
                                    "publish_date": pub.isoformat(),
                                    "detail_url": durl,
                                    "record_key": durl,
                                    "list_excerpt": excerpt[:500],
                                    "source_site": SITE_NAME,
                                    "search_keyword": kw,
                                    "fetch_time": fetch_time,
                                })
                                kw_in_window += 1
                            pages_stat.append({"page": page_index, "rows": len(rows),
                                               "count": res.get("count"),
                                               "oldest": oldest.isoformat() if oldest else None,
                                               "in_window_cum": kw_in_window})
                            print(f"  [{mode_name}] 「{kw}」第{page_index}页 {len(rows)} 条 "
                                  f"总数{res.get('count')} 入窗累计{kw_in_window}", flush=True)
                            # 倒序排列：本页最早日期已早于窗口起始，后续页更早，早停
                            if oldest is not None and oldest < df:
                                print(f"  [{mode_name}] 「{kw}」第{page_index}页最早 {oldest} "
                                      f"早于窗口起始 {df}，停止翻页", flush=True)
                                break
                            time.sleep(PAGE_SLEEP)
                        stats["keywords"].append({"kw": kw, "pages": pages_stat,
                                                  "in_window": kw_in_window})
                        time.sleep(KEYWORD_SLEEP)
                    stats["mode"] = mode_name
                    break  # 该模式整轮跑完即收工，不再换模式重跑
            except Exception as e:
                print(f"  {SITE_NAME}[{mode_name}] 异常，换模式再试: {str(e)[:160]}",
                      flush=True)
                continue
    if stats["mode"] is None:
        raise RuntimeError(f"{SITE_NAME}：无头与移屏有头两种模式均失败，抓取中止")

    # 按 record_key（详情 URL）去重：同一公告会被多个关键词搜出
    merged = {}
    for r in raw_records:
        key = r["record_key"]
        if key not in merged:
            merged[key] = r
    records = []
    excerpt_only = 0
    for r in merged.values():
        title_hits, excerpt_hits = matched_in(r["title"], r["list_excerpt"])
        if not title_hits:
            # 2026-12-18 用户拍板：仅正文（摘要）撞上通用词的公告只留痕不入表
            excerpt_only += 1
            print(f"  [留痕] 仅正文撞词 {excerpt_hits} 未入标题：{r['title'][:60]}",
                  flush=True)
            continue
        r["matched_keywords"] = title_hits
        records.append(r)
    print(f"  保留口径：标题命中入表 {len(records)} 条；仅正文撞词留痕 {excerpt_only} 条",
          flush=True)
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
