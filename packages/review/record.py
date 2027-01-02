"""Comment data and validation shared by .rps work files and recovery snapshots."""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from packages.review.errors import UserError
from packages.review.textstyle import has_markup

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

    def validate_lines(self) -> None:
        # PageText.select emits one non-empty line per rectangle, even
        # when different text layers occupy exactly the same coordinates.
        if (not isinstance(self.text, str) or not self.rects
                or self.text.count("\n") + 1 != len(self.rects)
                or any(not line.strip() for line in self.text.split("\n"))):
            raise UserError("選択文字列の行と範囲が一致しません。元の作業ファイルを保管してください。")


@dataclass
class CommentPin:
    id: str
    page: int
    pdf_x: float
    pdf_y: float
    text: str
    selection: TextSelection | None = None
    color: str = DEFAULT_COLOR
    # Preserve the wall time at the author's location, even on another PC.
    # Missing means unknown (older work files) or not yet confirmed.
    created_at: datetime | None = None
    # Old examples of LaTeX instructions must stay literal after an upgrade.
    formatted: bool = True

    def creation_label(self, *, short: bool = False) -> str:
        if self.created_at is None:
            return ""
        return self.created_at.strftime("%m/%d %H:%M" if short else "%Y/%m/%d %H:%M")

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
    # Preserve format 1 metadata on round trips. It never controls publication.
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
    # Group once. Long manuscripts used to scan every comment again for
    # each page on every edit, even though ordering is local to each page.
    by_page: dict[int, list[CommentPin]] = {}
    for pin in pins:
        by_page.setdefault(pin.page, []).append(pin)
    for page in sorted(by_page):
        band: list[CommentPin] = []
        band_top = 0.0
        for pin in sorted(by_page[page], key=lambda p: p.reading_position[1]):
            y = pin.reading_position[1]
            if band and y - band_top > tolerance:
                out.extend(sorted(band, key=lambda p: p.reading_position[0]))
                band = []
            if not band:
                band_top = y
            band.append(pin)
        out.extend(sorted(band, key=lambda p: p.reading_position[0]))
    return out


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise UserError("記録に同じ項目が重複しています。元のファイルを保管してください。")
        result[key] = value
    return result


def load_json(source: bytes) -> dict:
    data = json.loads(source, object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise UserError("記録の形式が不正です。元のファイルを保管してください。")
    return data


def _number(value) -> bool:
    # bool is an int in Python. Neither booleans nor non-finite values
    # describe positions, even when they happen to compare inside the page.
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def encode_record(record: ReviewRecord) -> dict:
    """Keep version 1 pin dictionaries readable by older, strict constructors."""
    raw = dataclasses.asdict(record)
    times = {}
    styles = {}
    for pin in raw["comments"]:
        formatted = pin.pop("formatted")
        if formatted and has_markup(pin["text"]):
            styles[pin["id"]] = True
        stamp = pin.pop("created_at")
        if stamp is not None:
            times[pin["id"]] = stamp.isoformat(timespec="seconds")
    data = {"record": raw}
    if styles:
        data["comment_styles"] = styles
    if times:
        data["comment_created_at"] = times
    return data


def _creation_time(value: object) -> datetime | None:
    # Treat optional, malformed metadata like an absent date. Never infer
    # a creation time from a save date, file timestamp or the current clock.
    if isinstance(value, str) and len(value) == 25 and value.isascii():
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None and stamp.isoformat(timespec="seconds") == value:
                return stamp
        except ValueError:
            pass
    return None


def _parse_pin(raw: dict) -> CommentPin:
    if not isinstance(raw, dict):
        raise UserError("コメントの形式が不正です。")
    comment = raw.copy()
    # Metadata is read exclusively from the ID maps, never arbitrary pin text.
    if comment.get("created_at") is not None:
        raise UserError("コメントの作成日時の記録場所が不正です。")

    # Only the external ID map can opt a saved example into styling.
    comment.pop("formatted", None)
    # Legacy point comments omit selection. A damaged range must never
    # silently turn into a point when the user saves the file again.
    selection = comment.get("selection")
    if selection is not None:
        if (not isinstance(selection, dict) or not isinstance(selection.get("text"), str)
                or not selection["text"] or not isinstance(selection.get("rects"), list)
                or not selection["rects"]):
            raise UserError("選択した文字列または範囲の記録が不正です。")
        rects = []
        for rect in selection["rects"]:
            if (not isinstance(rect, (list, tuple)) or len(rect) != 4
                    or not all(_number(x) for x in rect)
                    or rect[0] >= rect[2] or rect[1] >= rect[3]):
                raise UserError("選択範囲の座標が不正です。")
            rects.append(tuple(rect))
        parsed = TextSelection(selection["text"], rects)
        parsed.validate_lines()
        comment["selection"] = parsed
    try:
        pin = CommentPin(**comment)
    except TypeError as exc:
        raise UserError("コメントの項目に不足または未対応の項目があります。") from exc
    return pin


def validate_comments(comments: list[CommentPin]) -> None:
    """Apply the same identity and value checks before any ID-keyed mapping."""
    seen = set()
    for pin in comments:
        if (not isinstance(pin.id, str) or not pin.id.strip() or not isinstance(pin.text, str)
                or type(pin.page) is not int or pin.page < 0
                or not _number(pin.pdf_x) or not _number(pin.pdf_y)):
            raise UserError("コメントの番号、本文、ページまたは座標が不正です。")
        if pin.id in seen:
            raise UserError("コメントの識別子が重複しています。元のファイルを保管してください。")
        seen.add(pin.id)
        if not isinstance(pin.color, str) or pin.color not in COLORS:
            raise UserError("未対応のコメント色です。")


def decode_record(data: dict, *, created_at: object = None, styles: object = None) -> ReviewRecord:
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise UserError("コメント一覧が欠落しているか形式が不正です。元のファイルを保管してください。")
    if (not all(isinstance(data.get(key), str) for key in ("target_id", "target_name", "pdf_relpath"))
            or not all(isinstance(data.get(key, ""), str) for key in ("updated_at", "issued_at"))
            or not _number(data.get("pdf_mtime", 0))):
        raise UserError("原稿情報の記録が不正です。")
    comments = [_parse_pin(item) for item in data["comments"]]
    validate_comments(comments)
    for pin in comments:
        pin.formatted = (not has_markup(pin.text)
                         or isinstance(styles, dict) and styles.get(pin.id) is True)
    if isinstance(created_at, dict):
        for pin in comments:
            pin.created_at = _creation_time(created_at.get(pin.id))
    known = {field.name for field in dataclasses.fields(ReviewRecord)}
    values = {key: value for key, value in data.items() if key in known and key != "comments"}
    return ReviewRecord(**values, comments=comments)
