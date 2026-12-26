"""Comment-only review records with atomic JSON persistence."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Optional

# Stable keys in work files. Both the editor and the PDF use these RGB values.
COLORS = {
    "yellow": ("黄", "#FFE633"),
    "orange": ("オレンジ", "#FF973C"),
    "pink": ("ピンク", "#FF709D"),
    "purple": ("紫", "#AF8AFF"),
    "blue": ("青", "#54ABFF"),
    "green": ("緑", "#37D6A0"),
}
DEFAULT_COLOR = "yellow"


@dataclass
class TextSelection:
    """Page-local rectangles in displayed PDF points, independent of GUI zoom."""
    text: str
    rects: list[tuple[float, float, float, float]]


@dataclass
class CommentPin:
    id: str
    page: int
    pdf_x: float
    pdf_y: float
    text: str
    selection: TextSelection | None = None
    color: str = DEFAULT_COLOR

    @property
    def rgb(self) -> tuple[int, int, int]:
        value = COLORS[self.color][1]
        return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)

    @property
    def reading_position(self) -> tuple[float, float]:
        # Margin numbers should sort with the first highlighted character.
        if self.selection:
            x0, y0, _, y1 = self.selection.rects[0]
            return x0, (y0 + y1) / 2
        return self.pdf_x, self.pdf_y


@dataclass
class ReviewRecord:
    target_id: str
    target_name: str
    pdf_relpath: str
    pdf_mtime: float = 0.0
    comments: list[CommentPin] = field(default_factory=list)
    updated_at: str = ""
    issued_at: str = ""


def new_comment_pin(page: int, pdf_x: float, pdf_y: float, text: str,
                    selection: TextSelection | None = None, color: str = DEFAULT_COLOR) -> CommentPin:
    return CommentPin(uuid.uuid4().hex, page, pdf_x, pdf_y, text, selection, color)


SAME_LINE_TOLERANCE_PT = 14.0


def sorted_pins(pins: list[CommentPin],
                tolerance: float = SAME_LINE_TOLERANCE_PT) -> list[CommentPin]:
    """Sort pins in reading order: page, top-to-bottom, then left-to-right per line."""
    out: list[CommentPin] = []
    for page in sorted({pin.page for pin in pins}):
        band: list[CommentPin] = []
        band_top = 0.0
        on_page = (pin for pin in pins if pin.page == page)
        for pin in sorted(on_page, key=lambda p: p.reading_position[1]):
            y = pin.reading_position[1]
            if band and y - band_top > tolerance:
                out.extend(sorted(band, key=lambda p: p.reading_position[0]))
                band = []
            if not band:
                band_top = y
            band.append(pin)
        out.extend(sorted(band, key=lambda p: p.reading_position[0]))
    return out


def decode_record(data: dict) -> ReviewRecord:
    comments = []
    for comment in data.get("comments", []):
        comment = dict(comment)
        if comment.get("color", DEFAULT_COLOR) not in COLORS:
            raise ValueError("未対応のコメント色です。")
        # Old point comments have no selection field. JSON arrays need tuples
        # again for the same in-memory representation as a fresh selection.
        selection = comment.get("selection")
        if selection and selection.get("rects"):
            comment["selection"] = TextSelection(
                selection["text"], [tuple(rect) for rect in selection["rects"]])
        else:
            comment.pop("selection", None)
        comments.append(CommentPin(**comment))
    known = {field.name for field in dataclasses.fields(ReviewRecord)}
    values = {key: value for key, value in data.items() if key in known and key != "comments"}
    values["comments"] = comments
    return ReviewRecord(**values)


def load_record(path: str) -> Optional[ReviewRecord]:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as handle:
        return decode_record(json.load(handle))


def _write_atomic(path: str, record: ReviewRecord) -> None:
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
