# -*- coding: utf-8 -*-
# 记录构造器：把闸门放行的记录映射为「抓取线索」主表的 values。
# 对齐表内既有记录格式：text 用 [{text,type}]，url 用 [{text,link,type}]，
# date_time 用 "YYYY-MM-DD HH:mm:ss"，单选字段须带服务端返回的选项 id。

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
    if deadline:
        values["投标截止时间"] = _text(deadline)

    if row.get("detail_url"):
        values["原文链接"] = [{
            "text": f"{row.get('source_site', '')}公告列表",
            "link": row["detail_url"],
            "type": "url",
        }]
    return values
