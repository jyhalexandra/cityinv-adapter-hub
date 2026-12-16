# -*- coding: utf-8 -*-
# 记录构造器：把闸门放行的记录映射为「抓取线索」主表的 values。
# 对齐表内既有记录格式：text 用 [{text,type}]，url 用 [{text,link,type}]，
# date_time 用 "YYYY-MM-DD HH:mm:ss"，单选字段须带服务端返回的选项 id。
#
# v5.0 评分：列表层信息有限，按 scoring-v5.md 的「缺失数据用默认值」口径，
# 42 个必填列全部落值，禁留空列。详情字段列表层拿不到的一律「未公布」；
# 评分按列表层可得信息给保守分，后续详情核验/人工初审不回改本表（走审核链路）。

# 业务线归属选项（服务端 ID，来自主表既有记录）
BIZ_LINE = {
    "短信": {"id": "oHIpCP", "text": "短信", "style": 17},
    "语音": {"id": "oUWYiE", "text": "语音", "style": 13},
    "物联网": {"id": "oRJSYE", "text": "物联网", "style": 19},
    "充值": {"id": "o8Ytq4", "text": "充值", "style": 11},
    "号卡": {"id": "o0wNpB", "text": "号卡", "style": 14},
    "算力": {"id": "onJnx2", "text": "算力", "style": 18},
}
IMPORT_AI = {"id": "oXqYga", "text": "AI来源搜索", "style": 15}
STATUS_PENDING = {"id": "oRHnGh", "text": "待评估", "style": 11}
GET_WAIT = {"id": "oJR7mR", "text": "待确认"}
BID_WAIT = {"id": "oMRIbH", "text": "待确认"}

# 15 词 → 业务线归属的分组口径（与 match_keywords.py 的 KEYWORDS 一致）
KEYWORD_GROUPS = {
    "短信": {"短信", "短消息", "闪信", "异网", "阅信", "验证码"},
    "语音": {"语音线路", "语音能力"},
    "物联网": {"物联网卡", "物联网通信", "物联卡", "车联网卡"},
    "充值": {"话费", "通讯费用", "通讯费"},
}


def pick_biz_line(keywords):
    """按命中关键词判定业务线归属单选。"""
    kw = set(keywords or [])
    for line, group in KEYWORD_GROUPS.items():
        if kw & group:
            return BIZ_LINE[line]
    return None


def _text(value):
    return [{"text": str(value if value is not None else ""), "type": "text"}]


def _first(row, keys):
    """按优先级取第一个非空字段值。"""
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return ""


def score_v5_lite(row):
    """列表层保守评分（v5.0 十四项口径，缺失按规则默认值）。

    返回 (分项 dict, 总分, 等级, 谨慎原因文本)。
    列表层可得：标题、公告类型、截止时间、地区、来源；缺：正文细节、预算、保证金、资质。
    """
    import datetime
    keywords = row.get("matched_keywords") or []
    kw = set(keywords)
    title = str(row.get("title", "") or "")

    # A 公告完整度：列表层必填字段缺预算/采购人/代理机构等 → 缺3+ = 4；
    # 有截止时间算缺 2 项 = 7
    has_deadline = bool(_first(row, ["deadline", "end_time", "bid_opening_time"]))
    a1 = 7 if has_deadline else 4
    # A2 列表仅名称 = 2
    a2 = 2
    # A3 运营商/官方平台一手 URL = 4；适配器来源均是一手站点
    a3 = 4

    # B1 采购方式：从标题/类型推断，公开招标=12，询比=8，其余保守 6
    doc_type = str(_first(row, ["doc_type", "notice_type", "purchase_method", "project_type"]) or "")
    if "公开招标" in title or "公开招标" in doc_type:
        b1 = 12
    elif "询比" in title or "询价" in title or "询比" in doc_type:
        b1 = 8
    elif "竞价" in title:
        b1 = 7
    elif "磋商" in title or "谈判" in title:
        b1 = 4
    else:
        b1 = 6
    # B2 时间窗口：无截止时间按保守 2（须详情核实），有截止按剩余天数
    b2 = 2
    caution = []
    if has_deadline:
        dl = str(_first(row, ["deadline", "end_time", "bid_opening_time"]))
        try:
            dt = datetime.datetime.strptime(dl[:16], "%Y-%m-%d %H:%M")
            remain = (dt - datetime.datetime.now()).days
            b2 = 10 if remain >= 15 else 8 if remain >= 7 else 5 if remain >= 3 else 2
        except ValueError:
            b2 = 2
            caution.append("谨慎-截止时间格式待复核")
    else:
        caution.append("谨慎-投标截止未公布")
    # B3 资质列表未列 = 2；标题含「增值电信/许可证」提到行业许可 = 3
    b3 = 3 if ("许可证" in title or "资质" in title) else 2
    # B4 保证金列表未披露 = 1（或有履约风险保守）
    b4 = 1
    # C1 预算未公布 = 4
    c1 = 4
    # C2 行业：短信/语音/物联网关键词 → 信息技术/通信 8；话费充值 → 电信增值 7
    if kw & {"话费", "通讯费用", "通讯费"}:
        c2 = 7
    else:
        c2 = 8
    # C3 期限不确定 = 4
    c3 = 4
    # D1 默认 5；D2 无可比 3；D3 无失信默认 4；D4 默认 3
    d1, d2, d3, d4 = 5, 3, 4, 3

    parts = {"A1完整度": a1, "A2技术": a2, "A3来源": a3,
             "B1方式": b1, "B2时间": b2, "B3资质": b3, "B4保证金": b4,
             "C1预算": c1, "C2行业": c2, "C3期限": c3,
             "D1供应": d1, "D2价格": d2, "D3信用": d3, "D4频率": d4}
    total = sum(parts.values())
    grade = "A" if total >= 75 else "B" if total >= 55 else "C" if total >= 35 else "D"
    return parts, total, grade, "；".join(caution)


def build(row):
    keywords = row.get("matched_keywords") or []
    reason = f"标题命中关键词：{'、'.join(keywords)}" if keywords else ""

    # 摘要：公告类型 / 公告编号 / 投标截止 / 预算 / 采购单位，有则拼入
    parts = []
    doc_type = _first(row, ["doc_type", "notice_type", "project_type", "purchase_method", "category"])
    if doc_type:
        parts.append(f"公告类型：{doc_type}")
    if row.get("record_key"):
        parts.append(f"公告编号：{row['record_key']}")
    if row.get("deadline") or row.get("end_time") or row.get("bid_opening_time"):
        parts.append(f"投标截止：{_first(row, ['deadline', 'end_time', 'bid_opening_time'])}")
    if row.get("budget_price"):
        parts.append(f"预算：{row['budget_price']}")
    buyer = _first(row, ["purchase_com", "purchase_name", "company", "purchaseCom"])
    if buyer:
        parts.append(f"采购单位：{buyer}")
    if row.get("project_name") and row.get("project_name") != row.get("title"):
        parts.append(f"项目名称：{row['project_name']}")

    values = {
        "线索标题": _text(row.get("title", "")),
        "线索类型": _text(doc_type or "招标公告"),
        "来源网站": _text(row.get("source_site", "")),
        "地区": _text(row.get("region") or "全国（未细分）"),
        "发布时间": _text(row.get("publish_date", "")),
        "线索抓取时间": row.get("fetch_time", ""),
        "最后更新时间": row.get("fetch_time", ""),
        "抓取解析方式": _text(row.get("parse_method") or "网站适配器自动抓取"),
        "匹配原因": _text(reason),
        "摘要": _text("；".join(parts)),
        "线索导入方式": [IMPORT_AI],
        "初审状态": [STATUS_PENDING],
    }

    biz = pick_biz_line(keywords)
    if biz:
        values["业务线归属"] = [biz]

    deadline = _first(row, ["deadline", "end_time", "bid_opening_time"])
    values["投标截止时间"] = _text(deadline or "未公布")

    if row.get("detail_url"):
        values["原文链接"] = [{
            "text": f"{row.get('source_site', '')}公告列表",
            "link": row["detail_url"],
            "type": "url",
        }]

    # ── v5.0 列表层保守评分 + 缺失字段「未公布」占位，42 列全落值 ──
    _parts, total, grade, caution_txt = score_v5_lite(row)
    # 详情改判准入（R2 单一来源正文注明面向外部 / R3 正文含增值电信或字）：
    # 评分补偿 B3 资质项（正文已核实资质口径），分析里写明改判缘由
    enrich_note = str(row.get("enrich_note") or "")
    if enrich_note:
        _parts["B3资质"] = 5
        total = sum(_parts.values())
        grade = "A" if total >= 75 else "B" if total >= 55 else "C" if total >= 35 else "D"
    values.update({
        "采购人招标人": _text(_first(row, ["purchase_com", "purchase_name", "company", "purchaseCom",
                                          "buyer"]) or "未公布"),
        "代理机构": _text(_first(row, ["agent"]) or "未公布"),
        "预算金额万元": _text(_first(row, ["budget_price", "budget"]) or "未公布"),
        "报名/文件获取截止时间": _text(row.get("get_deadline") or "未公布"),
        "招标文件获取方式": [GET_WAIT],
        "投标方式": [BID_WAIT],
        "商机评分": total,
        "评分等级": grade,
        "谨慎原因": _text(caution_txt or "列表层信息有限，评分保守，详情核验后复核"),
        "AI审核原因分析": _text(
            (f"详情改判准入：{enrich_note}。" if enrich_note else "")
            + f"列表层写入口径：标题命中关键词 {('、'.join(keywords)) or '无'}，"
            f"来源 {row.get('source_site', '')}（适配器一手抓取）。"
            f"十四项按列表层保守评分合计 {total} 分（{grade} 档），"
            "预算/代理机构/保证金/资质等详情字段列表层未披露的按「未公布」占位；"
            "待详情核验与人工初审后在此复核修订。"),
        "标题标准化": _text("".join(str(row.get("title", "") or "").split())),
        "去重ID": _text(f"{row.get('record_key', '')}||"),
        **_parts,
    })
    return values
