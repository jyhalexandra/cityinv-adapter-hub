# -*- coding: utf-8 -*-
# 四川国际招标有限责任公司标书领取系统（sale.scbid.net）适配器 —— 列表抓取型（A型，接口直调，零浏览器依赖）
# 站点侦察结论（2026-12-18 探针实测）：
#   1. 前端是 Vue SPA（element-ui），公告数据全走公开 JSON 接口：
#      列表  GET http://sale.scbid.net/admin/webApi/saleProject/getSaleList （可选参数 code/projectName）
#      字典  GET http://sale.scbid.net/admin/webApi/getSelect?dictValue=PROJECT_NATURE
#      无需登录、无 WAF、无 Cookie 校验，curl 直连 200。
#   2. 【A型实锤】一次请求返回全部在挂项目（2026-12-18 实测 82 条），每条自带
#      createTime（登记时间，YYYY-MM-DD HH:MM:SS）、bidBookStartTime/bidBookEndTime
#      （标书领取起止）、openBidTime（开标时间）。日期窗口由本地闭区间过滤完成。
#   3. 四个栏目 = projectNature 分组（字典 PROJECT_NATURE）：1=国际招标 2=政府采购
#      3=工程招标 4=自主采购；另有个「15=咨询业务与其他」但前端首页 tab 只取 1-4
#      （filteredProjectNature 过滤 [1,2,3,4]），15 组本站无数据（实测 total=0）。
#   4. 【陷阱】getSalePage 分页接口的 current/size 参数被服务端固定忽略
#      （传 1/2/3 均返回第 1 页 8 条，响应里 size 恒为 8），不能用作翻页。
#      页面前端实际也全部走 getSaleList 一次全量，getSalePage 不可用即弃用。
#   5. 【本站特性】这是「标书领取系统」：项目进入标书领取窗口才挂出来，领取期结束
#      或已开标就从列表消失——列表即「当前可领标书的全部项目」，翻页/历史通道
#      不存在也不需要。已消失的历史项目无法回抓（如实局限，无解）。
#   6. 【只看标题】用户拍板：本站详情页需登录后付费才能看，列表只给标题。
#      适配器不做词匹配、不进详情，15 词命中交给链路第二道门
#      （match_keywords 只搜 title + list_excerpt，本站 list_excerpt 置空）。
#   7. 写表字段从列表行直接取：projectName→title、code→项目编号、purchaseWayStr→
#      采购方式、bidBookEndTime→领取截止、openBidTime→开标时间。预算/详情正文
#      等字段本站列表不提供，置「未公布」。
#   8. record_key = listId（uuid，列表行唯一标识）；detail_url 用首页列表锚点
#      （详情需登录，无公开详情页可跳）。
import argparse
import json
import os
import sys
import urllib.request
from datetime import date, datetime

# 仓库内结构：adapters/scbidnet/ → 仓库根两层 dirname，common/ 在根下
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)

from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "四川国际招标有限责任公司"
API_LIST = "http://sale.scbid.net/admin/webApi/saleProject/getSaleList"
API_DICT = "http://sale.scbid.net/admin/webApi/getSelect?dictValue=PROJECT_NATURE"
HOME_URL = "http://sale.scbid.net/home"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
REQ_TIMEOUT = 40       # 单请求超时秒
REQ_SLEEP = 1.2        # 请求间隔秒（无频控实测，仅礼貌低频）

HEADERS = {
    "User-Agent": UA,
    "Referer": HOME_URL,
}

# 前端只展示这四个 tab（filteredProjectNature 过滤 [1,2,3,4]），15=咨询业务与其他 不在首页
TAB_NATURES = [1, 2, 3, 4]
NATURE_NAMES = {1: "国际招标", 2: "政府采购", 3: "工程招标", 4: "自主采购"}


def api_get_json(url: str) -> dict:
    # GET JSON。非 200 / code!=0 / JSON 解析失败就地崩溃（fast-fail，不带兜底）。
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
        payload = json.loads(r.read().decode("utf-8"))
    if payload.get("code") != 0:
        raise RuntimeError(f"四川国际招标接口返回失败：code={payload.get('code')} msg={payload.get('msg')} url={url}")
    return payload.get("data") or {}


def fetch(date_from: str, date_to: str) -> list:
    # 抓取 [date_from, date_to] 窗口内（按 createTime 判定）的全部在挂项目列表。
    # A 型列表抓取：不做词匹配，15 词命中交给链路第二道门。
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    data = api_get_json(API_LIST)
    # data 按 projectNature 分组：{"2":[...], "3":[...], "4":[...]}；分组键可能有
    # 「15=咨询业务与其他」但不在首页四个 tab 内，只收 1-4。
    records = []
    seen = set()
    stat_by_nature = {}
    for key, rows in data.items():
        try:
            nature = int(key)
        except (TypeError, ValueError):
            raise RuntimeError(f"四川国际招标：未知分组键 {key!r}（预期 1-4）")
        if nature not in TAB_NATURES:
            continue
        stat_by_nature[nature] = {"total": len(rows), "in_window": 0}
        for t in rows:
            rid = str(t.get("listId") or "").strip()
            if not rid:
                raise RuntimeError("四川国际招标：列表行缺 listId，无法去重")
            if rid in seen:
                continue
            seen.add(rid)
            # createTime = 项目登记时间（本站列表唯一可用日期），YYYY-MM-DD HH:MM:SS
            pub = parse_date(t.get("createTime"))
            if pub is None:
                raise RuntimeError(f"四川国际招标：列表行 createTime 解析失败 {t.get('createTime')!r}")
            if not (df <= pub <= dt):
                continue  # 窗口外如实丢弃（本接口无服务端日期参数，全靠本地过滤）
            nature_name = NATURE_NAMES.get(nature, str(t.get("projectNatureStr") or "").strip())
            bid_start = str(t.get("bidBookStartTime") or "").strip()
            bid_end = str(t.get("bidBookEndTime") or "").strip()
            open_bid = str(t.get("openBidTime") or "").strip()
            code = str(t.get("code") or "").strip()
            purchase_way = str(t.get("purchaseWayStr") or "").strip()
            project_name = str(t.get("projectName") or "").strip()
            title = project_name or code
            if not title:
                raise RuntimeError("四川国际招标：列表行 projectName 与 code 双空，无法成题")
            # 摘要只拼列表可见信息（领取窗口/采购方式），供写表与人工核验；不含详情正文
            excerpt_parts = []
            if bid_start and bid_end:
                excerpt_parts.append(f"标书领取：{bid_start}~{bid_end}")
            if purchase_way:
                excerpt_parts.append(f"采购方式：{purchase_way}")
            if open_bid:
                excerpt_parts.append(f"开标时间：{open_bid}")
            records.append({
                "title": title,
                "publish_date": pub.isoformat(),
                # 详情需登录后领取标书才可见，公开侧只有列表；链接给首页列表页
                "detail_url": HOME_URL,
                "record_key": rid,
                "list_excerpt": "；".join(excerpt_parts),
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
                # ── 扩展字段：列表行直接可得，供写表与评分参考 ──
                "doc_type": f"{nature_name}（标书领取公告）",
                "project_code": code,
                "project_nature": nature_name,
                "purchase_mode": purchase_way or "未公布",
                "bid_book_start": bid_start,
                "bid_book_end": bid_end,
                "open_bid_time": open_bid,
                "buyer": "未公布",       # 列表不提供采购人字段
                "budget": "未公布",       # 列表不提供预算字段（标书价格 bidBookPrice 是购标费用，非预算）
                "region": "四川（采购人全国分布）",
            })
            stat_by_nature[nature]["in_window"] += 1
        if rows:
            pass
    for nature in TAB_NATURES:
        st = stat_by_nature.get(nature)
        if st:
            print(f"  四川国际招标 {NATURE_NAMES[nature]}：在挂 {st['total']} 条，窗口内 {st['in_window']} 条", flush=True)
    print(f"  四川国际招标 stats：窗口内去重 {len(records)} 条", flush=True)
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
