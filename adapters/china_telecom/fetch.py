# -*- coding: utf-8 -*-
# 中国电信阳光采招网（caigou.chinatelecom.com.cn）适配器 —— 逐词搜索型
#
# 改型依据（2026-12-21 探针实锤）：
#   1. 列表抓取型旧版按三栏目（e2no 招标 / xi9s 询比 / e3erht 谈判）翻页，接口
#      queryListNew 排序非严格按 createDate 分段，询比栏第 1 页混大量老条目，
#      「本页最早<窗口下沿」早停截断导致 12-18 广西三网短信公告漏抓。
#   2. 同一接口支持 title 参数真过滤：{"pageNum":1,"pageSize":50,"title":"短信"}
#      返回 total=96，全量核验 0 条不含词；docTitle/keyword/searchKey/keyWord 均
#      被静默无视（回全量 11189），参数名必须是 title（与华能 search 同构判例）。
#   3. 全站搜（不带 type）覆盖面大于三栏目之和（96 > 5+0+14），单接口循环即可。
#   4. title 搜索按 createDate 严格倒序（96 条零违例、跨页 0 重复），早停口径
#      仍用「本页零入窗」防站方排序变化（华能判例口径）。
#   5. 接口无 Cookie/动态签名校验：纯 urllib POST 直调 20+ 次全通（与 csg 同构），
#      撤浏览器依赖。
#
# 与华能/联通/邮政/ccgp 同构的逐词搜索型口径：
#   15 词逐词搜索 → createDate 本地窗口过滤 → matched_keywords 第二道核对回填；
#   fetch 返回仅列表层词命中记录；第二道门（match_keywords 全量跑）仍不变。
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime

# 允许从仓库根的 common/ 导入公用模块（三层 dirname，与 picc/jingneng 同法）
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402
from common.match_keywords import KEYWORDS  # noqa: E402

SITE_NAME = "中国电信阳光采招网"
SITE_URL = "https://caigou.chinatelecom.com.cn/ctscPortal"
API_URL = "https://caigou.chinatelecom.com.cn/portal/base/announcementJoin/queryListNew"
PAGE_SIZE = 50
MAX_PAGES = 8        # 单关键词翻页上限：短信词全历史 96 条两页收完，8 页留足余量
PAGE_SLEEP = 2       # 页间间隔秒
KEYWORD_SLEEP = 2    # 词间间隔秒
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)


def api_query(keyword: str, page_num: int) -> dict:
    """POST queryListNew（title=keyword），返回 {"code","total","list"}；异常就地抛出。"""
    body = json.dumps({"pageNum": page_num, "pageSize": PAGE_SIZE, "title": keyword},
                      ensure_ascii=False)
    req = urllib.request.Request(
        API_URL, data=body.encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json;charset=UTF-8",
                 "User-Agent": UA,
                 "Origin": "https://caigou.chinatelecom.com.cn",
                 "Referer": SITE_URL})
    with urllib.request.urlopen(req, timeout=30) as resp:
        j = json.loads(resp.read().decode("utf-8"))
    if j.get("code") != 200:
        raise RuntimeError(f"queryListNew 返回 code={j.get('code')} msg={j.get('msg')}")
    pi = (j.get("data") or {}).get("pageInfo") or {}
    return {"code": j["code"], "total": pi.get("total"), "list": pi.get("list") or []}


def matched_in(title):
    """标题里的 15 词命中（casefold 口径与 common/match_keywords.py 一致）。
    站方接口按 title 搜索时返回记录标题必含搜索词；本函数是第二道核对，
    防止接口对参数静默降级成「返回全量」时混入无关记录。"""
    text = (title or "").casefold()
    return [k for k in KEYWORDS if k.casefold() in text]


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内的公告（15 词逐词搜），
    返回已去重且列表层 15 词命中的 records 数组（同华能/联通/邮政口径）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_records = []
    stats = {"keywords": [], "api_fail": 0}

    for kw in KEYWORDS:
        kw_in_window = 0
        pages_stat = []
        for page_num in range(1, MAX_PAGES + 1):
            res = api_query(kw, page_num)
            rows = res["list"]
            if not rows:
                pages_stat.append({"page": page_num, "rows": 0, "total": res["total"]})
                print(f"  电信 「{kw}」第{page_num}页 空，停止翻页（total={res['total']}）",
                      flush=True)
                break
            oldest = None
            page_in_window = 0   # 本页新增入窗条数（区别于词累计）
            for r in rows:
                d = parse_date(r.get("createDate") or r.get("pStartDate"))
                if d and (oldest is None or d < oldest):
                    oldest = d
                if d is None or not (df <= d <= dt):
                    continue   # 搜索覆盖全历史，窗口外如实丢弃
                record_key = r.get("idDocCode") or r.get("id") or ""
                if not record_key:
                    continue
                raw_records.append({
                    "title": (r.get("docTitle") or "").strip(),
                    "publish_date": d.isoformat(),
                    "detail_url": SITE_URL,
                    "record_key": record_key,
                    "doc_type": (r.get("docType") or "").strip(),
                    "region": (r.get("provinceName") or "").strip(),
                    "doc_code": (r.get("docCode") or "").strip(),
                    "source_site": SITE_NAME,
                    "search_keyword": kw,
                    "fetch_time": fetch_time,
                })
                kw_in_window += 1
                page_in_window += 1
            pages_stat.append({"page": page_num, "rows": len(rows),
                               "total": res["total"],
                               "oldest": oldest.isoformat() if oldest else None,
                               "in_window_cum": kw_in_window})
            print(f"  电信 「{kw}」第{page_num}页 {len(rows)} 条 总数{res['total']} "
                  f"本页入窗{page_in_window} 累计{kw_in_window}", flush=True)
            # 站方排序实测严格倒序，仍按华能判例口径「本页零入窗」早停：
            # 多翻一页换不漏抓，防站方未来混排排序回归
            if page_in_window == 0:
                print(f"  电信 「{kw}」第{page_num}页 0 条入窗，停止翻页"
                      f"（本页最早 {oldest}）", flush=True)
                break
            time.sleep(PAGE_SLEEP)
        stats["keywords"].append({"kw": kw, "pages": pages_stat,
                                  "in_window": kw_in_window})
        time.sleep(KEYWORD_SLEEP)

    # 按 record_key（idDocCode）去重：同一公告会被多个关键词搜出，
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
    print(f"  电信 stats：词命中去重 {len(records)} 条 / 0命中词 {len(kw_fail)} 个 "
          f"{kw_fail} / 接口异常 {stats['api_fail']} 次", flush=True)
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
