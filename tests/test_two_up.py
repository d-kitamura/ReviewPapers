"""Read exported sheets back from disk, including their actual link geometry."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

import fitz

from packages.review import texrender
from packages.review.app import ReviewApp
from packages.review.pdfcompose import source_box
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.reportpdf import (
    A4_H, A4_W, HIGHLIGHT_FILL_OPACITY, LINK_VIEW_PADDING, LIST_TOP, MARGIN,
    PIN_FILL_OPACITY, PIN_RADIUS,
)


def toggles(page):
    """Read SetOCGState directly. PyMuPDF's get_links() only shows navigable links."""
    doc = page.parent
    result = {}
    for ref, kind, _ in page.annot_xrefs():
        if kind != fitz.PDF_ANNOT_LINK or doc.xref_get_key(ref, "A/S")[1] != "/SetOCGState":
            continue
        state = doc.xref_get_key(ref, "A/State")[1]
        layer = int(re.fullmatch(r"\[/Toggle (\d+) 0 R\]", state)[1])
        coords = doc.xref_get_key(ref, "Rect")[1].strip("[]").split()
        area = fitz.Rect(*map(float, coords)) * page.transformation_matrix
        result.setdefault(layer, []).append(area)
    return {layer: sorted(areas, key=lambda rect: rect.x0) for layer, areas in result.items()}


class SpreadTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "original.pdf"
        self.paper = fitz.open()
        self.addCleanup(self.paper.close)
        for i in range(3):
            self.paper.new_page(width=A4_W, height=A4_H).insert_text(
                (52, 90), f"Manuscript-{i + 1}", fontname="helv")
        self.pins = []

    def publish(self, **kwargs):
        self.path.write_bytes(self.paper.tobytes())
        project = Project.from_pdf(self.path)
        project.record.comments = self.pins
        allow_raw = kwargs.pop("allow_raw", False)
        output = self.path.with_name("spread.pdf" if not kwargs else "interleaved.pdf")
        plan = project.publish(output, **kwargs)
        if plan is not None:
            self.assertTrue(allow_raw, plan.issues)
            project.publish(output, approved=plan, **kwargs)
        self.assertEqual(self.path.read_bytes(), project.pdf)
        result = fitz.open(stream=output.read_bytes(), filetype="pdf")
        self.addCleanup(result.close)
        return result

    def test_default_spreads_repeat_manuscript_remap_links_and_keep_empty_page(self):
        self.paper[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(50, 76, 132, 93),
                                   "page": 1, "to": fitz.Point(42, 65)})
        self.paper[0].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(54, 248, 124, 265),
                                   "uri": "https://example.org/"})
        for i in range(3):
            text = "\n".join(f"Part{i}Row{n:02d}" for n in range(30))
            self.pins.append(new_comment_pin(0, 150, 140 + i * 80, text))
        self.pins.append(new_comment_pin(1, 170, 250, "Page2Comment"))
        result = self.publish()
        self.assertEqual(len(result), 5)
        for i, original in enumerate((1, 1, 1, 2, 3)):
            sheet = result[i]
            self.assertEqual(sheet.rect, fitz.Rect(0, 0, 2 * A4_W, A4_H))
            self.assertIn(f"Manuscript-{original}", sheet.get_text(clip=fitz.Rect(0, 0, A4_W, A4_H)))
        for i in range(3):
            page = result[i]
            right = page.get_text(clip=fitz.Rect(A4_W, 0, A4_W * 2, A4_H))
            self.assertIn(f"Part{i}Row29", right)
            self.assertNotIn("Page2Comment", right)
            links = page.get_links()
            web, = [link for link in links if link["kind"] == fitz.LINK_URI]
            self.assertEqual(web["uri"], "https://example.org/")
            original, = [link for link in links if (55, 80) in link["from"]]
            self.assertEqual((original["page"], original["to"]), (3, fitz.Point(42, 65)))
            # Only the locally listed comment toggles. The other two still navigate.
            layer, = toggles(page)
            self.assertEqual(result.get_ocgs()[layer]["name"], f"Comment {i + 1:02d}")
            pin, comment = toggles(page)[layer]
            self.assertIn((150, 140 + i * 80), pin)
            self.assertIn((A4_W + MARGIN + PIN_RADIUS, LIST_TOP + PIN_RADIUS), comment)
            nav = [link for link in links if link["from"].x0 >= A4_W]
            self.assertEqual([link["page"] for link in nav], [[1], [0, 2], [1, 3]][i])
            for link in nav:
                self.assertEqual(link["to"], fitz.Point(0, 0))
                self.assertTrue(comment.y1 < link["from"].y0 < link["from"].y1 < A4_H)
            self.assertEqual(len(links), 4 + len(nav))
            for j in range(3):
                if j == i:
                    continue
                forward, = [link for link in links if (150, 140 + j * 80) in link["from"]]
                self.assertEqual(forward["page"], j)
                self.assertEqual(forward["to"], fitz.Point(A4_W + MARGIN, LIST_TOP - LINK_VIEW_PADDING))
            # Reuse the original form including its fonts and images on every copy.
            self.assertEqual(page.get_xobjects()[-1][0], result[0].get_xobjects()[-1][0])
        self.assertIn("Page2Comment", result[3].get_text())
        self.assertEqual([link["page"] for link in result[3].get_links()], [2])
        self.assertFalse(result[4].get_links())
        self.assertIn("コメントはありません", result[4].get_text())
        self.assertEqual(result.get_toc(), [
            [1, "p. 1（3件）", 1], [2, "一覧 1 / 3　①", 1], [2, "一覧 2 / 3　②", 2],
            [2, "一覧 3 / 3　③", 3], [1, "p. 2（1件）", 4],
        ])

    def test_skip_unmarked_pages_and_follow_all_sheets_in_both_directions(self):
        # Original pages 2, 5 and 6 have 2, 1 and 2 lists respectively.
        # Include blank originals before, between and after the annotated pages.
        for _ in range(4):
            self.paper.new_page(width=A4_W, height=A4_H)
        for page, count in [(1, 2), (4, 1), (5, 2)]:
            for k in range(count):
                self.pins.append(new_comment_pin(page, 110, 120 + k * 60,
                                                 "\n".join(["Row"] * 30)))
        for two_up, sheets in [(True, [1, 2, 5, 6, 7]), (False, [2, 3, 7, 9, 10])]:
            with self.subTest(two_up=two_up):
                result = self.publish(two_up=two_up)
                self.assertEqual(len(result), 9 if two_up else 12)
                self.assertEqual([t[2] - 1 for t in result.get_toc() if t[0] == 1],
                                 [sheets[0], sheets[2], sheets[3]])
                self.assertEqual([p.number for p in result if p.first_widget], sheets)
                for i, sheet in enumerate(sheets):
                    page = result[sheet]
                    nav = [link for link in page.get_links() if link["to"] == fitz.Point(0, 0)]
                    self.assertEqual([link["page"] for link in nav],
                                     sheets[max(0, i - 1):i] + sheets[i + 1:i + 2])
                    for link in nav:
                        rect = link["from"]
                        label = "".join(page.get_textbox(rect).split())
                        self.assertGreater(rect.y0, page.first_widget.rect.y1)
                        self.assertLess(rect.y1, page.search_for("別名で保存")[0].y0)
                        if link["page"] < sheet:
                            self.assertIn(["", "前の一覧", "前の指摘ページp.2",
                                           "前の指摘ページp.5", "前の一覧"][i], label)
                        else:
                            self.assertIn(["次の一覧", "次の指摘ページp.5",
                                           "次の指摘ページp.6", "次の一覧", ""][i], label)
                for page in result:
                    if page.number not in sheets:
                        self.assertFalse(any(link["to"] == fitz.Point(0, 0)
                                             for link in page.get_links()))

    def test_one_annotated_sheet_needs_no_navigation(self):
        self.pins = [new_comment_pin(1, 120, 130, "Only")]
        for two_up in (True, False):
            doc = self.publish(two_up=two_up)
            page = doc[1 if two_up else 2]
            self.assertEqual(len(page.get_links()), 0 if two_up else 1)
            self.assertFalse(page.search_for("指摘ページ"))
            self.assertFalse(page.search_for("次の一覧"))

    def test_single_oversized_entry_reuses_one_toggle_on_all_visible_parts(self):
        text = "\n".join(f"Line{i:03d}" for i in range(110))
        self.pins = [new_comment_pin(0, 140, 145, text, color="pink")]
        doc = self.publish()
        self.assertEqual(len(doc), 5)
        lines = []
        for i in range(3):
            page = doc[i]
            lines.extend(row for row in page.get_text().splitlines() if row.startswith("Line"))
            layer, = doc.get_ocgs()
            pin, row = toggles(page)[layer]
            self.assertIn((140, 145), pin)
            self.assertEqual(row.y0, LIST_TOP)
            self.assertEqual([link["page"] for link in page.get_links()], [[1], [0, 2], [1]][i])
            self.assertTrue(all(link["from"].y0 > row.y1 for link in page.get_links()))
            self.assertEqual(doc.get_toc()[i + 1], [2, f"一覧 {i + 1} / 3　①", i + 1])
            self.assertFalse(self.rules(page))
            self.assertEqual(page.get_text().splitlines().count("1"), 2)
            self.assertTrue(any(f[4] == "hebo" and f[-1] == 0 for f in page.get_fonts(full=True)))
        self.assertEqual(doc.get_toc()[0], [1, "p. 1（1件）", 1])
        self.assertEqual(lines, text.splitlines())

    @staticmethod
    def rules(page):
        return [d for d in page.get_drawings() if d["color"] == (0, 0, 0)
                and d["rect"].height == 0 and 0 < d["width"] < 0.6]

    def test_both_formats_rules_between_entries_only_and_source_not_linked(self):
        self.pins = [new_comment_pin(0, 100, 120, "First\nsecond line"),
                     new_comment_pin(0, 140, 180, r"Inline $\bm{x}_i$", color="blue"),
                     new_comment_pin(0, 175, 190, "Last")]
        with patch("packages.review.texrender.render_formula", side_effect=texrender.TeXRenderError("test")):
            for options, offset, index in [({}, A4_W, 0), ({"two_up": False}, 0, 1)]:
                page = self.publish(allow_raw=True, **options)[index]
                if offset:
                    rects = [row for pin, row in toggles(page).values()]
                else:
                    self.assertFalse(page.parent.get_ocgs())
                    rects = [link["from"] for link in page.get_links()]
                box, = [d["rect"] for d in page.get_drawings()
                        if d["fill"] and abs(d["fill"][0] - 0.95) < 0.001]
                self.assertFalse(any(rect.intersects(box) for rect in rects))
                self.assertIn(r"$\bm{x}_i$", page.get_text())
                self.assertEqual(len(rects), 3)
                rules = self.rules(page)
                self.assertEqual(len(rules), 2)
                for i, rule in enumerate(rules):
                    line = rule["rect"]
                    self.assertEqual((line.x0, line.x1), (offset + MARGIN, offset + A4_W - MARGIN))
                    self.assertTrue(rects[i].y1 < line.y0 < rects[i + 1].y0)
                self.assertGreater(rules[1]["rect"].y0, box.y1)

    def test_only_remote_pins_and_ranges_are_gray_and_colors_survive_reexport(self):
        self.pins = [new_comment_pin(1, 80, y, "\n".join(["Text"] * 30),
                                    TextSelection("Text", [(80, y, 130, y + 12)]), color)
                     for y, color in [(150, "green"), (260, "pink")]]
        doc = self.publish()
        legacy = self.publish(two_up=False)
        for page, local in [(doc[1], 0), (doc[2], 1), (legacy[1], None)]:
            shapes = [s for s in page.get_drawings() if s["fill"] and s["rect"].x1 < A4_W]
            for opacity in (PIN_FILL_OPACITY, HIGHLIGHT_FILL_OPACITY):
                marks = sorted((s for s in shapes if abs(s["fill_opacity"] - opacity) < 0.001),
                               key=lambda s: s["rect"].y0)
                self.assertEqual(len(marks), 2)
                for i, mark in enumerate(marks):
                    channels = mark["fill"]
                    if local is None or local == i:
                        self.assertEqual(tuple(round(c * 255) for c in channels), self.pins[i].rgb)
                    else:
                        self.assertLess(max(channels) - min(channels), 0.1)
        self.assertEqual(doc.get_toc()[0], [1, "p. 2（2件）", 2])
        self.assertEqual(legacy.get_toc()[0], [1, "p. 2（2件）", 3])
        self.assertEqual([pin.color for pin in self.pins], ["green", "pink"])

    def test_full_list_navigation_and_ranges_past_fifty(self):
        self.pins = [new_comment_pin(0, 80 + 35 * (i % 12), 140 + 40 * (i // 12), f"Row{i}")
                     for i in range(105)]
        doc = self.publish()
        toc = doc.get_toc()
        self.assertEqual(toc[0], [1, "p. 1（105件）", 1])
        self.assertEqual(toc[1], [2, "一覧 1 / 6　①〜⑱", 1])
        self.assertEqual(toc[3], [2, "一覧 3 / 6　37〜54", 3])
        self.assertEqual(toc[-1], [2, "一覧 6 / 6　91〜105", 6])
        nav, = [link["from"] for link in doc[0].get_links() if link["from"].x0 >= A4_W]
        self.assertTrue(nav.y1 < A4_H)
        self.assertGreater(nav.y0, max(row.y1 for _, row in toggles(doc[0]).values()))

    def test_private_formula_diagnostic_is_omitted_and_source_is_kept(self):
        self.pins = [new_comment_pin(0, 100, 140, "Inline $x$")]
        with patch("packages.review.texrender.render_formula",
                   side_effect=texrender.TeXRenderError("W" * 120 + " end")):
            page = self.publish(allow_raw=True)[0]
        self.assertNotIn("WW", page.get_text())
        self.assertNotIn("end", page.get_text())
        self.assertIn("$x$", page.get_text())

    def test_rotated_cropped_original_has_matching_text_highlight_and_link(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                p = self.paper[0]
                p.set_cropbox(fitz.Rect(24, 33, 550, 760))
                p.set_rotation(rotation)
                r = p.search_for("Manuscript")[0] * p.rotation_matrix
                sel = TextSelection("Manuscript", [tuple(r)])
                self.pins = [new_comment_pin(0, 80, 140, "rotate", sel, "green")]
                d = self.publish()
                page = d[0]
                text_rect, = page.search_for("Manuscript")
                highlight, = [a for a in page.get_drawings()
                              if a["fill"] and abs(a["fill_opacity"] - HIGHLIGHT_FILL_OPACITY) < 1e-4]
                for expected, actual in zip(text_rect, highlight["rect"]):
                    self.assertAlmostEqual(actual, expected, delta=0.05)
                self.assertLess(text_rect.x1, A4_W)
                marker, = [a for a in page.get_drawings()
                           if a["fill"] and abs(a["fill_opacity"] - PIN_FILL_OPACITY) < 1e-4 and a["rect"].x1 < A4_W]
                (pin, row), = toggles(page).values()
                self.assertAlmostEqual(pin.x0, marker["rect"].x0, delta=0.01)
                d.set_layer_ui_config(0, 0)
                rings = [s["rect"] for s in page.get_drawings()
                         if s["layer"] and abs(s["width"] - 2.7) < 0.01]
                self.assertEqual(len(rings), 2)
                diameter = 2 * PIN_RADIUS
                number = fitz.Rect(row.x0, row.y0, row.x0 + diameter, row.y0 + diameter)
                for ring, circle in zip(rings, (pin, number)):
                    self.assertLess(abs((ring.tl + ring.br - circle.tl - circle.br) * 0.5), 0.01)
                    self.assertAlmostEqual(ring.width, circle.width + 7, delta=0.01)

    def test_highlight_is_exclusive_initially_hidden_and_independent_of_text(self):
        self.pins = [new_comment_pin(0, 250, 120, "First"),
                     new_comment_pin(0, 300, 156, "Second"),
                     new_comment_pin(1, 230, 250, "Third")]
        doc = self.publish()
        groups = list(doc.get_ocgs())
        self.assertEqual(len(groups), 3)
        self.assertEqual(doc.get_layer()["off"], groups)
        self.assertEqual(doc.get_layer()["rbgroups"], [groups])
        for ref in groups:
            self.assertEqual(doc.xref_get_key(ref, "Usage/Print/PrintState")[1], "/OFF")
        page = doc[0]
        self.assertEqual(set(toggles(page)), set(groups[:2]))
        self.assertEqual(list(toggles(doc[1])), groups[2:])
        other_page, = page.get_links()
        self.assertEqual(other_page["page"], 1)
        for ref, kind, _ in page.annot_xrefs():
            if kind == fitz.PDF_ANNOT_WIDGET:
                continue
            self.assertEqual(kind, fitz.PDF_ANNOT_LINK)
            # get_links() can return xref=0 alongside non-navigable actions.
            if doc.xref_get_key(ref, "A/S")[1] == "/GoTo":
                continue
            self.assertEqual(doc.xref_get_key(ref, "A/S")[1], "/SetOCGState")
            self.assertEqual(doc.xref_get_key(ref, "A/PreserveRB")[1], "true")
            self.assertEqual(doc.xref_get_key(ref, "H")[1], "/N")
            self.assertEqual(doc.xref_get_key(ref, "A/Next")[0], "null")
        initial = page.get_pixmap().samples
        self.assertIn("First", page.get_text())
        self.assertFalse(any(s["layer"] for s in page.get_drawings()))
        for index in (0, 1, 0):
            doc.set_layer_ui_config(index, 0)
            self.assertNotEqual(page.get_pixmap().samples, initial)
            marks = [s for s in page.get_drawings() if s["layer"]]
            self.assertEqual({s["layer"] for s in marks}, {f"Comment {index + 1:02d}"})
            arrows = [s for s in marks if s["fill"]]
            self.assertEqual(len(arrows), 2)
            self.assertEqual([s["rect"].x0 for s in arrows], [6, A4_W + 6])
            self.assertEqual(arrows[0]["rect"].y0, self.pins[index].pdf_y - 6)
        doc.set_layer_ui_config(0, 1)
        self.assertEqual(page.get_pixmap().samples, initial)

    def test_pin_at_left_edge_has_unobstructed_number(self):
        self.pins = [new_comment_pin(0, 0, 0, "Top corner")]
        doc = self.publish()
        page = doc[0]
        (pin, _), = toggles(page).values()
        doc.set_layer_ui_config(0, 0)
        arrows = [s["rect"] for s in page.get_drawings() if s["layer"] and s["fill"]]
        self.assertEqual(len(arrows), 2)
        self.assertGreater(arrows[0].x0, pin.x1)
        self.assertGreaterEqual(arrows[0].y0, 0)

    def test_source_only_continuation_responds_only_on_the_number(self):
        self.pins = [new_comment_pin(0, 80, 120, "formula")]
        huge = [source_box(["source"] * 120)]
        with patch("packages.review.pdfcompose.build_comment_blocks", return_value=(huge, [])):
            doc = self.publish()
        # 120 lines occupy three comment sheets, then the two blank originals.
        self.assertEqual(len(doc), 5)
        for index in range(3):
            page = doc[index]
            (pin, area), = toggles(page).values()
            self.assertEqual(area.width, 2 * PIN_RADIUS)
            self.assertEqual(area.height, 2 * PIN_RADIUS)
            self.assertTrue(page.search_for("source"))
            self.assertTrue(all(link["from"].y0 > box.y1 for link in page.get_links()
                                for box in page.search_for("source")))
            self.assertFalse(any(area.intersects(box) for box in page.search_for("source")))

    def test_blank_and_unannotated_manuscripts_keep_all_sheets(self):
        self.paper.new_page(width=600, height=400)
        out = self.publish()
        self.assertEqual(len(out), 4)
        self.assertTrue(all(p.rect.width == 2 * A4_W for p in out))
        self.assertFalse(out.get_toc())
        self.assertFalse(out.get_ocgs())
        self.assertFalse(any(p.annot_xrefs() for p in out))
        self.assertFalse(out[3].get_text(clip=fitz.Rect(0, 0, A4_W, A4_H)))

    def test_annotation_appearance_and_manuscript_link_survive(self):
        p = self.paper[0]
        a = p.add_rect_annot(fitz.Rect(100, 100, 160, 180))
        a.set_colors(stroke=(1, 0, 0))
        a.update()
        p.insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(48, 75, 144, 96),
                       "page": 1, "to": fitz.Point(50, 72)})
        out = self.publish()
        self.assertTrue(any(d["color"] == (1, 0, 0) for d in out[0].get_drawings()))
        self.assertEqual(out[0].get_links()[0]["page"], 1)


class PublishMenuTests(unittest.TestCase):
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_publish_button_and_menu_each_apply_to_only_one_export(self, save):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0)
        app = ReviewApp(root)
        with fitz.open() as d:
            d.new_page()
            app._start(Project(d.tobytes(), ReviewRecord("a", "a", "a.pdf")))
        self.addCleanup(app.doc.close)
        root.update_idletasks()
        self.addCleanup(lambda: root.after_cancel(app._resize_after_id) if app._resize_after_id else None)
        button = next(b for b in app.actions if b.cget("text") == "コメント付きPDFを発行")
        options = next(b for b in app.actions if isinstance(b, ttk.Menubutton)
                       and b.master is button.master)
        self.assertIsInstance(options, ttk.Menubutton)
        menu = options.nametowidget(str(options["menu"]))
        app.project.publish = Mock()
        app._run = lambda _, op, done, **kw: done(op())
        save.side_effect = ["spread.pdf", "legacy.pdf", "", "next.pdf"]
        button.invoke()
        menu.invoke(1)
        menu.invoke(0)
        button.invoke()
        calls = app.project.publish.call_args_list
        self.assertEqual([c.kwargs["two_up"] for c in calls], [True, False, True])
        self.assertNotEqual(save.call_args_list[0].kwargs["initialfile"],
                            save.call_args_list[1].kwargs["initialfile"])
        self.assertFalse(app.dirty)
