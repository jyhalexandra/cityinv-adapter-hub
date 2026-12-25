# -*- coding: utf-8 -*-
# 规则初审引擎（v1.0，2026-11-13 用户定稿口径）
# 位置：关键词命中之后、写表之前。二态分流，无待复核：
#   准入（PASS）        → 走 smart_sheet_write.py 写「抓取线索」主表
#   剔除（CULL）        → 走 cull_sheet_write.py 写「AI剔除线索」表
#
# 用户定稿规则（全部代码化，不依赖人工复核）：
#   R1 公示/结果类：标题含 中选候选人公示/中标候选人/成交公告/失败公告/终止公告 等 → 剔除
#      2026-12-18 用户拍板：标题同时命中正向主营词时改判准入（业务优先口径）——
#      终止/变更公告标的若是主营业务，仍进主表照常评分，作为跟进该采购人同类采购的线索
#   R2 单一来源/院内采购：标题含 单一来源/直接采购/定向采购/院内采购/内部采购/职工/员工 → 默认剔除
#      （如正文注明面向外部供应商，可改判准入——本引擎只看标题，按剔除处理）
#   R3 资质硬门槛：标题含 基础电信业务经营许可证 且无「或具备增值电信业务经营许可证」类或字选项 → 剔除
#      标题含「增值电信业务经营许可证」→ 准入（公司具备的资质）
#   R4 主营业务判定（二态）：
#      命中正向词（短信平台/通道/代理/发送、语音外呼/线路、物联网卡/连接、话费充值、
#      充值卡、token、算力 等）→ 准入（正向信号不许误剔，含与排除词同时命中的情况）
#      未命中正向词、命中排除词（系统集成/维保、软件开发/研发、硬件设备）→ 剔除
#      正向词、排除词都未命中 → 剔除（默认不相关：命中了15词却看不出主营信号，按无关处理）
#   R5 历史中标核查（预算≥30万搜采购人历史中标）——2026-11-13 用户决定不写入本引擎。
#
# 用法：
#   python3 screen_rule_engine.py --input <关键词命中后的记录JSON路径> --output <分流结果JSON路径>
# 输入记录格式（数组，每项至少含 title）：
#   [{"title": "...", "detail_url": "...", ...}, ...]
# 输出格式：
#   {"pass": [...原记录+rule_tag...], "cull": [...原记录+rule_tag+cull_reason...],
#    "summary": {"total": N, "pass": n1, "cull": n2}}
import argparse
import json
import re
import sys

# ── R1 结果公示类特征词 ──
# 2026-12-25 口径拆分（用户拍板：主表只留正在招采窗口的线索）：
#   RESULT_WORDS 定标结果类（已定标，采购窗口已关闭）→ 一票剔除，无改判，
#     只经 subsheet_route 抄送「结果公告」表留档跟进；
#   RESULT_ANNOUNCE_WORDS = 定标结果类 + 终止类（原 R1 词表全量，子表分流
#     与兼容引用继续用全量词表）。
RESULT_WORDS = [
    "中选候选人公示", "中标候选人公示", "中标结果公告", "中选结果公告",
    "成交公告", "成交结果", "结果公示", "评审结果公示",
    "成交公示", "中标公告",
    "中标（成交）结果公告",
]
# 终止/流标类：12-18 口径保留（标题同中正向主营词时改判准入——采购人
# 有此类采购习惯，作为跟进同类新采购的线索）
TERMINATE_WORDS = [
    "失败公告", "废标公告", "终止公告", "流标公告",
    "流标公示", "废标公示", "终止公示",
]
RESULT_ANNOUNCE_WORDS = RESULT_WORDS + TERMINATE_WORDS

# ── R2 单一来源/院内采购特征词 ──
SOLE_SOURCE_WORDS = [
    "单一来源", "直接采购", "定向采购", "院内采购", "内部采购",
    "职工", "员工",
]

# ── R3 资质词 ──
LICENSE_HARD = "基础电信业务经营许可证"
LICENSE_SOFT_ALT = re.compile(r"或.{0,6}具备.{0,4}《?增值电信业务经营许可证》?|增值电信业务经营许可证")

# ── R4 正向词（主营信号，命中即准入）──
# 口径=用户主营六线+token/算力的具体业务形态；不含「短信/语音/物联网」裸词
# （裸词只是 15 词命中关键词，不代表主营形态；「语音系统整合」这类裸词标题须靠排除词拦）
POSITIVE_WORDS = [
    # 短信
    "短信平台", "短信通道", "短信代理", "短信发送", "短信群发", "短信服务",
    "短信代发",   # 2026-12-17 用户拍板补录（贵州住房公积金短信代发判例，同义于短信发送）
    "短信网关",   # 2026-12-18 用户拍板补录（电信上海智云短信网关判例：通道接入形态，同义于短信通道）
    # 语音
    "语音外呼", "语音线路", "语音通知", "语音能力", "语音客服", "外呼线路",
    # 物联网
    "物联网卡", "物联卡", "物联网连接", "车联网卡", "物联网接入",
    # 充值/权益
    "话费充值", "充值卡", "虚拟权益", "充值服务", "话费代收",
    # token/算力
    "token", "算力",
]

# ── R4 排除词（2026-11-13 用户定稿：系统集成/维保、软件开发/研发、硬件设备）──
# 变体收录原则：与用户口径同义的行业惯用写法（系统整合≈系统集成、系统研发/系统开发≈软件研发、
# 设备采购/购置/供货≈硬件设备）；仅在无正向词命中时生效
EXCLUDE_WORDS = [
    # 系统集成/维保
    "系统集成", "系统整合", "系统对接", "维保", "驻场",
    # 软件开发/研发
    "软件开发", "软件研发", "系统研发", "系统开发", "平台研发", "系统建设",
    # 硬件设备
    "硬件设备", "设备采购", "设备购置", "设备供货", "设备租赁",
]


def match_words(text, words):
    """返回在文本中命中的词列表。token 等英文词不区分大小写。"""
    low = text.lower()
    return [w for w in words if (w.lower() in low if w.isascii() else w in text)]


def screen_one(record):
    """单条记录判定。返回 (结论, 规则标签, 剔除原因)。
    结论：'PASS' 准入 / 'CULL' 剔除。"""
    title = str(record.get("title", "") or "")

    # R1 结果公示类（一票剔除，优先级最高）
    # 2026-12-25 口径（用户拍板）：主表只留正在招采窗口的线索。
    #   定标结果类（候选人公示/结果公示/成交/中标…）→ 一票剔除，不再改判，
    #     由 subsheet_route 抄送「结果公告」表留档；
    #     doc_type 结构化标注「采购结果/候选人公示/中标结果」同样命中。
    #   终止/流标类 → 维持 2026-12-18 口径：标题同中正向主营词时改判准入
    #     （柳州车站物联网卡终止公告判例：采购人有此类采购习惯，跟进同类新采购）。
    pos_first = match_words(title, POSITIVE_WORDS)
    doc_type = str(record.get("doc_type", "") or "")
    if match_words(doc_type, RESULT_WORDS) or "采购结果" in doc_type:
        return "CULL", "R1", (f"R1定标结果类：公告类型「{doc_type}」为已定标结果，"
                              "采购窗口已关闭，不可行动；已由子表分流抄送结果公告表留档。")
    hits = match_words(title, RESULT_WORDS)
    if hits:
        return "CULL", "R1", (f"R1定标结果类：标题含「{hits[0]}」，采购已定标，"
                              "窗口已关闭，不可行动；已由子表分流抄送结果公告表留档。")
    hits = match_words(title, TERMINATE_WORDS)
    if hits:
        if pos_first:
            return "PASS", "R1", (f"R1业务优先改判：标题含「{hits[0]}」但同时命中正向主营词"
                                  f"「{pos_first[0]}」，标的即主营业务，准入跟进同类新采购。")
        return "CULL", "R1", f"R1终止流标类：标题含「{hits[0]}」，采购已终止或流标，无报名/投标入口，不可行动。"
    # 失败公告（终止类变体）与流标同级处理：标题同中正向词改判准入（12-23 软研院
    # 判例路径保留——该类公告进主表的同时由 subsheet_route 路由进通知表流标类）
    if "失败" in title and pos_first:
        return "PASS", "R1", (f"R1业务优先改判：标题含「失败」但同时命中正向主营词"
                              f"「{pos_first[0]}」，标的即主营业务，准入跟进同类新采购。")

    # R2 单一来源/院内采购
    hits = match_words(title, SOLE_SOURCE_WORDS)
    if hits:
        return "CULL", "R2", (f"R2单一来源/院内采购：标题含「{hits[0]}」，默认非面向外部供应商的公开采购；"
                           "如正文注明面向外部供应商可申请改判。")

    # R3 资质硬门槛
    if LICENSE_HARD in title:
        if LICENSE_SOFT_ALT.search(title):
            return "PASS", "R3", ""  # 有增值电信或字选项，可准入
        return "CULL", "R3", ("R3资质硬门槛：要求《基础电信业务经营许可证》，公司不具备该资质（仅持SP证），"
                          "且标题未见「或具备增值电信业务经营许可证」类或字选项，直接弃标。")

    # R4 主营业务二态判定
    # 2026-12-25 口径：R1 定标结果类已一票剔；终止/流标类仅标题同中正向词时
    # 改判准入。走到这里说明标题无任何结果类词，正向词命中即正常准入
    pos = match_words(title, POSITIVE_WORDS)
    if pos:
        return "PASS", "R4", ""  # 正向信号即准入，即使同时命中排除词
    neg = match_words(title, EXCLUDE_WORDS)
    if neg:
        return "CULL", "R4", (f"R4非主营采购本体：标题命中排除词「{neg[0]}」构成主要标的，"
                          f"且无短信/语音/物联网/充值/号卡/算力正向信号，与主营业务无交集。")
    # 都不命中：命中了15词却无任何主营信号，默认不相关
    return "CULL", "R4", "R4无主营信号：标题未命中任何正向业务词，判定与主营业务无关。"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="关键词命中后的记录 JSON 路径")
    parser.add_argument("--output", required=True, help="分流结果 JSON 输出路径")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        records = json.load(f)
    if not isinstance(records, list):
        print("输入必须是记录数组", file=sys.stderr)
        sys.exit(1)

    passed, culled = [], []
    for record in records:
        verdict, rule_tag, reason = screen_one(record)
        item = dict(record)
        item["rule_tag"] = rule_tag
        if verdict == "PASS":
            passed.append(item)
        else:
            item["cull_reason"] = reason
            culled.append(item)

    result = {
        "pass": passed,
        "cull": culled,
        "summary": {"total": len(records), "pass": len(passed), "cull": len(culled)},
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"规则初审完成：共 {len(records)} 条 → 准入 {len(passed)} 条，剔除 {len(culled)} 条")
    for c in culled:
        print(f"  [剔除/{c['rule_tag']}] {str(c.get('title',''))[:50]}")


if __name__ == "__main__":
    main()
