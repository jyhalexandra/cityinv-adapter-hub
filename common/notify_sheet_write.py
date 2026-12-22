# -*- coding: utf-8 -*-
# 通知表写表入口：把「已过两道门（15词命中+规则初审准入）且标题状态为
# 变更/澄清、终止、流标」的标讯写入「变更｜终止公告」通知子表。
# 用途：2026-12-18 用户拍板——这类公告标讯状态有更新，写进通知表提醒人工跟进
# （消息确认情况=待确认 → 人工看消息后改「已确认」）。
# 与主表 smart_sheet_write.py / 剔除表 cull_sheet_write.py 并列，
# 构成「命中 → 初审 → 分流写表」链路的第三条出口。
#
# 口径（用户拍板）：
#   收录范围 = 规则初审 PASS 的记录中，标题命中状态词：
#     变更/澄清 ← 标题含 变更/澄清/更正/延期/补遗/补充
#     终止     ← 标题含 终止/取消/暂停
#     流标     ← 标题含 流标/废标/失败
#   R1 业务优先改判的记录（如终止公告+物联网卡）rule_tag=R1 且 PASS，
#   同样按标题状态词归入本表——主表照常写，通知表是「多写一份提醒」，不是分流替代。
#
# 通知表 16 列全部由本脚本填写，禁留空列：
#   真实值优先（同主表口径）：线索类型、采购人招标人、代理机构、预算金额万元、地区、
#              发布时间、内容摘要（主表摘要同款事实段）+ 状态说明；
#   消息确认情况 = 固定「待确认」（选项 id oeJxoO）；
#   原文链接：url 列必须带 link（text-only 会被服务端静默丢弃）；
#   线索抓取时间/最后更新时间 = date_time 裸串；
#   去重ID = 标题标准化||采购人标准化（与主表/剔除表口径一致，跨班次查重用）。
# 跨班次查重：写表前拉取本表现有「去重ID」集合，撞车跳过；拉表失败 fast-fail 中止。
import argparse
import json
import os
import re
import subprocess
import sys
import time

# docid 一律从环境变量读取，禁止写进代码（本仓库是公开仓库）
DOCID_DEFAULT = os.environ.get("WECOM_NOTIFY_DOCID", "")
SHEET_DEFAULT = "变更｜终止公告"

# 通知表单选选项（服务端 id，来自 2026-12-18 fields list 实拉）
NOTICE_TYPE_OPTIONS = {
    "变更/澄清": {"id": "oJFafD", "text": "变更/澄清"},
    "终止": {"id": "o46DVm", "text": "终止"},
    "流标": {"id": "oJWDEp", "text": "流标"},
}
CONFIRM_PENDING = [{"id": "oeJxoO", "text": "待确认"}]
IMPORT_AI = [{"id": "o2WFPM", "text": "AI来源搜索"}]

# 状态词 → 通知类型（按标题判定；顺序即优先级，一条标题只归一类）
STATUS_GROUPS = [
    ("变更/澄清", ["变更", "澄清", "更正", "延期", "补遗", "补充"]),
    ("终止", ["终止", "取消", "暂停"]),
    ("流标", ["流标", "废标", "失败"]),
]

# 区域性来源站点 → 站点属地（与 cull_sheet_write.py 同款，列表层无 region 时补全）
SOURCE_REGION = {
    "深圳阳光采购平台": "广东深圳",
    "华润守正招标采购平台": "广东深圳",
    "金采网": "全国（中央企业采购）",
    "中国通用招标网": "全国",
    "农银e采": "全国（农业银行系统）",
    "中国联通采购": "全国",
    "中国移动采购": "全国",
    "中国电信采购": "全国",
    "诚E招": "全国（央企采购）",
    "浙江政府采购网": "浙江",
    "浙江企业采购": "浙江",
    "cebid": "全国",
    "ctbpsp": "全国（中国招标投标公共服务平台）",
}


def normalize(text):
    """标题/采购人标准化：去空白，用于去重ID（与主表/剔除表同款）。"""
    return "".join(str(text or "").split())


def notice_status(title):
    """标题状态词 → (通知类型, 命中词)；未命中返回 (None, None)。"""
    for ntype, words in STATUS_GROUPS:
        for w in words:
            if w in title:
                return ntype, w
    return None, None


def fetch_existing_dedup_ids(docid, sheet_title):
    """拉取通知表现有记录的「去重ID」全量集合（与 cull_sheet_write.py 同款）。
    CLI 返回结构：顶层 {records:[...], next:<下页起始偏移>, total:N}。
    任何失败就地抛错——查重拿不到现状时宁可不写（fast-fail）。"""
    existing = set()
    start = 0
    while True:
        resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                                 f"notify_dedup_{os.urandom(8).hex()}.json")
        cmd = ["wecom-cli", "smartsheet", "records", "list",
               "--docid", docid, "--sheet-title", sheet_title,
               "--start", str(start), "-o", resp_path]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"查重拉表失败 stderr={proc.stderr[:300]} stdout={proc.stdout[:300]}")
        with open(resp_path, encoding="utf-8") as f:
            resp = json.load(f)
        os.remove(resp_path)
        if resp.get("errcode") != 0:
            raise RuntimeError(f"查重拉表接口报错：{resp.get('errmsg')}")
        for rec in resp.get("records") or []:
            dv = (rec.get("values") or {}).get("去重ID")
            if isinstance(dv, list):
                dv = dv[0].get("text", "") if dv else ""
            if dv:
                existing.add(str(dv))
        nxt = resp.get("next")
        batch = len(resp.get("records") or [])
        if not batch or nxt is None or nxt <= start:
            return existing
        start = nxt


def infer_notice_type(record, title):
    """线索类型文本：公告类型字段优先，标题推断兜底（与剔除表口径一致）。"""
    doc_type = str(record.get("doc_type") or record.get("notice_type")
                   or record.get("project_type") or record.get("purchase_method") or "")
    if doc_type:
        return doc_type
    if "变更" in title:
        return "变更公告"
    if "澄清" in title:
        return "澄清公告"
    if "更正" in title:
        return "更正公告"
    if "终止" in title:
        return "终止公告"
    if "流标" in title:
        return "流标公告"
    if "废标" in title:
        return "废标公告"
    if "延期" in title:
        return "延期公告"
    return "采购公告"


def parse_budget(record):
    """预算金额：budget/budget_price/budget_amount 字段解析为万元数值文本。
    纯数字按口径解释（<1000 视为万元、≥1000 视为元）；带「万」按万元取数。
    无字段或不合规 → 「未公布」。"""
    raw = str(record.get("budget") or record.get("budget_price")
              or record.get("budget_amount") or "").strip()
    if not raw:
        return "未公布"
    is_wan = "万" in raw
    m = re.search(r"[\d,]+(?:\.\d+)?", raw.replace(",", ""))
    if not m:
        return "未公布"
    try:
        num = float(m.group(0))
    except ValueError:
        return "未公布"
    if not is_wan and num >= 1000:
        num = num / 10000.0
    num = round(num, 2)
    return str(int(num)) if num == int(num) else str(num)


def build_notify_row(record, source_name, fetch_time, now, docid=""):
    """单条 PASS 记录 → 通知表 16 列 values（列名与 2026-12-18 实拉字段清单一致）。
    直达模式（--direct）：记录带 _notify_type/_notify_word（栏目即状态分类），
    走栏目口径；普通模式按标题状态词判定。"""
    title = str(record.get("title", "") or "")
    url = str(record.get("detail_url", "") or "")
    publish_date = str(record.get("publish_date", "") or record.get("createDate", "") or "")[:10] or "未公布"
    buyer = str(record.get("buyer") or record.get("purchase_com") or record.get("purchase_name")
                or record.get("company") or record.get("purchaseCom") or "") or "未公布"
    agent = str(record.get("agent") or "") or "未公布"
    region = str(record.get("region") or "") or SOURCE_REGION.get(source_name, "未公布")
    budget_val = parse_budget(record)
    doc_type = str(record.get("doc_type") or "")
    if record.get("_notify_type"):
        ntype = record["_notify_type"]
        hit_word = record.get("_notify_word") or doc_type
    else:
        ntype, hit_word = notice_status(title)
    notice_type = infer_notice_type(record, title)

    if url.startswith("http"):
        link_value = [{"text": "公告原文", "link": url, "type": "url"}]
    elif docid.startswith("s3_"):
        link_value = [{"text": "无独立原文链接（列表层记录，说明见内容摘要）",
                       "link": f"https://doc.weixin.qq.com/smartsheet/{docid}", "type": "url"}]
    else:
        link_value = [{"text": "未公布", "type": "url"}]

    # 内容摘要 = 事实段（主表口径）+ 状态说明，自成一体可读
    facts = [f"公告类型：{notice_type}"]
    if record.get("record_key"):
        facts.append(f"公告编号：{record['record_key']}")
    if budget_val != "未公布":
        facts.append(f"预算：{budget_val} 万元")
    if buyer != "未公布":
        facts.append(f"采购人：{buyer}")
    if publish_date != "未公布":
        facts.append(f"发布时间：{publish_date}")
    if region != "未公布":
        facts.append(f"地区：{region}")
    keywords = record.get("matched_keywords") or []
    if keywords:
        facts.append(f"命中关键词：{'、'.join(keywords)}")
    extra = str(record.get("_notify_extra") or "")
    summary = ("；".join(facts)
               + (f"；{extra}" if extra else "")
               + (f"。本公告为状态更新类（来源：{hit_word}），已同步写主表评分，"
                  "请跟进核实标讯最新状态与可行动性。"
                  if not record.get("_notify_type")
                  else "。本公告为状态更新类（栏目直达），请跟进核实标讯最新状态与可行动性。"))

    return {
        "线索标题": title,
        "线索类型": NOTICE_TYPE_OPTIONS[ntype],
        "采购人招标人": buyer,
        "代理机构": agent,
        "预算金额万元": budget_val,
        "地区": region,
        "线索抓取时间": fetch_time,
        "最后更新时间": now,
        "发布时间": publish_date,
        "消息确认情况": CONFIRM_PENDING,
        "原文链接": link_value,
        "来源网站": source_name,
        "内容摘要": summary[:400],
        "标题标准化": normalize(title),
        "去重ID": f"{normalize(title)}||{normalize(buyer)}",
        "线索导入方式": IMPORT_AI,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screened", required=True,
                        help="screen_rule_engine.py 输出的 JSON 路径（取 pass 数组）")
    parser.add_argument("--docid", default=DOCID_DEFAULT,
                        help="企微智能表格 docid；不传则读环境变量 WECOM_NOTIFY_DOCID")
    parser.add_argument("--sheet-title", default=SHEET_DEFAULT)
    parser.add_argument("--source-name", default="未标注")
    parser.add_argument("--fetch-time", default=time.strftime("%Y-%m-%d %H:%M:%S"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--direct", action="store_true",
                        help="直达模式：pass 数组全部收录（栏目即状态分类，不按标题状态词过滤）")
    args = parser.parse_args()
    if not args.docid:
        print("缺少 docid：请传 --docid 或设置环境变量 WECOM_NOTIFY_DOCID", file=sys.stderr)
        sys.exit(1)

    with open(args.screened, encoding="utf-8") as f:
        screened = json.load(f)
    passed = screened.get("pass", [])

    # 收录口径：普通模式 = PASS 记录中标题命中状态词的子集（R1 业务优先改判的记录天然在内）；
    # 直达模式（--direct）= pass 数组全部收录（栏目本身即状态分类，如国家管网 13/14 栏目）。
    matched = []
    for r in passed:
        title = str(r.get("title", "") or "")
        if args.direct:
            ntype = (r.get("_notify_type")
                     or ("变更/澄清" if "变更" in title else
                         ("终止" if any(w in title for w in ("终止", "取消", "暂停", "异常", "失败", "流标", "废标")) else "变更/澄清")))
            r = dict(r)
            r["_notify_type"] = ntype
            r.setdefault("_notify_word", str(r.get("doc_type") or ""))
            matched.append(r)
            continue
        ntype, hit_word = notice_status(title)
        if ntype:
            r = dict(r)
            r["_notify_type"] = ntype
            r["_notify_word"] = hit_word
            matched.append(r)
    if not matched:
        print(f"通知口径：准入 {len(passed)} 条中标题含变更/澄清/终止/流标状态词 0 条，无需写通知表")
        return

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    records = [{"values": build_notify_row(r, args.source_name, args.fetch_time, now, args.docid)}
               for r in matched]

    if not args.dry_run:
        # ── 跨班次查重：与现有去重ID撞车的行跳过；批内 seen 收敛（同剔除表口径） ──
        existing_ids = fetch_existing_dedup_ids(args.docid, args.sheet_title)
        kept, skipped = [], []
        seen = set()
        for item in records:
            did = str(item["values"].get("去重ID") or "")
            if did and (did in existing_ids or did in seen):
                skipped.append(did)
                continue
            seen.add(did)
            kept.append(item)
        if skipped:
            print(f"查重跳过 {len(skipped)} 条（去重ID已在通知表中）：")
            for did in skipped:
                print(f"  - {did[:70]}")
        records = kept
    if not records:
        print("查重后待写 0 条，无需写通知表")
        return

    if args.dry_run:
        print(f"dry-run：将写 {len(records)} 条到「{args.sheet_title}」")
        print(json.dumps(records, ensure_ascii=False, indent=1)[:3000])
        return

    payload = json.dumps({"docid": args.docid, "sheet_title": args.sheet_title,
                          "records": records}, ensure_ascii=False)
    resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                             f"notify_resp_{os.urandom(8).hex()}.json")
    proc = subprocess.run(
        ["wecom-cli", "smartsheet", "records", "add",
         "--json", payload, "-o", resp_path],
        capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        print(f"写表失败 stderr: {proc.stderr[:500]}", file=sys.stderr)
        print(f"写表失败 stdout: {proc.stdout[:1500]}", file=sys.stderr)
        sys.exit(1)
    with open(resp_path, encoding="utf-8") as f:
        resp = json.load(f)
    os.remove(resp_path)
    if resp.get("errcode") != 0:
        print(f"写表接口报错：{resp.get('errmsg') or resp.get('error', {}).get('message', '未知')}",
              file=sys.stderr)
        sys.exit(1)
    helper = resp.get("helper_msg") or ""
    print(f"写表成功：{len(records)} 条 →「{args.sheet_title}」（消息确认情况=待确认）")
    if helper:
        print(f"helper_msg: {helper[:200]}")


if __name__ == "__main__":
    main()
