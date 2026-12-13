# -*- coding: utf-8 -*-
# 记录构造示例：把闸门放行的记录 dict 映射为「抓取线索」子表的 values。
# 字段名与既有子表 44 列对齐；url 型列用 [{text, link}]，date_time 列用 "YYYY-MM-DD HH:mm:ss"。


def build(row):
    """row 至少含 title；可选 detail_url、publish_date、source_site、region、summary。"""
    values = {
        "线索标题": [{"text": row.get("title", ""), "type": "text"}],
        "来源网站": [{"text": row.get("source_site", ""), "type": "text"}],
        "发布时间": [{"text": row.get("publish_date", ""), "type": "text"}],
        "线索抓取时间": row.get("fetch_time", ""),
        "最后更新时间": row.get("fetch_time", ""),
        "线索类型": [{"text": row.get("lead_type", "招标公告"), "type": "text"}],
        "抓取解析方式": [{"text": row.get("parse_method", ""), "type": "text"}],
        "线索导入方式": [{"text": row.get("import_method", "AI来源搜索"), "type": "text"}],
        "地区": [{"text": row.get("region", "全国（未细分）"), "type": "text"}],
        "匹配原因": [{"text": row.get("match_reason", ""), "type": "text"}],
        "摘要": [{"text": row.get("summary", ""), "type": "text"}],
    }
    if row.get("detail_url"):
        values["原文链接"] = [{
            "text": row.get("link_text", row.get("source_site", "公告原文")),
            "link": row["detail_url"],
            "type": "url",
        }]
    return values
