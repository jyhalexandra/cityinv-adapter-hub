# -*- coding: utf-8 -*-
# 剔除表写表入口：把规则初审引擎判为 CULL 的记录写入「AI剔除线索」子表。
# 输入 = screen_rule_engine.py 的输出 JSON（取其中的 cull 数组）。
# 与主表 smart_sheet_write.py 并列，构成「命中 → 初审 → 分流写表」链路的两条出口。
#
# 用法：
#   python3 cull_sheet_write.py --screened <分流结果JSON路径> \
#       [--docid <企微智能表格docid>] [--sheet-title AI剔除线索] \
#       [--source-name <来源网站名>] [--fetch-time "YYYY-MM-DD HH:mm:ss"] [--dry-run]
# docid 未传参时读环境变量 WECOM_CULL_DOCID；两者都缺则就地报错退出。
#
# 剔除表 18 列全部由本脚本填写，禁留空列，信息密度对齐主表：
#   真实值优先：线索类型（公告类型字段优先、标题推断兜底）、采购人招标人（列表层字段
#              优先、详情正文提取兜底）、预算金额万元（列表/详情字段）、
#              地区（记录 region 字段优先、区域性来源按站点属地补全）、
#              投标截止时间（列表/详情字段）、发布时间——有就写真实值；
#   仅列表层与详情层都拿不到的字段才写「未公布」：代理机构及上述字段缺失时的兜底；
#   报名/文件获取截止时间：详情正文提取到 get_deadline 才写真实值，否则「未公布」；
#   摘要 = 事实段（公告类型/编号/预算/截止/采购人/发布时间/地区，主表摘要同款口径）
#          + 剔除判定说明，自成一体可读；详情层已改判准入的记录不进本表（走主表）；
#   剔除原因 = screen_rule_engine.py 生成的 R1–R4 标准文本，原样写入，不在此改写；
#   原文链接：url 列必须给 link（text-only 会被服务端静默丢弃）——
#            有真实 detail_url 时写「公告原文」；无 URL 时用表格文档地址兜底，
#            text 注明「无独立原文链接」；
#   时间列：线索抓取时间、最后更新时间。
# 后续详情核验不回改本表。
# 跨班次查重（2026-12-18 用户拍板补齐）：写表前拉取本表现有「去重ID」集合，
#   待写记录的去重ID已存在时跳过该行（上云验证 run 与晚班次先后写同一公告的根因）。
#   拉表失败的处置：fast-fail 中止本次写表——宁可不写，不可写重（重复记录须人工删）。
import argparse
import json
import os
import subprocess
import sys
import time

# docid 一律从环境变量读取，禁止写进代码（本仓库是公开仓库）
DOCID_DEFAULT = os.environ.get("WECOM_CULL_DOCID", "")
SHEET_DEFAULT = "AI剔除线索"
IMPORT_WAY_AI_SEARCH = [{"id": "o2WFPM", "text": "AI来源搜索"}]

# 区域性来源站点 → 站点属地（列表层记录无 region 字段时补全，来源已知信息不属猜测）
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
    """标题/采购人标准化：去空白，用于去重ID。"""
    return "".join(str(text or "").split())


def fetch_existing_dedup_ids(docid, sheet_title):
    """拉取剔除表现有记录的「去重ID」全量集合。
    CLI 返回结构：顶层 {records:[...], next:<下页起始偏移>, total:N}，
    每页默认 40 条，next 为空/等于已取总数时收尾。
    任何失败就地抛错——查重拿不到现状时宁可不写（fast-fail，禁止跳过查重硬写）。"""
    existing = set()
    start = 0
    while True:
        resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                                 f"cull_dedup_{os.urandom(8).hex()}.json")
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
    """线索类型：公告类型字段优先，标题推断兜底（与主表线索类型口径一致）。
    结果公示/单一来源类标题按其实际公告形态命名，不笼统写「采购公告」。"""
    doc_type = str(record.get("doc_type") or record.get("notice_type")
                   or record.get("project_type") or record.get("purchase_method") or "")
    if doc_type:
        return doc_type
    if "中标（成交）结果公告" in title:
        return "中标（成交）结果公告"
    if "流标公示" in title:
        return "流标公示"
    if "终止公告" in title or "终止公示" in title:
        return "终止公告"
    if "中标公告" in title:
        return "中标公告"
    if "成交公告" in title or "成交公示" in title:
        return "成交公告"
    if "中标结果公告" in title or "结果公示" in title:
        return "中标结果公告"
    if "单一来源" in title:
        return "单一来源采购公示"
    if "资格预审" in title:
        return "资格预审公告"
    if "比选" in title:
        return "比选公告"
    if "询价" in title or "询比" in title:
        return "询价公告"
    if "磋商" in title or "谈判" in title:
        return "竞争性磋商/谈判公告"
    if "竞价" in title:
        return "竞价公告"
    if "招标" in title or "投标" in title:
        return "招标公告"
    return "采购公告"


def parse_budget(record):
    """预算金额：budget/budget_price/budget_amount 字段有值时解析为万元数值（number 列）。
    纯数字按口径解释（<1000 视为万元、≥1000 视为元）；带「万」的文本按万元取数。
    无字段或不合规 → 字符串「未公布」。"""
    import re
    raw = record.get("budget") or record.get("budget_price") or record.get("budget_amount") or ""
    raw = str(raw).strip()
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
    # 整数万元不带小数点（45 而非 45.0），与公告原文口径一致
    num = round(num, 2)
    return int(num) if num == int(num) else num


def build_cull_row(record, source_name, fetch_time, now, docid=""):
    """单条 CULL 记录 → 剔除表 18 列 values，全部列非空，信息密度对齐主表。"""
    title = str(record.get("title", "") or "")
    reason = str(record.get("cull_reason", "") or "")
    url = str(record.get("detail_url", "") or "")
    publish_date = str(record.get("publish_date", "") or record.get("createDate", "") or "")[:10] or "未公布"
    buyer = str(record.get("buyer") or record.get("purchase_com") or record.get("purchase_name")
                or record.get("company") or record.get("purchaseCom") or "") or "未公布"
    agent = str(record.get("agent") or "") or "未公布"
    deadline = str(record.get("deadline") or record.get("end_time")
                   or record.get("bid_opening_time") or "") or "未公布"
    get_deadline = str(record.get("get_deadline") or "") or "未公布"
    region = str(record.get("region") or "") or SOURCE_REGION.get(source_name, "未公布")
    notice_type = infer_notice_type(record, title)

    # url 列：text-only 值会被服务端静默丢弃，必须带 link；
    # 无真实公告链接时兜底指向表格文档本身（text 语义已说明，不冒充公告原文）
    if url.startswith("http"):
        link_value = [{"text": "公告原文", "link": url, "type": "url"}]
    elif docid.startswith("s3_"):
        link_value = [{"text": "无独立原文链接（列表层记录，说明见摘要）",
                       "link": f"https://doc.weixin.qq.com/smartsheet/{docid}", "type": "url"}]
    else:
        link_value = [{"text": "未公布", "type": "url"}]

    # 摘要 = 事实段（与主表摘要同款口径，公告可得事实逐一拼入）+ 判定说明，
    # 不再只抄引擎原因的后半句；剔除原因列仍保留引擎 R1–R4 标准全文
    facts = [f"公告类型：{notice_type}"]
    if record.get("record_key"):
        facts.append(f"公告编号：{record['record_key']}")
    budget_val = parse_budget(record)
    if isinstance(budget_val, float):
        facts.append(f"预算：{budget_val} 万元")
    if deadline != "未公布":
        facts.append(f"投标截止：{deadline}")
    if get_deadline != "未公布":
        facts.append(f"报名/获取文件截止：{get_deadline}")
    if buyer != "未公布":
        facts.append(f"采购人：{buyer}")
    if publish_date != "未公布":
        facts.append(f"发布时间：{publish_date}")
    if region != "未公布":
        facts.append(f"地区：{region}")
    rule_tag = reason.split("：", 1)[0] if "：" in reason else "规则初审"
    rule_text = ("；".join(facts)
                 + f"。本次判定：{rule_tag}，不进入主表跟进。判定依据："
                 + reason.split("：", 1)[-1])

    return {
        "线索标题": title,
        "线索类型": notice_type,
        "采购人招标人": buyer,
        "代理机构": agent,
        "预算金额万元": str(budget_val) if isinstance(budget_val, float) else budget_val,
        "地区": region,
        "线索抓取时间": fetch_time,
        "最后更新时间": now,
        "发布时间": publish_date,
        "报名/文件获取截止时间": get_deadline,
        "投标截止时间": deadline,
        "原文链接": link_value,
        "来源网站": source_name,
        "摘要": rule_text[:400],
        "标题标准化": normalize(title),
        "去重ID": f"{normalize(title)}||{normalize(buyer)}",
        "剔除原因": reason,
        "线索导入方式": IMPORT_WAY_AI_SEARCH,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screened", required=True, help="screen_rule_engine.py 输出的 JSON 路径")
    parser.add_argument("--docid", default=DOCID_DEFAULT,
                        help="企微智能表格 docid；不传则读环境变量 WECOM_CULL_DOCID")
    parser.add_argument("--sheet-title", default="AI剔除线索")
    parser.add_argument("--source-name", default="未标注")
    parser.add_argument("--fetch-time", default=time.strftime("%Y-%m-%d %H:%M:%S"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.docid:
        print("缺少 docid：请传 --docid 或设置环境变量 WECOM_CULL_DOCID", file=sys.stderr)
        sys.exit(1)

    with open(args.screened, encoding="utf-8") as f:
        screened = json.load(f)
    culled = screened.get("cull", [])
    if not culled:
        print("剔除 0 条，无需写表")
        return

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    records = [{"values": build_cull_row(r, args.source_name, args.fetch_time, now, args.docid)}
               for r in culled]

    if not args.dry_run:
        # ── 跨班次查重（2026-12-18 用户拍板）：与现有去重ID撞车的行跳过 ──
        # 批内自身也可能重复（同公告多关键词搜出/同班双写），用 seen 边过边收敛。
        # dry-run 不拉表——dry-run 的用途是核对将写内容，不访问线上现状。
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
            print(f"查重跳过 {len(skipped)} 条（去重ID已在剔除表中）：")
            for did in skipped:
                print(f"  - {did[:70]}")
        records = kept
    if not records:
        print("查重后待写 0 条，无需写表")
        return

    if args.dry_run:
        print(f"dry-run：将写 {len(records)} 条到「{args.sheet_title}」")
        print(json.dumps(records, ensure_ascii=False, indent=1)[:3000])
        return

    # wecom-cli 的 --json 参数只收字符串本体（@文件路径会按字面 JSON 解析报 893001），
    # 记录可能含引号等特殊字符，用参数文件方式经由 stdin 传入最稳。
    payload = json.dumps({"docid": args.docid, "sheet_title": args.sheet_title,
                          "records": records}, ensure_ascii=False)
    # -o 目标文件已存在时 CLI 直接报错（os error 17），每次用独立临时文件
    resp_path = os.path.join(os.environ.get("TMPDIR", "/tmp"),
                             f"cull_resp_{os.urandom(8).hex()}.json")
    proc = subprocess.run(
        ["wecom-cli", "smartsheet", "records", "add",
         "--json", payload, "-o", resp_path],
        capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        # wecom-cli 的错误 JSON 走 stdout，stderr 通常为空，两边都打出来才能定位
        print(f"写表失败 stderr: {proc.stderr[:500]}", file=sys.stderr)
        print(f"写表失败 stdout: {proc.stdout[:1500]}", file=sys.stderr)
        sys.exit(1)
    with open(resp_path, encoding="utf-8") as f:
        resp = json.load(f)
    if resp.get("errcode") != 0:
        print(f"写表接口报错：{resp.get('errmsg') or resp.get('error', {}).get('message', '未知')}",
              file=sys.stderr)
        sys.exit(1)
    helper = resp.get("helper_msg") or ""
    print(f"写表成功：{len(records)} 条 →「{args.sheet_title}」")
    if helper:
        print(f"helper_msg: {helper[:200]}")


if __name__ == "__main__":
    main()
