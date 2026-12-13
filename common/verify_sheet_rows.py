# -*- coding: utf-8 -*-
# 写表闸门：任何 agent 向企微智能表格写入抓取线索前，必须先跑本脚本核对
# 待写记录是否全部来自引擎提交件的命中清单（window_hits）。
# 校验不过就地崩溃（非零退出），绝不放行。
#
# 用法：
#   python3 verify_sheet_rows.py --submission <controller_submission 或 merged_output 的 JSON 路径> \
#       --rows <待写记录 JSON 文件路径>
#
# 待写记录 JSON 格式（数组，每项至少含 title，可选 detail_url）：
#   [{"title": "公告标题", "detail_url": "https://..."}, ...]
#
# 校验规则：
#   1. 提交件 collection_gate 必须为 PASS；
#   2. 待写每一行的 title（规范化后）必须能在提交件的命中清单里找到；
#      命中清单 = 各 source_results[].window_hits 的 title/detail_url 集合；
#   3. 命中清单为空时，任何待写记录都拒绝（命中 0 就写 0 条）。
import argparse
import json
import re
import sys


def normalize(text):
    """标题规范化：去空白、全角转半角、转小写，用于对账比较。"""
    if not text:
        return ""
    text = str(text)
    # 全角转半角
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            ch = " "
        elif 0xFF01 <= code <= 0xFF5E:
            ch = chr(code - 0xFEE0)
        out.append(ch)
    text = "".join(out)
    text = re.sub(r"\s+", "", text)
    return text.lower()


def load_hits(submission):
    """从提交件/merged 输出中提取引擎放行的命中清单。

    支持两种文件：
    - merged_output（consume_webfetch_results 的完整输出）：
      逐来源取 source_results[].window_hits；
    - controller_submission：无逐条记录，只有汇总数，
      此时以 summary.keyword_hits 为准（数量约束）。
    """
    hits = []
    for src in submission.get("source_results", []):
        hits.extend(src.get("window_hits", []))
    return hits, submission.get("summary", {}).get("keyword_hits", None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", required=True, help="提交件或 merged_output JSON 路径")
    parser.add_argument("--rows", required=True, help="待写记录 JSON 文件路径")
    args = parser.parse_args()

    with open(args.submission, encoding="utf-8") as f:
        submission = json.load(f)
    with open(args.rows, encoding="utf-8") as f:
        rows = json.load(f)

    errors = []

    # 规则 1：采集闸门必须 PASS
    gate = submission.get("collection_gate")
    if gate != "PASS":
        errors.append(f"collection_gate={gate}（非 PASS），禁止写表")

    hits, keyword_hits = load_hits(submission)
    allowed_titles = {normalize(h.get("title", "")) for h in hits if h.get("title")}
    allowed_urls = {normalize(h.get("detail_url", "")) for h in hits if h.get("detail_url")}

    # 规则 3：引擎命中 0 条 → 待写也必须 0 条
    if not hits and rows:
        errors.append(
            f"引擎命中清单为空（keyword_hits={keyword_hits}），"
            f"待写记录 {len(rows)} 条全部越权——命中 0 就写 0 条"
        )

    # 规则 2：逐行对账
    for i, row in enumerate(rows):
        title = normalize(row.get("title", ""))
        url = normalize(row.get("detail_url", ""))
        ok = (title and title in allowed_titles) or (url and url in allowed_urls)
        if not ok:
            errors.append(
                f"第 {i + 1} 行未在引擎命中清单中：title={row.get('title', '')[:60]}"
            )

    if errors:
        print("写表闸门：拒绝", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)

    print(f"写表闸门：通过（待写 {len(rows)} 条，全部在引擎命中清单内，"
          f"引擎 keyword_hits={keyword_hits}）")


if __name__ == "__main__":
    main()
