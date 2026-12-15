#!/usr/bin/env python3
import argparse
import json
from datetime import date
from pathlib import Path


KEYWORDS = [
    # 短信类
    "短信", "短消息", "闪信", "异网", "阅信", "验证码",
    # 物联网类
    "物联网卡", "物联网通信", "物联卡", "车联网卡",
    # 话费类
    "话费", "通讯费用", "通讯费",
    # 语音类
    "语音线路", "语音能力",
]


def load_records(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = json.loads(text)
    return data if isinstance(data, list) else data.get("records", [])


def searchable_text(record: dict) -> str:
    """Match list-visible text only; never consume detail-page content."""
    return "\n".join(str(record.get(key, "")) for key in ("title", "list_excerpt"))


def filter_by_date_window(records: list[dict], date_from: str, date_to: str) -> tuple[list[dict], list[dict], int]:
    """Keep only dated records inside the inclusive Connector window."""
    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    if start > end:
        raise ValueError("date_from must not be after date_to")
    eligible: list[dict] = []
    unverified: list[dict] = []
    outside = 0
    for record in records:
        raw = str(record.get("publish_date", "") or "").strip()
        try:
            published = date.fromisoformat(raw[:10]) if raw else None
        except ValueError:
            published = None
        if published is None:
            unverified.append(record)
        elif start <= published <= end:
            eligible.append(record)
        else:
            outside += 1
    return eligible, unverified, outside


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path, help="JSON/JSONL list records with title and optional list_excerpt")
    parser.add_argument("--date-from", required=True)
    parser.add_argument("--date-to", required=True)
    args = parser.parse_args()
    records = load_records(args.input)
    eligible, date_unverified, outside_window = filter_by_date_window(records, args.date_from, args.date_to)
    # 命中词按记录回填：让下游 builder 能写出「标题命中关键词：××」与业务线归属
    keyword_by_index: dict[int, list[str]] = {}
    ledger = []
    for keyword in KEYWORDS:
        hits = [index for index, record in enumerate(eligible) if keyword.casefold() in searchable_text(record).casefold()]
        ledger.append({"keyword": keyword, "status": "已执行", "hit_count": len(hits), "record_indexes": hits})
        for index in hits:
            keyword_by_index.setdefault(index, []).append(keyword)
    enriched = []
    for index, record in enumerate(eligible):
        item = dict(record)
        item["matched_keywords"] = keyword_by_index.get(index, [])
        enriched.append(item)
    print(json.dumps({
        "record_count": len(records), "eligible_record_count": len(eligible),
        "excluded_out_of_window": outside_window, "date_unverified": len(date_unverified),
        "raw_records": records,
        "date_unverified_records": date_unverified,
        "eligible_records": enriched,
        "candidate_row_ids": [str(r.get("row_id") or r.get("id")) for r in eligible if r.get("row_id") or r.get("id")],
        "expected": len(KEYWORDS), "executed": len(KEYWORDS), "missing": 0,
        "completion_rate": 1.0, "matched_fields": ["title", "list_excerpt"], "ledger": ledger,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
