"""Export and selection regressions for the integrated v1.0.0 review."""

from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz

from packages.review import pdftext, reportpdf
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.revisions import SaveConflict
from packages.review.search import Match, match_rects, page_source
from packages.review.selection import PageText, selection_anchor


def printed_area(page, area):
    """Use MuPDF's print intent. get_pixmap() alone uses screen visibility."""
    m = fitz.mupdf
    bitmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(area), 0)
    bitmap.clear_with(255)
    identity = m.FzMatrix(1, 0, 0, 1, 0, 0)
    device = m.fz_new_draw_device(identity, bitmap.this)
    try:
        m.pdf_run_page_with_usage(m.pdf_page_from_fz_page(page.this), device, identity, "Print", m.FzCookie())
    finally:
        m.fz_close_device(device)
    return bitmap.samples


class FidelityTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.out = self.base / "returned.pdf"

    def paper(self, make):
        path = self.base / "original.pdf"
        with fitz.open() as doc:
            page = doc.new_page(width=595, height=842)
            page.insert_text((100, 150), "TARGET", fontsize=16)
            make(doc, page)
            path.write_bytes(doc.tobytes())
        return Project.from_pdf(path)

    def assert_near(self, actual, expected, delta=0.05):
        for v, w in zip(actual, expected):
            self.assertAlmostEqual(v, w, delta=delta)

    def test_display_selection_search_and_both_link_directions(self):
        # Use a known rectangle and independently calculated rotation here.
        for angle in range(0, 360, 90):
            for unit in (1, 2, 1.25):
                with self.subTest(rotation=angle, unit=unit):
                    def setup(doc, p):
                        p.set_cropbox((50, 65, 490, 521))
                        p.set_rotation(angle)
                        doc.xref_set_key(p.xref, "UserUnit", str(unit))

                    review = self.paper(setup)
                    with review.open_document() as doc:
                        page = doc[0]
                        rotate = fitz.Matrix(angle)
                        frame = fitz.Rect(0, 0, 440 * unit, 456 * unit) * rotate
                        rotate.e, rotate.f = -frame.x0, -frame.y0
                        expected = page.search_for("TARGET")[0] * rotate
                        idx = PageText(page)
                        sel = idx.select((0, 0), (0, 5))
                        self.assert_near(sel.rects[0], expected)
                        hit = Match(page_source(page), 0, 6)
                        self.assert_near(match_rects(page, hit)[0], expected)
                        self.assertIsNotNone(idx.locate(*((expected.tl + expected.br) / 2)))
                    review.record.comments = [new_comment_pin(0, *selection_anchor(sel), "replace", sel)]
                    for mode in (True, False):
                        self.assertIsNone(review.publish(self.out, two_up=mode))
                        with fitz.open(self.out) as result:
                            page = result[0]
                            m = fitz.Identity if mode else rotate
                            drawn = page.get_drawings()
                            hl, = [s["rect"] * m for s in drawn
                                   if abs((s["fill_opacity"] or 0) - 0.35) < 0.001]
                            self.assert_near(hl, page.search_for("TARGET")[0] * m)
                            circle, = [s["rect"] * m for s in drawn
                                       if abs((s["fill_opacity"] or 0) - 0.5) < 0.001
                                       and (not mode or s["rect"].x0 < reportpdf.A4_W)]
                            center = (circle.tl + circle.br) / 2
                            digit, = [r * m for r in page.search_for("1") if center in r * m]
                            self.assert_near((digit.tl + digit.br) / 2, center, delta=0.5)
                            if not mode:
                                self.assert_near(hl, expected)
                                back, = page.get_links()
                                forward, = result[1].get_links()
                                self.assertEqual((back["page"], forward["page"]), (1, 0))
                                self.assert_near(back["from"], circle)
                                self.assert_near(forward["to"], (center.x, circle.y0 - 6))
                            else:
                                toggles = [xref for xref, kind, _ in page.annot_xrefs()
                                           if kind == fitz.PDF_ANNOT_LINK and
                                           result.xref_get_key(xref, "A/S")[1] == "/SetOCGState"]
                                self.assertEqual(len(toggles), 2)
                                r = result.xref_get_key(toggles[0], "Rect")[1]
                                hitbox = fitz.Rect([float(x) for x in r.strip("[]").split()])
                                self.assert_near(hitbox * page.transformation_matrix, circle)

    def test_legacy_unit_selection_is_repaired_once(self):
        def setup(doc, page):
            page.set_rotation(90)
            doc.xref_set_key(page.xref, "UserUnit", "2")

        p = self.paper(setup)
        with p.open_document() as doc:
            wrong = PageText(doc[0], legacy_units=True).select((0, 0), (0, 5))
            right = PageText(doc[0]).select((0, 0), (0, 5))
        self.assertNotEqual(wrong.rects, right.rects)
        p.record.comments = [new_comment_pin(0, *selection_anchor(wrong), "old", wrong)]
        old, new = self.base / "old.rps", self.base / "new.rps"
        with ZipFile(old, "w") as z:
            z.writestr("original.pdf", p.pdf)
            z.writestr("review.json", json.dumps({"version": 1, "record": asdict(p.record)}))
        before = old.read_bytes()
        loaded = Project.load(old)
        with loaded.open_document():
            self.assertTrue(loaded.repaired)
            self.assert_near(loaded.record.comments[0].selection.rects[0], right.rects[0])
        with self.assertRaises(SaveConflict):
            loaded.save(old)
        loaded.save(new)
        after = Project.load(new)
        with after.open_document():
            self.assertFalse(after.repaired)
        self.assertEqual(before, old.read_bytes())

    def test_shift_and_reverse_selection_follow_columns_at_all_angles(self):
        def setup(doc, p):
            for y in (200, 225, 250):
                for x, text in ((100, "a b"), (330, "c d")):
                    p.insert_text((x, y), text)

        with self.paper(setup).open_document() as doc:
            page = doc[0]
            for angle in range(0, 360, 90):
                page.set_rotation(angle)
                text = PageText(page)
                self.assertEqual(text.step((1, 0), 1), (1, 2))
                self.assertEqual(text.step((1, 2), 1), (3, 0))
                self.assertEqual(text.step((3, 0), -1), (1, 2))
                self.assertEqual(text.select((5, 2), (1, 0)).text, "a b\na b\na b")
                self.assertEqual(text.select((2, 0), (6, 2)).text, "c d\nc d\nc d")

    def test_layer_visibility_forms_print_and_independent_highlights(self):
        for annotated in (False, True):
            def setup(doc, page):
                hidden = doc.add_ocg("Solution", on=False)
                visible = doc.add_ocg("Hint", on=True)
                doc.xref_set_key(visible, "Usage/Print", "<< /PrintState /OFF >>")
                doc.xref_set_key(doc.pdf_catalog(), "OCProperties/D/AS",
                                 f"[<< /Event /Print /Category [/Print] /OCGs [{visible} 0 R] >>]")
                page.insert_text((100, 180), "SECRET", oc=hidden)
                page.draw_rect((100, 190, 160, 220), fill=(1, 0, 0), oc=hidden)
                page.insert_text((100, 235), "HINT", oc=visible)
                if annotated:
                    page.add_text_annot((30, 50), "example")
                    field = fitz.Widget()
                    field.field_name = "answer"
                    field.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
                    field.rect = fitz.Rect(45, 300, 61, 316)
                    page.add_widget(field)

            p = self.paper(setup)
            p.record.comments = [new_comment_pin(0, 300, 400, "test")]
            for mode in (True, False):
                p.publish(self.out, two_up=mode)
                with fitz.open(self.out) as doc:
                    groups = doc.get_ocgs()
                    names = {g["name"]: x for x, g in groups.items()}
                    self.assertEqual(len(groups), 2 + int(mode))
                    self.assertFalse(groups[names["Solution"]]["on"])
                    self.assertTrue(groups[names["Hint"]]["on"])
                    self.assertEqual(doc.xref_get_key(names["Hint"], "Usage/Print/PrintState")[1], "/OFF")
                    self.assertIn("HINT", doc[0].get_text())
                    self.assertNotIn("SECRET", doc[0].get_text())
                    self.assertFalse(any(s["fill"] == (1, 0, 0) for s in doc[0].get_drawings()))
                    self.assertEqual(doc.is_form_pdf, 1 + int(annotated and not mode))
                    if mode:
                        rings = next(item for item in doc.layer_ui_configs() if item["text"] == "Comment 01")
                        doc.set_layer_ui_config(rings["number"], 0)
                        self.assertNotIn("SECRET", doc[0].get_text())
                        self.assertIn("HINT", doc[0].get_text())
                        self.assertTrue(any(s["layer"] == "Comment 01" for s in doc[0].get_drawings()))

    def test_second_review_keeps_identically_named_layers_separate(self):
        p = self.paper(lambda *_: None)
        p.record.comments = [new_comment_pin(0, 300, 100, "old")]
        p.publish(self.out)
        repeat = Project.from_pdf(self.out)
        repeat.record.comments = [new_comment_pin(0, 110, 300, "new")]
        for mode in (False, True):
            target = self.base / f"repeated-{mode}.pdf"
            repeat.publish(target, two_up=mode)
            with fitz.open(target) as doc:
                self.assertEqual(len(doc.get_ocgs()), 1 + int(mode))
                self.assertFalse(any(s["layer"] for s in doc[0].get_drawings()))
                if mode:
                    doc.set_layer_ui_config(1, 0)
                    rings = [s for s in doc[0].get_drawings() if abs((s["width"] or 0) - 2.7) < 0.01]
                    self.assertEqual(len(rings), 2)
                    self.assertEqual(sum(item["on"] for item in doc.layer_ui_configs()), 1)

    def test_layer_bound_annotation_does_not_become_permanent(self):
        def setup(doc, page):
            hidden = doc.add_ocg("Answer", on=False)
            note = page.add_rect_annot((100, 190, 180, 240))
            note.set_colors(fill=(1, 0, 0))
            note.set_oc(hidden)
            note.update()

        review = self.paper(setup)
        review.record.comments.append(new_comment_pin(0, 50, 100, "note"))
        review.publish(self.out, two_up=False)
        before = self.out.read_bytes()
        with fitz.open(self.out) as doc:
            self.assertEqual(doc[0].get_pixmap().pixel(120, 220), (255, 255, 255))
        with self.assertRaisesRegex(ValueError, "レイヤー"):
            review.publish(self.out, two_up=True)
        self.assertEqual(before, self.out.read_bytes())

    def test_no_view_notes_and_widgets_never_become_page_content(self):
        for flags in (32, 36, 32 | 256):
            for form in (False, True):
                def add(doc, page):
                    if form:
                        field = fitz.Widget()
                        field.field_type = fitz.PDF_WIDGET_TYPE_TEXT
                        field.field_name = "hidden"
                        field.field_value = "PRIVATE"
                        field.rect = fitz.Rect(60, 240, 180, 270)
                        ref = page.add_widget(field).xref
                    else:
                        ref = page.add_freetext_annot((60, 240, 180, 270), "PRIVATE").xref
                    value = str(flags)
                    if form:
                        indirect = doc.get_new_xref()
                        doc.update_object(indirect, value)
                        value = f"{indirect} 0 R"
                    doc.xref_set_key(ref, "F", value)

                with self.subTest(flags=flags, form=form):
                    project = self.paper(add)
                    project.publish(self.out, two_up=False)
                    # A low-level PDF reference can keep the Windows file
                    # locked beyond the high-level document context.
                    with fitz.open(stream=self.out.read_bytes(), filetype="pdf") as doc:
                        m = fitz.mupdf
                        pdf = m.pdf_document_from_fz_document(doc.this)
                        self.assertTrue(any(m.pdf_to_int(m.pdf_dict_gets(
                            m.pdf_load_object(pdf, x), "F")) == flags for x, *_ in doc[0].annot_xrefs()))
                        clip = (60, 240, 180, 270)
                        self.assertEqual(min(doc[0].get_pixmap(clip=clip).samples), 255)
                        self.assertEqual(min(printed_area(doc[0], clip)) < 255, flags == 36)
                    before = self.out.read_bytes()
                    if flags == 32:
                        original = project.pdf
                        self.assertIsNone(project.publish(self.out))
                        self.assertEqual(project.pdf, original)
                        with fitz.open(self.out) as result:
                            self.assertNotIn("PRIVATE", result[0].get_text())
                            self.assertEqual(min(result[0].get_pixmap(clip=clip).samples), 255)
                            self.assertEqual(min(printed_area(result[0], clip)), 255)
                    else:
                        with self.assertRaisesRegex(ValueError, "非表示"):
                            project.publish(self.out)
                        self.assertEqual(self.out.read_bytes(), before)

    def test_visible_and_hidden_appearances_in_two_up(self):
        def add(doc, page):
            page.add_freetext_annot((60, 220, 190, 260), "VISIBLE")
            hidden = page.add_freetext_annot((60, 300, 190, 340), "PRIVATE")
            hidden.set_flags(fitz.PDF_ANNOT_IS_HIDDEN)

        self.paper(add).publish(self.out)
        with fitz.open(self.out) as doc:
            self.assertIn("VISIBLE", doc[0].get_text())
            self.assertNotIn("PRIVATE", doc[0].get_text())

    def test_print_visibility_is_not_screen_visibility(self):
        def setup(doc, page):
            on = doc.add_ocg("Screen", on=True)
            doc.xref_set_key(on, "Usage/Print", "<< /PrintState /OFF >>")
            doc.xref_set_key(doc.pdf_catalog(), "OCProperties/D/AS",
                             f"[<< /Event /Print /Category [/Print] /OCGs [{on} 0 R] >>]")
            page.draw_rect((100, 200, 150, 250), fill=(0, 0, 1), oc=on)
            page.draw_rect((150, 300, 200, 350), fill=(1, 0, 0), oc=doc.add_ocg("Hidden", on=False))

        m = fitz.mupdf
        review = self.paper(setup)
        review.record.comments = [new_comment_pin(0, 250, 140, "test")]
        for mode in (True, False):
            review.publish(self.out, two_up=mode)
            with fitz.open(self.out) as doc:
                page = doc[0]
                for usage in ("View", "Print"):
                    pix = fitz.Pixmap(fitz.csRGB, page.rect.irect, False)
                    pix.clear_with(255)
                    identity = m.FzMatrix(1, 0, 0, 1, 0, 0)
                    device = m.fz_new_draw_device(identity, pix.this)
                    try:
                        m.pdf_run_page_with_usage(page._pdf_page(), device, identity, usage, m.FzCookie())
                    finally:
                        m.fz_close_device(device)
                    self.assertEqual(pix.pixel(170, 320), (255, 255, 255))
                    self.assertEqual(pix.pixel(120, 220) == (255, 255, 255), usage == "Print")

    def test_unscaled_link_from_manuscript_keeps_displayed_destination(self):
        def setup(doc, pg):
            pg.insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(95, 130, 170, 155),
                            "page": 0, "to": fitz.Point(100, 130)})
            pg.set_cropbox((50, 65, 490, 521))
            pg.set_rotation(90)
            doc.xref_set_key(pg.xref, "UserUnit", "2")

        review = self.paper(setup)
        review.record.comments = [new_comment_pin(0, 300, 70, "check")]
        with review.open_document() as d:
            src, = d[0].get_links()
            left = reportpdf._fit_left(d[0].rect)
        for mode in (False, True):
            review.publish(self.out, two_up=mode)
            with fitz.open(self.out) as doc:
                link, = [ln for ln in doc[0].get_links() if ln.get("page") == 0]
                matrix = left if mode else fitz.Identity
                self.assert_near(link["from"], src["from"] * matrix)
                self.assert_near(link["to"], src["to"] * matrix)

    def test_unsupported_layer_presets_preserve_existing_file(self):
        def setup(doc, p):
            doc.add_ocg("Hint", on=False)
            doc.xref_set_key(doc.pdf_catalog(), "OCProperties/Configs", "[<< /Name (custom) >>]")

        p = self.paper(setup)
        self.out.write_bytes(p.pdf + b"\n")
        for mode in (True, False):
            with self.assertRaisesRegex(ValueError, "レイヤー"):
                p.publish(self.out, two_up=mode)
            self.assertEqual(self.out.read_bytes(), p.pdf + b"\n")

    def test_plain_math_glyphs_and_missing_character_diagnostic(self):
        p = self.paper(lambda *_: None)
        p.record.comments = [new_comment_pin(0, 100, 100, "集合ℝ⟹∑、例" * 12)]
        with patch.object(pdftext, "FONT_FILE", None):
            for mode in (True, False):
                p.publish(self.out, two_up=mode)
                with fitz.open(self.out) as doc:
                    text = doc[-1].get_text()
                    for symbol in "ℝ⟹∑":
                        self.assertEqual(text.count(symbol), 12)
                    self.assertNotIn("\x00", text)
        before = self.out.read_bytes()
        p.record.comments[0].text = "unsupported\U0010ffff"
        with self.assertRaisesRegex(ValueError, "p. 1 コメント1.*U\\+10FFFF"):
            p.publish(self.out)
        self.assertEqual(before, self.out.read_bytes())
