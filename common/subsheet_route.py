# -*- coding: utf-8 -*-
# 子表分流公共入口（2026-12-24 用户拍板全站推广）：把「结果公告」与
# 「变更｜终止公告」两张子表的分流收敛到这里，所有适配器 run_pipeline
# 第 4.5 步统一调用本脚本（新站复制 _template 即自带，无需单独配置）。
#
# 分流依据 = doc_type（站方结构化公告类型）优先、标题状态词兜底，与规则
# 引擎相互独立：无论准入主表还是 R1 剔除，结果/失败类都补进子表
# （通知池 = pass + cull，12-23 软研院判例：被剔失败公告仍须进通知表）。
#   结果类（候选人公示/中标结果）→ result_sheet_write.py →「结果公告」表
#   状态类（变更/澄清/终止/流标/失败…）→ notify_sheet_write.py --direct
#                                        →「变更｜终止公告」表
#
# 环境变量：WECOM_RESULT_DOCID（缺省回退 WECOM_NOTIFY_DOCID，两子表同文档）、
# WECOM_NOTIFY_DOCID。未配置时对应出口自动跳过——新站零配置可跑通全链路，
# 仓库 Secrets 配好即自动生效（Secrets 仓库级一次配置，所有 workflow 共享）。
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

COMMON = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, COMMON)

from screen_rule_engine import RESULT_WORDS  # noqa: E402  R1 定标结果类词表单一出处

STATUS_WORDS = ("变更", "澄清", "更正", "延期", "补遗", "补充",
                "终止", "取消", "暂停", "流标", "废标", "失败")


def match_words(text, words):
    """与 screen_rule_engine 同口径的词匹配（token 等英文词不区分大小写）。"""
    low = text.lower()
    return [w for w in words if (w.lower() in low if w.isascii() else w in text)]


def result_hit(rec):
    """结果公告类判定：doc_type 结构化优先，标题结果词兜底。
    词表与规则引擎定标结果类（RESULT_WORDS）同源——终止/流标类归通知表，
    结果公告表只收已定标的结果公告（2026-12-25 用户拍板口径）。"""
    doc_type = str(rec.get("doc_type") or "")
    title = str(rec.get("title") or "")
    if "候选人" in doc_type or "候选人" in title:
        return True
    return bool(match_words(title, RESULT_WORDS)
                or match_words(doc_type, RESULT_WORDS)
                or "采购结果" in doc_type)


def notify_type_of(rec):
    """状态类三分类：流标/终止/变更澄清，doc_type 与标题合并判定。"""
    text = str(rec.get("doc_type") or "") + str(rec.get("title") or "")
    if any(w in text for w in ("失败", "流标", "废标")):
        return "流标"
    if any(w in text for w in ("终止", "取消", "暂停")):
        return "终止"
    return "变更/澄清"


def fields_for(rec):
    """列表层记录直捞可填字段（无详情结构化接口的站走此兜底）。
    键与 result_sheet_write.build_result_row 对齐：buyer/agent/region/win_price_wan/extra。"""
    fields = {}
    if str(rec.get("region") or ""):
        fields["region"] = rec["region"]
    buyer = str(rec.get("buyer") or rec.get("company")
                or rec.get("purchase_com") or rec.get("purchase_name") or "")
    if buyer:
        fields["buyer"] = buyer
    return fields


def run_writer(script, *args):
    """调写表脚本，非零退出就地崩溃（fast-fail，与 run_pipeline.run_python 同口径）。"""
    proc = subprocess.run([sys.executable, os.path.join(COMMON, script), *args])
    if proc.returncode != 0:
        print(f"{script} 执行失败，链路中止", file=sys.stderr)
        sys.exit(proc.returncode)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screened", required=True,
                        help="screened_enriched.json 路径（pass+cull 全量参与子表分流）")
    parser.add_argument("--source-name", default="未标注")
    parser.add_argument("--dry-run", action="store_true",
                        help="透传给下游写表脚本，只打印不写表")
    args = parser.parse_args()

    with open(args.screened, encoding="utf-8") as f:
        screened = json.load(f)
    pool = list(screened.get("pass") or []) + list(screened.get("cull") or [])

    result_records = [r for r in pool if result_hit(r)]
    notify_direct = []
    for r in pool:
        if result_hit(r):
            continue
        text = str(r.get("doc_type") or "") + str(r.get("title") or "")
        hit = next((w for w in STATUS_WORDS if w in text), "")
        if not hit:
            continue
        item = dict(r)
        item["_notify_type"] = notify_type_of(r)
        item["_notify_word"] = str(r.get("doc_type") or "") or hit
        notify_direct.append(item)

    # 空串归一：Secret 存在但值为空时 getenv 返回 ""，等价未配置，
    # RESULT 缺省回退 NOTIFY（两子表同文档时只需配一个）
    notify_docid = (os.environ.get("WECOM_NOTIFY_DOCID") or "").strip()
    result_docid = (os.environ.get("WECOM_RESULT_DOCID") or "").strip() or notify_docid
    fetch_time = time.strftime("%Y-%m-%d %H:%M:%S")

    if not result_records and not notify_direct:
        print("子表口径：本班次无结果公告类/状态更新类记录，两张子表均不写")
        return

    tmp = tempfile.mkdtemp(prefix="subsheet_")
    dry = ["--dry-run"] if args.dry_run else []

    if result_docid and result_records:
        records_path = os.path.join(tmp, "result_records.json")
        fields_path = os.path.join(tmp, "result_fields.json")
        with open(records_path, "w", encoding="utf-8") as f:
            json.dump(result_records, f, ensure_ascii=False, indent=1)
        with open(fields_path, "w", encoding="utf-8") as f:
            json.dump([fields_for(r) for r in result_records],
                      f, ensure_ascii=False, indent=1)
        print(f"结果公告类 {len(result_records)} 条 →「结果公告」表")
        run_writer("result_sheet_write.py",
                   "--records", records_path,
                   "--fields", fields_path,
                   "--docid", result_docid,
                   "--source-name", args.source_name,
                   "--fetch-time", fetch_time, *dry)
    elif not result_records:
        print("结果公告表：本班次无结果类记录，跳过")
    else:
        print("结果公告表：未配置 WECOM_RESULT_DOCID / WECOM_NOTIFY_DOCID，跳过")

    if notify_docid and notify_direct:
        direct_path = os.path.join(tmp, "notify_direct.json")
        with open(direct_path, "w", encoding="utf-8") as f:
            json.dump({"pass": notify_direct}, f, ensure_ascii=False, indent=1)
        print(f"状态更新类 {len(notify_direct)} 条 →「变更｜终止公告」表")
        run_writer("notify_sheet_write.py",
                   "--screened", direct_path,
                   "--docid", notify_docid,
                   "--source-name", args.source_name,
                   "--direct", *dry)
    elif not notify_direct:
        print("通知表：本班次无状态类记录，跳过")
    else:
        print("通知表：未配置 WECOM_NOTIFY_DOCID，跳过")


if __name__ == "__main__":
    main()
