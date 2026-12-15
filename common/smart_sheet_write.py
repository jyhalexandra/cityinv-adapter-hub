# -*- coding: utf-8 -*-
# 带闸门的唯一写表入口：向企微智能表格写抓取线索，必须走本脚本。
# 流程：verify_sheet_rows.py 校验（不过即退出）→ 拼装 wecom-cli records add → 执行 → 输出 record_ids。
# 任何 agent 绕过本脚本直接调 wecom-cli records add 写线索表，均属违规操作。
#
# 用法：
#   python3 smart_sheet_write.py --submission <提交件或merged JSON路径> \
#       --rows <待写记录JSON路径> \
#       --docid <企微智能表格docid> --sheet-title <子表名> \
#       --record-builder <记录构造脚本路径>
#
# 待写记录 JSON 格式（与 verify 一致）：
#   [{"title": "...", "detail_url": "...", ...}, ...]
# 记录构造脚本：接收单条记录 dict，返回该行的 values dict（字段名到值的映射）。
# 这样闸门只管「哪些行能写」，字段拼装交给 builder，两类逻辑互不干扰。
import argparse
import json
import subprocess
import sys
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VERIFY = os.path.join(SCRIPT_DIR, "verify_sheet_rows.py")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", required=True)
    parser.add_argument("--rows", required=True)
    parser.add_argument("--docid", required=True)
    parser.add_argument("--sheet-title", required=True)
    parser.add_argument("--record-builder", required=True,
                        help="记录构造脚本：python 模块，需提供 build(row: dict) -> dict 函数")
    parser.add_argument("--dry-run", action="store_true",
                        help="只跑闸门校验并打印将写入的 values，不实际写表")
    args = parser.parse_args()

    # ── 第一步：闸门校验，不过就地退出 ──
    rc = subprocess.run(
        [sys.executable, VERIFY, "--submission", args.submission, "--rows", args.rows]
    ).returncode
    if rc != 0:
        print("写表中止：闸门未通过", file=sys.stderr)
        sys.exit(1)

    with open(args.rows, encoding="utf-8") as f:
        rows = json.load(f)

    # ── 第二步：加载 builder，逐行构造 values ──
    sys.path.insert(0, os.path.dirname(os.path.abspath(args.record_builder)))
    builder_name = os.path.splitext(os.path.basename(args.record_builder))[0]
    builder = __import__(builder_name)
    records = [{"values": builder.build(row)} for row in rows]

    payload = json.dumps(records, ensure_ascii=False)
    if args.dry_run:
        print("dry-run 模式，不写表。将写入内容预览：")
        print(json.dumps(records, ensure_ascii=False, indent=1)[:3000])
        return

    # ── 第三步：执行写表 ──
    # wecom-cli 成功时 stdout 是包装过的提示信息，真响应经 -o 落文件最稳；
    # -o 目标文件已存在时 CLI 直接报错（os error 17），所以每次用独立临时目录
    resp_path = os.path.join(os.path.normpath(os.path.join(os.environ.get("TMPDIR", "/tmp"),
                                                           os.urandom(8).hex())), "resp.json")
    os.makedirs(os.path.dirname(resp_path), exist_ok=True)
    proc = subprocess.run(
        ["wecom-cli", "smartsheet", "records", "add",
         "--docid", args.docid,
         "--sheet-title", args.sheet_title,
         "--records", payload,
         "-o", resp_path],
        capture_output=True, text=True, timeout=120,
    )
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
    ids = [r.get("record_id") for r in resp.get("records", [])]
    print(f"写表成功：{len(ids)} 行")
    print(json.dumps(ids, ensure_ascii=False))


if __name__ == "__main__":
    main()
