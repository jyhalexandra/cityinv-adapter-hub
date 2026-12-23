# 单站适配器全链路 runner：抓取 → 15 词命中 → 规则初审 → 分流写表。
# GitHub Actions 定时任务跑的就是这个文件；本地也可手动执行。
#
# 用法：
#   python3 run_pipeline.py --date-from 2026-12-13 --date-to 2026-12-13 [--dry-run]
#
# 必需环境变量（GitHub 仓库 Secrets 里配）：
#   WECOM_MAIN_DOCID    主表「抓取线索」所在智能表格 docid
#   WECOM_CULL_DOCID    剔除表「AI剔除线索」所在智能表格 docid
#   WECOM_NOTIFY_DOCID  通知表「变更｜终止公告」所在智能表格 docid（缺省则跳过子表写表）
#   WECOM_RESULT_DOCID  结果表「结果公告」所在智能表格 docid（缺省回退 WECOM_NOTIFY_DOCID，
#                       两张子表与通知表同文档，不配也能写）
import argparse
import json
import os
import subprocess
import sys
import time

ADAPTER_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(ADAPTER_DIR))
COMMON = os.path.join(REPO_ROOT, "common")
sys.path.insert(0, COMMON)
sys.path.insert(0, ADAPTER_DIR)

# ── 适配器需自定义的两个常量（复制本目录时改这里）──
SITE_NAME = "中国联通采购与招标网"
ADAPTER_MODULE = "fetch"           # adapters/<site>/fetch.py，含 fetch(date_from, date_to)

OUTPUT_DIR = os.environ.get("PIPELINE_OUT_DIR", ADAPTER_DIR)


def step(n, name):
    print(f"\n===== 第 {n} 步：{name} =====")


def run_python(script, *args):
    """跑公用脚本，非零退出就地崩溃（fast-fail，不带兜底）。"""
    proc = subprocess.run([sys.executable, script, *args])
    if proc.returncode != 0:
        print(f"{script} 执行失败，链路中止", file=sys.stderr)
        sys.exit(proc.returncode)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True)
    parser.add_argument("--date-to", required=True)
    parser.add_argument("--dry-run", action="store_true", help="只写本地 JSON，不写企微表")
    parser.add_argument("--source-name", default=SITE_NAME)
    args = parser.parse_args()

    fetch_mod = __import__(ADAPTER_MODULE)
    fetch_time = time.strftime("%Y-%m-%d %H:%M:%S")
    out = lambda name: os.path.join(OUTPUT_DIR, name)

    # 第 1 步：适配器抓列表
    step(1, f"抓取 {SITE_NAME} 公告列表")
    records = fetch_mod.fetch(args.date_from, args.date_to)
    with open(out("records.json"), "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"抓到 {len(records)} 条")

    # 第 2 步：15 词命中（match_keywords 输出到 stdout，直接捕获落盘）
    step(2, "15 词关键词命中")
    proc = subprocess.run(
        [sys.executable, os.path.join(COMMON, "match_keywords.py"),
         out("records.json"), "--date-from", args.date_from, "--date-to", args.date_to],
        capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"match_keywords 失败：{proc.stderr[:500]}", file=sys.stderr)
        sys.exit(proc.returncode)
    with open(out("keyword_hits.json"), "w", encoding="utf-8") as f:
        f.write(proc.stdout)
    hits = json.loads(proc.stdout)
    n_hit_records = len({i for kw in hits["ledger"] for i in kw["record_indexes"]})
    print(f"窗口内 {hits['eligible_record_count']} 条，15 词命中记录 {n_hit_records} 条参与初审")

    # 第 3 步：规则初审（二态分流）。铁律：只把 15 词命中的记录送初审，
    # 命中 0 就初审 0 条（窗口内未命中词的记录不进任何表）。
    # 命中记录从 match_keywords 的 ledger 里按 record_indexes 取：
    # hit_count 全 0 时 ledger 空集，screened.json 的 pass/cull 都是空数组。
    step(3, "规则初审")
    hit_indexes = sorted({i for kw in hits["ledger"] for i in kw["record_indexes"]})
    hit_records = [hits["eligible_records"][i] for i in hit_indexes]
    eligible_path = out("hit_records.json")
    with open(eligible_path, "w", encoding="utf-8") as f:
        json.dump(hit_records, f, ensure_ascii=False, indent=1)
    run_python(os.path.join(COMMON, "screen_rule_engine.py"),
               "--input", eligible_path,
               "--output", out("screened.json"))
    with open(out("screened.json"), encoding="utf-8") as f:
        screened = json.load(f)
    print(f"15 词命中 {len(hit_records)} 条送初审：准入 {screened['summary']['pass']} 条，剔除 {screened['summary']['cull']} 条")

    # 第 3.5 步：剔除线索详情补全。命中 15 词却被剔除的记录逐条打开详情页提取
    # 采购人/代理机构/预算/截止等正文字段，并对 R2/R3 做正文改判终判（引擎备注口径）。
    # R1 结果公示类跳过；联通/移动/电信/守正按白名单口径整站跳过；单条失败降级不中止。
    step(3.5, "剔除线索详情补全（R2/R3 正文改判 + 字段提取）")
    run_python(os.path.join(COMMON, "enrich_cull_details.py"),
               "--screened", out("screened.json"),
               "--output", out("screened_enriched.json"),
               "--site-name", args.source_name,
               "--text-dir", out("detail_text"))
    with open(out("screened_enriched.json"), encoding="utf-8") as f:
        screened = json.load(f)
    print(f"详情补全后：准入 {screened['summary']['pass']} 条，剔除 {screened['summary']['cull']} 条")

    # 第 4 步：写表（主表走 verify 闸门；剔除表直接写）。
    # 详情补全把 R2/R3 改判的记录并进了 screened_enriched.json 的 pass 数组，
    # 这里的 screened 变量已是补全后的版本，主表剔除表两个出口都从它取数。
    if args.dry_run:
        step(4, "dry-run：不写企微表")
        print(f"准入记录见 {out('screened_enriched.json')} 的 pass 数组；剔除记录见 cull 数组")
        return

    step(4, "写入企微智能表格")
    main_docid = os.environ.get("WECOM_MAIN_DOCID", "")
    cull_docid = os.environ.get("WECOM_CULL_DOCID", "")
    if not main_docid or not cull_docid:
        print("缺少 WECOM_MAIN_DOCID / WECOM_CULL_DOCID 环境变量", file=sys.stderr)
        sys.exit(1)

    # 主表：闸门要求提交件格式，适配器场景用 records.json 兼当命中清单
    # （collection_gate 由适配器自检：抓取成功即 PASS，命中 0 就写 0 条）
    submission = {
        "collection_gate": "PASS" if records is not None else "FAIL",
        "source_results": [{"source": SITE_NAME, "window_hits": records}],
        "summary": {"keyword_hits": len(hits["eligible_records"])},
    }
    with open(out("submission.json"), "w", encoding="utf-8") as f:
        json.dump(submission, f, ensure_ascii=False, indent=1)

    passed = screened["pass"]
    culled = screened["cull"]
    if passed:
        # 改判准入的记录带 enrich_note（引擎 R2/R3 备注口径），普通准入无此键
        with open(out("pass_rows.json"), "w", encoding="utf-8") as f:
            json.dump(passed, f, ensure_ascii=False, indent=1)
        run_python(os.path.join(COMMON, "smart_sheet_write.py"),
                   "--submission", out("submission.json"),
                   "--rows", out("pass_rows.json"),
                   "--docid", main_docid,
                   "--sheet-title", "抓取线索",
                   "--record-builder", os.path.join(COMMON, "record_builder_example.py"))

    if culled:
        run_python(os.path.join(COMMON, "cull_sheet_write.py"),
                   "--screened", out("screened_enriched.json"),
                   "--docid", cull_docid,
                   "--source-name", args.source_name)

    # 第 4.5 步：子表分流（2026-12-23 用户拍板：结果/失败类公告须进对应子表）。
    # 分流依据 = doc_type（站方接口 annoType 结构化分类）优先、标题状态词兜底，
    # 与规则引擎的标题判定相互独立：无论准入主表还是 R1 剔除，结果/失败类都补进子表。
    #   doc_type 含「候选人/结果」 → 「结果公告」表（result_sheet_write，绕两道门直达）
    #   标题/类型含状态词（变更/终止/失败…） → 「变更｜终止公告」表（notify_sheet_write）
    # 子表是主表/剔除表之外的提醒出口，不影响第 4 步分流结论。
    notify_docid = os.environ.get("WECOM_NOTIFY_DOCID", "")
    result_docid = os.environ.get("WECOM_RESULT_DOCID", notify_docid)
    notify_pool = screened["pass"] + screened["cull"]  # 子表口径覆盖剔除记录（软研院判例：失败公告被 R1 剔后仍须进通知表）

    def _result_hit(rec):
        """结果公告类判定：doc_type 结构化优先，标题「候选人/中标结果」兜底。"""
        dt = str(rec.get("doc_type") or "")
        title = str(rec.get("title") or "")
        return ("候选人" in dt or "中标结果" in dt
                or "候选人" in title or "中标结果" in title)

    result_records = [r for r in notify_pool if _result_hit(r)]
    result_fields = [{} for _ in result_records]  # 联通无详情结构化接口，字段全走「未公布」占位

    if notify_docid or result_docid:
        step(4.5, "子表分流（结果公告 + 变更｜终止公告）")
        if result_docid and result_records:
            with open(out("result_records.json"), "w", encoding="utf-8") as f:
                json.dump(result_records, f, ensure_ascii=False, indent=1)
            with open(out("result_fields.json"), "w", encoding="utf-8") as f:
                json.dump(result_fields, f, ensure_ascii=False, indent=1)
            print(f"结果公告类 {len(result_records)} 条 →「结果公告」表")
            run_python(os.path.join(COMMON, "result_sheet_write.py"),
                       "--records", out("result_records.json"),
                       "--fields", out("result_fields.json"),
                       "--docid", result_docid,
                       "--source-name", args.source_name,
                       "--fetch-time", fetch_time)
        # 通知表收录口径：非结果类的状态更新记录（变更/终止/失败等）。
        # doc_type 命中状态词直达收录（结构化口径）；纯标题兜底交给 notify_sheet_write 普通模式。
        notify_direct = []
        STATUS_WORDS = ("变更", "澄清", "更正", "延期", "补遗", "补充",
                        "终止", "取消", "暂停", "流标", "废标", "失败")
        for r in notify_pool:
            if _result_hit(r):
                continue
            dt = str(r.get("doc_type") or "")
            title = str(r.get("title") or "")
            hit = next((w for w in STATUS_WORDS if w in dt or w in title), "")
            if hit:
                item = dict(r)
                item["_notify_word"] = dt or hit
                if "失败" in dt or "失败" in title or "流标" in dt or "流标" in title or "废标" in dt or "废标" in title:
                    item["_notify_type"] = "流标"
                elif any(w in dt for w in ("终止", "取消", "暂停")) or any(w in title for w in ("终止", "取消", "暂停")):
                    item["_notify_type"] = "终止"
                else:
                    item["_notify_type"] = "变更/澄清"
                notify_direct.append(item)
        if notify_docid and notify_direct:
            with open(out("notify_direct.json"), "w", encoding="utf-8") as f:
                json.dump({"pass": notify_direct}, f, ensure_ascii=False, indent=1)
            print(f"状态更新类 {len(notify_direct)} 条 →「变更｜终止公告」表")
            run_python(os.path.join(COMMON, "notify_sheet_write.py"),
                       "--screened", out("notify_direct.json"),
                       "--docid", notify_docid,
                       "--source-name", args.source_name,
                       "--direct")
        if not result_records and not notify_direct:
            print("子表口径：本班次无结果公告类/状态更新类记录，两张子表均不写")

    print("\n链路完成。")


if __name__ == "__main__":
    main()
