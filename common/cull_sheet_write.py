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
# 剔除表 18 列中本脚本负责填写：线索标题、线索类型（未公布）、采购人招标人（未公布）、
# 发布时间、原文链接、来源网站、标题标准化、去重ID、剔除原因（引擎生成）、
# 线索导入方式（AI来源搜索=o2WFPM）、线索抓取时间、最后更新时间。
# 预算/地区/截止时间等详情字段列表阶段拿不到，一律「未公布」，后续详情核验不回改本表。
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


def normalize(text):
    """标题/采购人标准化：去空白，用于去重ID。"""
    return "".join(str(text or "").split())


def build_cull_row(record, source_name, fetch_time, now):
    """单条 CULL 记录 → 剔除表 18 列 values。"""
    title = str(record.get("title", "") or "")
    reason = str(record.get("cull_reason", "") or "")
    url = str(record.get("detail_url", "") or "")
    publish_date = str(record.get("publish_date", "") or record.get("createDate", "") or "")[:10] or "未公布"
    buyer = str(record.get("buyer", "") or "未公布")
    return {
        "线索标题": title,
        "线索类型": "未公布",
        "采购人招标人": buyer,
        "代理机构": "",
        "预算金额万元": "未公布",
        "地区": "未公布",
        "线索抓取时间": fetch_time,
        "最后更新时间": now,
        "发布时间": publish_date,
        "报名/文件获取截止时间": "",
        "投标截止时间": "未公布",
        "原文链接": [{"text": "公告原文", "link": url}] if url.startswith("http") else [],
        "来源网站": source_name,
        "摘要": reason.split("：", 1)[-1][:200],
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
    records = [{"values": build_cull_row(r, args.source_name, args.fetch_time, now)} for r in culled]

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
