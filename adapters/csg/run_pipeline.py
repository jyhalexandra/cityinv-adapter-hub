# 单站适配器全链路 runner：抓取 → 15 词命中 → 规则初审 → 分流写表。
# GitHub Actions 定时任务跑的就是这个文件；本地也可手动执行。
#
# 用法：
#   python3 run_pipeline.py --date-from 2026-12-18 --date-to 2026-12-18 [--dry-run]
#
# 必需环境变量（GitHub 仓库 Secrets 里配）：
#   WECOM_MAIN_DOCID   主表「抓取线索」所在智能表格 docid
#   WECOM_CULL_DOCID   剔除表「AI剔除线索」所在智能表格 docid
#   WECOM_NOTIFY_DOCID 通知表「变更｜终止公告」所在智能表格 docid（缺省则跳过通知写表）
import argparse
import json
import os
import subprocess
import sys

ADAPTER_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(ADAPTER_DIR))   # adapters/<site>/ → 仓库根（两层）
COMMON = os.path.join(REPO_ROOT, "common")
sys.path.insert(0, COMMON)
sys.path.insert(0, ADAPTER_DIR)

# ── 适配器常量 ──
SITE_NAME = "南方电网供应链统一服务平台"
ADAPTER_MODULE = "fetch"           # 本目录 fetch.py，含 fetch(date_from, date_to)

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

    # 第 3.5 步：剔除线索详情补全（南方电网站详情页 HTML 直出无反爬，
    # 后续把「南方电网供应链统一服务平台」加进 common/enrich_cull_details.py
    # 的 DETAIL_SITES 白名单（headless 通道）后自动生效；未加白名单前按列表层口径透传）。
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

    # 第 4.5 步：通知表。准入记录中标题含变更/澄清/更正/终止/流标等状态词的，
    # 另写「变更｜终止公告」通知表提醒人工跟进；主表照常写，不影响分流。
    notify_docid = os.environ.get("WECOM_NOTIFY_DOCID", "")
    if notify_docid and screened["pass"]:
        run_python(os.path.join(COMMON, "notify_sheet_write.py"),
                   "--screened", out("screened_enriched.json"),
                   "--docid", notify_docid,
                   "--source-name", args.source_name)

    print("\n链路完成。")


if __name__ == "__main__":
    main()
