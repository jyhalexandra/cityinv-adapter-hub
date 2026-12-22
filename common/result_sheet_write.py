# -*- coding: utf-8 -*-
# 结果公告表写表入口：把「中标候选人公示 / 中标结果公告」类记录写入
# 「结果公告」子表（与「变更｜终止公告」通知表同文档，2026-12-22 用户拍板纳入链路）。
# 与 notify_sheet_write.py 同构：列表层字段 + 接口结构化字段（不跑两道门，
# 该栏目本身即结果分类，绕过 15 词命中与规则初审直达本表）。
#
# 口径（2026-12-22 用户拍板）：
#   收录范围 = route=result 记录（cat=2 中标候选人公示 / cat=3 中标结果公告），
#   不做 15 词命中、不做规则初审；详情结构化接口可匿名直调，直接提字段填列。
#
# 结果公告表 17 列全部由本脚本填写，禁留空列：
#   真实值优先（同主表口径）：线索类型（候选人公示/中标结果）、采购人招标人、代理机构、
#     预算金额万元、中标价格（中标人报价，候选人公示填第一候选人报价）、地区、
#     发布时间、内容摘要（事实段自成一体）+ 状态说明；
#   消息确认情况 = 固定「待确认」；
#   原文链接 = 详情接口 iframe src（真实详情页 URL，带 link）；
#   线索抓取时间/最后更新时间 = date_time 裸串；
#   去重ID = 标题标准化||采购人标准化（与主表/剔除表/通知表口径一致，跨班次查重用）。
# 跨班次查重：写表前拉取本表现有「去重ID」全量集合，撞车跳过；拉表失败 fast-fail 中止。
import argparse
import json
import os
import subprocess
import sys
import time

# docid 一律从环境变量读取，禁止写进代码（本仓库是公开仓库）
DOCID_DEFAULT = os.environ.get("WECOM_RESULT_DOCID",
                               os.environ.get("WECOM_NOTIFY_DOCID", ""))
SHEET_DEFAULT = "结果公告"

# 结果公告表单选选项（服务端 id，来自 2026-12-22 fields list 实拉）
NOTICE_TYPE_OPTIONS = {
    "候选人公示": {"id": "oJFafD", "text": "候选人公示"},
    "中标结果": {"id": "o46DVm", "text": "中标结果"},
}
CONFIRM_PENDING = [{"id": "oeJxoO", "text": "待确认"}]
IMPORT_AI = [{"id": "o2WFPM", "text": "AI来源搜索"}]

SOURCE_REGION = {
    "国家管网集团数字供应链平台": "全国",
}


def normalize(text):
    """标题/采购人标准化：去空白，用于去重ID（与主表/剔除表/通知表同款）。"""
    return "".join(str(text or "").split())


def fetch_existing_dedup_ids(docid, sheet_title):
    """拉取结果公告表现有「去重ID」全量集合（与 notify_sheet_write.py 同款）。
    任何失败就地抛错——查重拿不到现状时宁可不写（fast-fail）。"""
    existing = set()
    start = 0
    while True:
        resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                                 f"result_dedup_{os.urandom(8).hex()}.json")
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


def build_result_row(record, fields, source_name, fetch_time, now):
    """route=result 记录 + detail_fields → 结果公告表 17 列 values。"""
    title = str(record.get("title", "") or "")
    url = str(record.get("detail_url", "") or "")
    publish_date = str(record.get("publish_date", "") or "")[:10] or "未公布"
    buyer = str(fields.get("buyer") or "") or "未公布"
    agent = str(fields.get("agent") or "") or "未公布"
    region = (str(fields.get("region") or "")
              or SOURCE_REGION.get(source_name, "未公布"))
    win_price = str(fields.get("win_price_wan") or "") or "未公布"
    doc_type = str(record.get("doc_type") or "")
    ntype = "候选人公示" if "候选人" in doc_type else "中标结果"

    link_value = ([{"text": "公告原文", "link": url, "type": "url"}]
                  if url.startswith("http")
                  else [{"text": "未公布", "type": "url"}])

    facts = [f"公告类型：{doc_type or ntype}"]
    if record.get("record_key"):
        facts.append(f"公告编号：{record['record_key']}")
    if win_price != "未公布":
        facts.append(f"中标价格：{win_price} 万元")
    if buyer != "未公布":
        facts.append(f"采购人：{buyer}")
    if agent != "未公布":
        facts.append(f"代理机构：{agent}")
    if publish_date != "未公布":
        facts.append(f"发布时间：{publish_date}")
    keywords = record.get("matched_keywords") or []
    if keywords:
        facts.append(f"命中关键词：{'、'.join(keywords)}")
    extra = str(fields.get("extra") or "")
    summary = ("；".join(facts)
               + (f"；{extra}" if extra else "")
               + "。本公告为中标结果类，已录入结果公告表供成交价格与竞争对手动态分析。")

    return {
        "线索标题": title,
        "线索类型": NOTICE_TYPE_OPTIONS[ntype],
        "采购人招标人": buyer,
        "代理机构": agent,
        "预算金额万元": "未公布",
        "中标价格": (f"{win_price}" if win_price != "未公布" else "未公布"),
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
    parser.add_argument("--records", required=True,
                        help="route=result 记录 JSON 路径（fetch 原始记录数组）")
    parser.add_argument("--fields", required=True,
                        help="detail_fields 提取的结构化字段 JSON 路径（数组，与记录一一对应）")
    parser.add_argument("--docid", default=DOCID_DEFAULT,
                        help="企微智能表格 docid；不传则读 WECOM_RESULT_DOCID 或 WECOM_NOTIFY_DOCID")
    parser.add_argument("--sheet-title", default=SHEET_DEFAULT)
    parser.add_argument("--source-name", default="未标注")
    parser.add_argument("--fetch-time", default=time.strftime("%Y-%m-%d %H:%M:%S"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.docid:
        print("缺少 docid：请传 --docid 或设置环境变量 WECOM_RESULT_DOCID / WECOM_NOTIFY_DOCID",
              file=sys.stderr)
        sys.exit(1)

    with open(args.records, encoding="utf-8") as f:
        records = json.load(f)
    with open(args.fields, encoding="utf-8") as f:
        fields_list = json.load(f)
    if len(records) != len(fields_list):
        print(f"记录数 {len(records)} 与字段数 {len(fields_list)} 不一致", file=sys.stderr)
        sys.exit(1)

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    records_out = [{"values": build_result_row(r, fl, args.source_name,
                                               args.fetch_time, now)}
                   for r, fl in zip(records, fields_list)]

    if not args.dry_run:
        # ── 跨班次查重：与现有去重ID撞车的行跳过；批内 seen 收敛 ──
        existing_ids = fetch_existing_dedup_ids(args.docid, args.sheet_title)
        kept, skipped, seen = [], [], set()
        for item in records_out:
            did = str(item["values"].get("去重ID") or "")
            if did and (did in existing_ids or did in seen):
                skipped.append(did)
                continue
            seen.add(did)
            kept.append(item)
        if skipped:
            print(f"查重跳过 {len(skipped)} 条（去重ID已在结果公告表中）：")
            for did in skipped:
                print(f"  - {did[:70]}")
        records_out = kept
    if not records_out:
        print("查重后待写 0 条，无需写结果公告表")
        return

    if args.dry_run:
        print(f"dry-run：将写 {len(records_out)} 条到「{args.sheet_title}」")
        print(json.dumps(records_out[:2], ensure_ascii=False, indent=1)[:2500])
        return

    payload = json.dumps({"docid": args.docid, "sheet_title": args.sheet_title,
                          "records": records_out}, ensure_ascii=False)
    resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                             f"result_resp_{os.urandom(8).hex()}.json")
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
    print(f"写表成功：{len(records_out)} 条 →「{args.sheet_title}」（消息确认情况=待确认）")
    if helper:
        print(f"helper_msg: {helper[:200]}")


if __name__ == "__main__":
    main()
