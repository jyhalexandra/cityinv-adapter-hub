# -*- coding: utf-8 -*-
# 公用日期工具：各站列表返回的发布时间格式不一，统一从这走。
# 提炼自 fetch_carriers_v2.py / fetch_cfcpn.py 里逐站重复的 parse_date。
from datetime import datetime


def parse_date(text):
    """把 '2026-12-13 18:23:01' / '2026-12-13' / '2026/12/13' 解析成 date；
    解析不出返回 None，调用方按无日期记录处理。"""
    if not text:
        return None
    s = str(text).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[: len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def in_window(d, date_from, date_to):
    """d 是否落在 [date_from, date_to] 闭区间内；d 为 None 视为不在窗口。"""
    return bool(d and date_from <= d <= date_to)
