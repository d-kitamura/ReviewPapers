"""Compatibility only. The single-document GUI saves .rps through Project."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from packages.review.record import ReviewRecord


def _write_atomic(path: str, record: ReviewRecord) -> None:
    from packages.review.record import DEFAULT_COLOR

    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    data = dataclasses.asdict(record)
    # Keep point-only records readable by versions predating text selection.
    for comment in data["comments"]:
        if comment["color"] == DEFAULT_COLOR:
            del comment["color"]
        if comment["selection"] is None:
            del comment["selection"]
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def save_record(path: str, record: ReviewRecord) -> None:
    record.updated_at = dt.datetime.now().isoformat(timespec="seconds")
    _write_atomic(path, record)


def mark_issued(path: str, record: ReviewRecord) -> None:
    record.issued_at = dt.datetime.now().isoformat(timespec="seconds")
    _write_atomic(path, record)


def issued_status(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        issued_at = data.get("issued_at", "")
        return "" if issued_at and issued_at >= data.get("updated_at", "") else "unissued"
    except Exception:
        return "unissued"
