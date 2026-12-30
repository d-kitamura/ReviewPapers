"""Student-owned progress in the exported PDF, independent of the review file."""

from __future__ import annotations

from pathlib import Path
import re

import fitz

from packages.review.cancellation import ExportCancelled, checkpoint

# Fit in the existing right margin, clear of the comment's link and TeX box.
MARGIN = 36
SIZE = 16
GAP = 5
CENTER = GAP + SIZE / 2
# PDF appearance streams use bottom-left coordinates. Stroke the tick ourselves
# so a missing Zapf Dingbats font cannot make a checked box look empty.
_TICK = b"\nq .01 .31 .32 RG 2 w 1 J 1 j 3 8 m 7 4 l 13 12 l S Q\n"


class UnreadableOutput(ValueError):
    """Do not interpret a failed inspection as an unchecked PDF."""


class AmbiguousChecks(UnreadableOutput):
    """A checked field resembles an altered ReviewPapers progress box."""


def _progress_box(page: fitz.Page, widget: fitz.Widget) -> bool:
    # A manuscript can have an unrelated RP_done_1. Check the accessible
    # name separately, then use our original vector tick or margin placement
    # to recognize boxes rewritten by a viewer. Never trust the name alone.
    name = re.fullmatch(r"RP_done_([1-9][0-9]*)_*", widget.field_name or "")
    label = re.fullmatch(r"コメント([1-9][0-9]*)を修正済みにする", widget.field_label or "")
    if name and label and name[1] == label[1]:
        return True
    kind, ref = page.parent.xref_get_key(widget.xref, "AP/N/Yes")
    original = kind == "xref" and (page.parent.xref_stream(int(ref.split()[0])) or b"").endswith(_TICK)
    rect = widget.rect
    in_margin = (abs(rect.width - SIZE) < 0.5 and abs(rect.height - SIZE) < 0.5
                 and abs(page.rect.width - rect.x0 - (MARGIN - GAP)) < 0.5)
    if (name or label) and (original or in_margin) and not (name and label):
        return True
    # Some editors regenerate appearances and strip both names. The
    # printed progress header over the right-hand column then remains.
    # A crop can also move the margin. A surviving name on a page with
    # our progress header is sufficient to stop, not to claim a count.
    if label or original or (name and in_margin) or ((name or in_margin) and page.search_for("修正済")):
        raise AmbiguousChecks("修正済みの可能性があるチェック欄を識別できませんでした。")
    return False


def checked_count(path: Path) -> int:
    """Count ReviewPapers fields, including disambiguated names from v0.1.11."""
    try:
        with fitz.open(path) as doc:
            if doc.needs_pass or not doc.is_pdf:
                raise UnreadableOutput("保存先のPDFのチェック状態を確認できません。")
            # Scan page widgets even if a viewer dropped the catalog's form
            # dictionary while saving. A visible check can still survive.
            checked = set()
            for page in doc:
                checkpoint()
                for widget in page.widgets(types=[fitz.PDF_WIDGET_TYPE_CHECKBOX]):
                    # Some viewers update only the displayed state (/AS)
                    # or the form value (/V). Protect either sign of a tick.
                    kind, state = doc.xref_get_key(widget.xref, "AS")
                    if (widget.field_value not in (None, False, "", "Off", "/Off")
                            or (kind == "name" and state != "/Off")):
                        if _progress_box(page, widget):
                            checked.add(widget.xref)
            return len(checked)
    except (OSError, UnreadableOutput, ExportCancelled):
        raise
    except Exception as exc:
        raise UnreadableOutput("保存先のPDFのチェック状態を確認できません。") from exc


def interleave(doc: fitz.Document, order: list[int]) -> None:
    """Reorder all pages, retaining the original manuscript's form fields."""
    # select() rebuilds the catalog. Page widgets survive, but their AcroForm
    # tree can disappear. Its references remain valid because no page is dropped.
    kind, form = doc.xref_get_key(doc.pdf_catalog(), "AcroForm")
    doc.select(order)
    if kind in ("dict", "xref"):
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", form)


def _add_box(page: fitz.Page, number: int, y: float, name: str, right: float) -> None:
    x = right + GAP
    box = fitz.Widget()
    box.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
    box.field_name = name
    box.field_label = f"コメント{number}を修正済みにする"
    box.field_value = False
    box.rect = fitz.Rect(x, y, x + SIZE, y + SIZE)
    box.border_width = 1
    box.border_color = (0.02, 0.35, 0.38)
    box.fill_color = (0.97, 0.99, 0.99)
    box.text_color = (0.01, 0.31, 0.32)
    box.text_fontsize = 13
    widget = page.add_widget(box)
    doc = page.parent
    # Preserve the library's field dictionary, appearance states and border.
    # Only replace the checked drawing. A viewer can switch /AS without JS.
    off = doc.xref_get_key(widget.xref, "AP/N/Off")
    on = doc.xref_get_key(widget.xref, "AP/N/Yes")
    if off[0] != "xref" or on[0] != "xref" or off == on:
        raise RuntimeError("修正済みチェック欄の表示を作成できませんでした。")
    frame = doc.xref_stream(int(off[1].split()[0]))
    doc.update_stream(int(on[1].split()[0]), frame + _TICK)


def add_boxes(doc: fitz.Document, rows: dict[int, list[tuple[int, float]]], margin: float) -> None:
    """Install one independent checkbox per comment, after final page ordering."""
    if not rows:
        return
    # In the interleaved format the original can itself be a fillable PDF.
    # Sharing a field name would make checking a comment change the original.
    used = set()
    if doc.is_form_pdf:
        used = {w.field_name.split(".")[0] for p in doc for w in p.widgets() if w.field_name}
    for index, entries in rows.items():
        checkpoint()
        page = doc[index]
        for number, y in entries:
            name = f"RP_done_{number}"
            while name in used:
                name += "_"
            used.add(name)
            _add_box(page, number, y, name, page.rect.width - margin)
