"""Click a two-up comment to highlight its two numbers without moving the view."""

from __future__ import annotations

import fitz

_RED = (0.89, 0.17, 0.04)
_WHITE = (1, 1, 1)


def create_layers(doc: fitz.Document, count: int) -> dict[int, int]:
    """Map printed numbers to initially hidden optional content groups (OCGs)."""
    if not count:
        return {}
    layers = {}
    for number in range(1, count + 1):
        layer = doc.add_ocg(f"Comment {number:02d}", on=False)
        doc.xref_set_key(layer, "Usage/Print", "<< /PrintState /OFF >>")
        layers[number] = layer

    # One radio group lets a Toggle switch off the previous selection, even
    # across sheets. Listing every other layer in every link grows quadratically.
    refs = list(layers.values())
    if count > 1:
        doc.set_layer(-1, rbgroups=[refs])
    groups = " ".join(f"{ref} 0 R" for ref in refs)
    doc.xref_set_key(doc.pdf_catalog(), "OCProperties/D/AS",
                     f"[<< /Event /Print /Category [/Print] /OCGs [{groups}] >>]")
    return layers


def _toggle_link(page: fitz.Page, area: fitz.Rect, layer: int) -> None:
    """Let PyMuPDF handle the link rectangle, replacing only the action."""
    # insert_link cannot express SetOCGState. Use the newly appended link's
    # object directly: get_links() omits actions that MuPDF does not navigate.
    before = len(page.annot_xrefs())
    page.insert_link({"kind": fitz.LINK_GOTO, "from": area, "page": page.number})
    annotations = page.annot_xrefs()
    if len(annotations) != before + 1 or annotations[-1][1] != fitz.PDF_ANNOT_LINK:
        raise RuntimeError("強調表示用のリンクを作成できませんでした。")
    link = annotations[-1][0]
    action = f"<< /S /SetOCGState /State [/Toggle {layer} 0 R] /PreserveRB true >>"
    page.parent.xref_set_key(link, "A", action)
    page.parent.xref_set_key(link, "H", "/N")  # Don't invert the entire comment on press.


def _draw_indicator(page: fitz.Page, circle: fitz.Rect, margin: float, layer: int) -> None:
    center = (circle.tl + circle.br) * 0.5
    radius = circle.width / 2 + 3.5
    # A light outline separates the red ring from a dark photograph.
    page.draw_circle(center, radius, width=4.4, color=_WHITE, stroke_opacity=0.78, oc=layer)
    page.draw_circle(center, radius, width=2.7, color=_RED, oc=layer)

    # A pin can be at the edge of the original. Keep the arrow off its digits.
    y = max(7, min(page.rect.height - 7, center.y))
    if center.x - radius < margin + 19:
        x, tip = center.x + radius + 14, center.x + radius + 3
    else:
        x, tip = margin + 6, margin + 17
    page.draw_polyline([(x, y - 6), (tip, y), (x, y + 6)], closePath=True,
                       fill=_RED, color=_WHITE, width=1, oc=layer)


def highlight_pair(page: fitz.Page, pin: fitz.Rect, comment: fitz.Rect,
                   number: fitz.Rect, layer: int) -> None:
    """Only the extra rings and arrows are optional, never the text or pins."""
    _draw_indicator(page, pin, 0, layer)
    _draw_indicator(page, number, page.rect.width / 2, layer)
    _toggle_link(page, pin, layer)
    _toggle_link(page, comment, layer)
