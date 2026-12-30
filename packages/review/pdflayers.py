"""Keep the manuscript's optional-content configuration independent of review rings."""

from __future__ import annotations

import fitz

from packages.review.errors import UserError
from packages.review.cancellation import checkpoint
from packages.review.geometry import user_unit

_ERROR = ("原稿のレイヤーの表示設定を保持できないため、発行を中止しました。"
          "不要な内容を取り除き、レイヤーのないPDFを用意してください。")


def _properties(doc: fitz.Document):
    # Use MuPDF objects rather than rewriting serialized PDF references:
    # OCProperties, its default configuration and arrays can all be indirect.
    pdf = fitz.mupdf.pdf_document_from_fz_document(doc.this)
    catalog = fitz.mupdf.pdf_load_object(pdf, doc.pdf_catalog())
    return catalog, fitz.mupdf.pdf_dict_gets(catalog, "OCProperties")


def _array(obj, key: str, *, required=False):
    m = fitz.mupdf
    value = m.pdf_dict_gets(obj, key)
    if m.pdf_is_array(value):
        return value
    if required or not m.pdf_is_null(value):
        raise UserError(_ERROR)
    return None


def check_source(source: fitz.Document, *, two_up: bool) -> bool:
    layered = source.xref_get_key(source.pdf_catalog(), "OCProperties")[0] != "null"
    m = fitz.mupdf
    pdf = m.pdf_document_from_fz_document(source.this)
    if layered:
        _, props = _properties(source)
        config = m.pdf_dict_gets(props, "D")
        groups = _array(props, "OCGs", required=True)
        if not m.pdf_is_dict(config) or not m.pdf_array_len(groups):
            raise UserError(_ERROR)
        for i in range(m.pdf_array_len(groups)):
            group = m.pdf_array_get(groups, i)
            if (not m.pdf_is_indirect(group) or not m.pdf_is_dict(group)
                    or m.pdf_to_name(m.pdf_dict_gets(group, "Type")) != "OCG"):
                raise UserError(_ERROR)
        # Custom intents can make a default /View review group always visible.
        intent = m.pdf_dict_gets(config, "Intent")
        if not m.pdf_is_null(intent) and not (m.pdf_is_name(intent) and m.pdf_to_name(intent) == "View"):
            raise UserError(_ERROR)
        # Alternative configurations can override the visibility of newly
        # created groups. Do not expose rings or alter a viewer preset.
        configs = _array(props, "Configs")
        if configs is not None and m.pdf_array_len(configs):
            raise UserError(_ERROR)
        for key in ("ON", "OFF", "Order", "RBGroups", "AS"):
            _array(config, key)
    for page in source:
        checkpoint()
        user_unit(page)
        if two_up:
            # bake() turns annotation appearances into page content and
            # cannot keep a visibility condition attached to the annotation.
            for ref, _, _ in page.annot_xrefs():
                # Work only on the private document opened for this export.
                # Hidden is honored by bake() for annotations and widgets.
                # NoView alone is not, even when Print is off.
                annot = m.pdf_load_object(pdf, ref)
                flags = m.pdf_to_int(m.pdf_dict_gets(annot, "F"))
                if flags & fitz.PDF_ANNOT_IS_NO_VIEW:
                    if flags & (fitz.PDF_ANNOT_IS_PRINT | fitz.PDF_ANNOT_IS_TOGGLE_NO_VIEW):
                        raise UserError(
                            f"原稿の {page.number + 1} ページに画面では非表示で印刷時や操作時に表示される"
                            "注釈またはフォームがあります。2アップでは表示条件を維持できないため、"
                            "発行を中止しました。従来形式でも注釈のデータは残ります。"
                            "不要な場合は原稿のコピーから削除してください。")
                    m.pdf_dict_puts(annot, "F", m.pdf_new_int(flags | fitz.PDF_ANNOT_IS_HIDDEN))
                if layered and source.xref_get_key(ref, "OC")[0] != "null":
                    raise UserError(_ERROR)
    return layered


def _extend(target, extra, key: str) -> None:
    m = fitz.mupdf
    items = _array(extra, key)
    if items is None:
        return
    existing = _array(target, key)
    if existing is None:
        m.pdf_dict_puts(target, key, items)
    else:
        for i in range(m.pdf_array_len(items)):
            m.pdf_array_push(existing, m.pdf_array_get(items, i))


def transfer(source: fitz.Document, output: fitz.Document) -> None:
    """Graft the catalog using the same map as show_pdf_page / insert_pdf.

    A second independent copy of an OCG would change the catalog but leave
    the actual page resources uncontrolled. Reuse the map even when two
    layers have identical names (notably on re-review of a two-up PDF).
    """
    m = fitz.mupdf
    _, original = _properties(source)
    catalog, rings = _properties(output)
    graft = output.Graftmaps.get(source._graft_id)
    if graft is None:
        # A blank two-up manuscript may have no content streams to import.
        if any(page.get_contents() for page in source):
            raise UserError(_ERROR)
        graft = fitz.Graftmap(output)
    props = m.pdf_graft_mapped_object(graft.this, original)
    if not m.pdf_is_dict(props):
        raise UserError(_ERROR)
    if m.pdf_is_dict(rings):
        config = m.pdf_dict_gets(props, "D")
        ring_config = m.pdf_dict_gets(rings, "D")
        # A missing Order means all original groups. Keep them accessible
        # when the new review introduces an explicit order.
        if _array(config, "Order") is None:
            groups = _array(props, "OCGs", required=True)
            order = m.pdf_new_array(m.pdf_document_from_fz_document(output.this), 0)
            for i in range(m.pdf_array_len(groups)):
                m.pdf_array_push(order, m.pdf_array_get(groups, i))
            m.pdf_dict_puts(config, "Order", order)
        _extend(props, rings, "OCGs")
        for key in ("OFF", "Order", "RBGroups", "AS"):
            _extend(config, ring_config, key)
    m.pdf_dict_puts(catalog, "OCProperties", props)
