# 单站适配器全链路 runner：抓取 → 三路分流（main 两道门 / change 通知表 / result 结果表）。
# 从中国核工业适配器的 run_pipeline 复制改常量（2026-12-21），
# 2026-12-22 加三路分流：国家管网 1招标公告并入主线；13/14 直达「变更｜终止公告」；
# 2/3 直达「结果公告」。
#
# 用法：
#   python3 run_pipeline.py --date-from 2026-12-20 --date-to 2026-12-21 [--dry-run]
#
# 必需环境变量（正式写表时需要；dry-run 不需要）：
#   WECOM_MAIN_DOCID   主表「抓取线索」所在智能表格 docid
#   WECOM_CULL_DOCID   剔除表「AI剔除线索」所在智能表格 docid
#   WECOM_NOTIFY_DOCID 通知表「变更｜终止公告」docid（缺省跳过）
#   WECOM_RESULT_DOCID 结果表「结果公告」docid（缺省回退 WECOM_NOTIFY_DOCID，再缺省跳过）
import argparse
import json
import os
import subprocess
import sys
import time

ADAPTER_DIR = os.path.dirname(os.path.abspath(__file__))
# 本地开发目录在仓库外：common 固定指向 cityinv-adapter-hub
REPO_ROOT = os.path.dirname(os.path.dirname(ADAPTER_DIR))   # adapters/<site>/ → 仓库根（两层）
COMMON = os.path.join(REPO_ROOT, "common")
sys.path.insert(0, COMMON)
sys.path.insert(0, ADAPTER_DIR)

# ── 适配器自定义常量 ──
SITE_NAME = "国家管网集团数字供应链平台"
ADAPTER_MODULE = "fetch"             # adapters/pipechina/fetch.py，含 fetch(date_from, date_to)

OUTPUT_DIR = os.environ.get("PIPELINE_OUT_DIR", ADAPTER_DIR)


def step(n, name):
    print(f"\n===== 第 {n} 步：{name} =====")


def run_python(script, *args):
    """跑公用脚本，非零退出就地崩溃（fast-fail，不带兜底）。"""
    proc = subprocess.run([sys.executable, script, *args])
    if proc.returncode != 0:
        print(f"{script} 执行失败，链路中止", file=sys.stderr)
        sys.exit(proc.returncode)


def extract_fields(records, fetch_mod, out_path, label):
    """批量提详情结构化字段（单条失败降级空字段不中断链路，写 detail_error）。"""
    fields_list = []
    for r in records:
        try:
            fields_list.append(fetch_mod.detail_fields(
                r["record_key"], r.get("notice_type") or "", r.get("channel") or ""))
        except Exception as e:
            print(f"  详情字段提取失败 {r['record_key']}：{str(e)[:120]}")
            fields_list.append({"detail_error": str(e)[:150]})
        time.sleep(0.2)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(fields_list, f, ensure_ascii=False, indent=1)
    print(f"{label} {len(records)} 条详情字段提取完成")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True)
    parser.add_argument("--date-to", required=True)
    parser.add_argument("--dry-run", action="store_true", help="只写本地 JSON，不写企微表")
    parser.add_argument("--source-name", default=SITE_NAME)
    args = parser.parse_args()

    fetch_mod = __import__(ADAPTER_MODULE)
    out = lambda name: os.path.join(OUTPUT_DIR, name)

    # 第 1 步：适配器抓六栏目列表（记录自带 route 标签 main/change/result）
    step(1, f"抓取 {SITE_NAME} 六栏目列表")
    records = fetch_mod.fetch(args.date_from, args.date_to)
    with open(out("records.json"), "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    change_records = [r for r in records if r.get("route") == "change"]
    result_records = [r for r in records if r.get("route") == "result"]
    main_records = [r for r in records if r.get("route") == "main"]
    with open(out("change_records.json"), "w", encoding="utf-8") as f:
        json.dump(change_records, f, ensure_ascii=False, indent=1)
    with open(out("result_records.json"), "w", encoding="utf-8") as f:
        json.dump(result_records, f, ensure_ascii=False, indent=1)
    with open(out("main_records.json"), "w", encoding="utf-8") as f:
        json.dump(main_records, f, ensure_ascii=False, indent=1)
    print(f"抓到 {len(records)} 条：主线 {len(main_records)}｜变更/异常直达通知 {len(change_records)}"
          f"｜结果直达 {len(result_records)}")

    # 第 1.5 步：route=change（cat=13 变更/14 异常）详情提字段（绕过两道门直达通知表，
    # 栏目本身即状态分类）。
    step("1.5", "变更/异常栏目详情提字段（直达通知表）")
    if change_records:
        extract_fields(change_records, fetch_mod, out("change_fields.json"), "变更/异常")
    else:
        print("变更/异常栏目窗口内 0 条，跳过")

    # 第 1.6 步：route=result（cat=2 候选人公示/3 中标结果）详情提字段
    # （绕过两道门直达结果表，栏目本身即结果分类）。
    step("1.6", "结果类栏目详情提字段（直达结果公告表）")
    if result_records:
        extract_fields(result_records, fetch_mod, out("result_fields_extract.json"), "结果类")
    else:
        print("结果类栏目窗口内 0 条，跳过")

    # 第 2 步起：route=main 记录照常走两道门（15 词命中 + 规则初审）。
    step(2, "15 词关键词命中（仅主线记录）")
    proc = subprocess.run(
        [sys.executable, os.path.join(COMMON, "match_keywords.py"),
         out("main_records.json"), "--date-from", args.date_from, "--date-to", args.date_to],
        capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"match_keywords 失败：{proc.stderr[:500]}", file=sys.stderr)
        sys.exit(proc.returncode)
    with open(out("keyword_hits.json"), "w", encoding="utf-8") as f:
        f.write(proc.stdout)
    hits = json.loads(proc.stdout)
    hit_indexes = sorted({i for kw in hits["ledger"] for i in kw["record_indexes"]})
    main_hit_records = [hits["eligible_records"][i] for i in hit_indexes]
    print(f"主线窗口内 {hits['eligible_record_count']} 条，15 词命中 {len(main_hit_records)} 条送初审")

    # 第 3 步：规则初审（二态分流）。铁律：只把主线 15 词命中的记录送初审，
    # 命中 0 就初审 0 条（未命中词的记录不进任何表）。
    step(3, "规则初审")
    eligible_path = out("hit_records.json")
    with open(eligible_path, "w", encoding="utf-8") as f:
        json.dump(main_hit_records, f, ensure_ascii=False, indent=1)
    run_python(os.path.join(COMMON, "screen_rule_engine.py"),
               "--input", eligible_path,
               "--output", out("screened.json"))
    with open(out("screened.json"), encoding="utf-8") as f:
        screened = json.load(f)
    print(f"15 词命中 {len(main_hit_records)} 条送初审：准入 {screened['summary']['pass']} 条，剔除 {screened['summary']['cull']} 条")

    # 第 3.5 步：剔除线索详情补全。国家管网详情是纯 HTTP 结构化接口（无浏览器、无反爬），
    # 但详情正文在电子招标系统二级接口，enrich 白名单按 headless 通道抓的是 detail.html
    # 壳页（无正文），按口径暂不入白名单：列表层标题+接口已可判型，剔除表按列表层口径写。
    step(3.5, "剔除线索详情补全（国家管网暂不在白名单，列表层口径原样写表）")
    run_python(os.path.join(COMMON, "enrich_cull_details.py"),
               "--screened", out("screened.json"),
               "--output", out("screened_enriched.json"),
               "--site-name", args.source_name,
               "--text-dir", out("detail_text"))
    with open(out("screened_enriched.json"), encoding="utf-8") as f:
        screened = json.load(f)
    print(f"详情补全后：准入 {screened['summary']['pass']} 条，剔除 {screened['summary']['cull']} 条")

    # 第 4 步：写表（dry-run 只落本地 JSON）。
    if args.dry_run:
        step(4, "dry-run：不写企微表")
        print(f"主线准入 {screened['summary']['pass']} 条 / 剔除 {screened['summary']['cull']} 条；"
              f"变更/异常 {len(change_records)} 条待写通知表；结果类 {len(result_records)} 条待写结果表")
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
        "source_results": [{"source": SITE_NAME, "window_hits": main_records}],
        "summary": {"keyword_hits": len(main_hit_records)},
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

    # 第 4.5 步：变更/异常直达通知表（栏目即状态分类，绕过两道门）。
    notify_docid = os.environ.get("WECOM_NOTIFY_DOCID", "")
    if change_records and notify_docid:
        step("4.5", "变更/异常 → 写「变更｜终止公告」通知表")
        # 直达记录并入详情结构化字段（采购人/代理机构/变更内容），带 --direct 收录
        with open(out("change_fields.json"), encoding="utf-8") as f:
            change_fields = json.load(f)
        change_direct = []
        for r, fl in zip(change_records, change_fields):
            r2 = dict(r)
            if fl.get("buyer"):
                r2["buyer"] = fl["buyer"]
            if fl.get("agent"):
                r2["agent"] = fl["agent"]
            if fl.get("extra"):
                r2["_notify_extra"] = fl["extra"]
            change_direct.append(r2)
        with open(out("change_for_notify.json"), "w", encoding="utf-8") as f:
            json.dump({"pass": change_direct, "cull": []}, f, ensure_ascii=False, indent=1)
        run_python(os.path.join(COMMON, "notify_sheet_write.py"),
                   "--screened", out("change_for_notify.json"),
                   "--docid", notify_docid,
                   "--source-name", args.source_name,
                   "--direct")
    elif change_records:
        print("变更/异常记录存在但缺 WECOM_NOTIFY_DOCID，通知表跳过")

    # 第 4.6 步：结果类直达结果表。
    result_docid = os.environ.get("WECOM_RESULT_DOCID",
                                  os.environ.get("WECOM_NOTIFY_DOCID", ""))
    if result_records and result_docid:
        step("4.6", "结果类 → 写「结果公告」表")
        run_python(os.path.join(COMMON, "result_sheet_write.py"),
                   "--records", out("result_records.json"),
                   "--fields", out("result_fields_extract.json"),
                   "--docid", result_docid,
                   "--source-name", args.source_name)
    elif result_records:
        print("结果类记录存在但缺 WECOM_RESULT_DOCID / WECOM_NOTIFY_DOCID，结果表跳过")

    # 第 4.7 步：主线子表分流（2026-12-24 全站推广，common/subsheet_route.py 统一出口）。
    # 主线（cat=1/4）准入+剔除记录走 doc_type 优先+标题兜底分流：标题含结果类词
    # →「结果公告」表、状态类词→「变更｜终止公告」表；直达出口已处理 13/14 与 2/3
    # 专属栏目，这里只兜主线标题碰词的记录。未配置 Secrets 时自动跳过。
    run_python(os.path.join(COMMON, "subsheet_route.py"),
               "--screened", out("screened_enriched.json"),
               "--source-name", args.source_name)

    print("\n链路完成。")


if __name__ == "__main__":
    main()
