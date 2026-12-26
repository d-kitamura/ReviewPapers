"""Read exported sheets back from disk, including their actual link geometry."""

from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, patch

import fitz

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.reportpdf import (
    A4_H, A4_W, HIGHLIGHT_FILL_OPACITY, LINK_VIEW_PADDING, LIST_TOP, MARGIN,
    PIN_FILL_OPACITY, PIN_RADIUS,
)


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
        output = self.path.with_name("spread.pdf" if not kwargs else "interleaved.pdf")
        project.publish(output, **kwargs)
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
            back, = [link for link in links if link["from"].x0 > A4_W]
            self.assertEqual(back["page"], i)
            self.assertEqual(back["to"], fitz.Point(150, 140 + i * 80 - PIN_RADIUS - LINK_VIEW_PADDING))
            for j in range(3):
                forward, = [link for link in links if (150, 140 + j * 80) in link["from"]]
                self.assertEqual(forward["page"], j)
                self.assertEqual(forward["to"], fitz.Point(A4_W + MARGIN, LIST_TOP - LINK_VIEW_PADDING))
            # Reuse the original form including its fonts and images on every copy.
            self.assertEqual(page.get_xobjects()[-1][0], result[0].get_xobjects()[-1][0])
        self.assertIn("Page2Comment", result[3].get_text())
        self.assertFalse(result[4].get_links())
        if result[4].search_for("原稿"):
            self.assertIn("コメントはありません", result[4].get_text())

    def test_single_oversized_entry_repeats_number_and_links_to_its_first_part(self):
        text = "\n".join(f"Line{i:03d}" for i in range(110))
        self.pins = [new_comment_pin(0, 140, 145, text, color="pink")]
        doc = self.publish()
        self.assertEqual(len(doc), 5)
        lines = []
        for i in range(3):
            page = doc[i]
            lines.extend(row for row in page.get_text().splitlines() if row.startswith("Line"))
            links = sorted(page.get_links(), key=lambda link: link["from"].x0)
            self.assertEqual([link["page"] for link in links], [0, i])
            self.assertFalse(self.rules(page))
            self.assertEqual(page.get_text().splitlines().count("1"), 2)
            self.assertTrue(any(f[4] == "helv" and f[-1] == 0 for f in page.get_fonts(full=True)))
        self.assertEqual(lines, text.splitlines())

    @staticmethod
    def rules(page):
        return [d for d in page.get_drawings() if d["color"] == (0, 0, 0)
                and d["rect"].height == 0 and 0 < d["width"] < 0.6]

    def test_both_formats_rules_between_entries_only_and_source_not_linked(self):
        self.pins = [new_comment_pin(0, 100, 120, "First\nsecond line"),
                     new_comment_pin(0, 140, 180, r"Inline $\bm{x}_i$", color="blue"),
                     new_comment_pin(0, 175, 190, "Last")]
        with patch("packages.review.reportpdf.texrender.render_formula", side_effect=ValueError("test")):
            for options, offset, index in [({}, A4_W, 0), ({"two_up": False}, 0, 1)]:
                page = self.publish(**options)[index]
                rects = [link["from"] for link in page.get_links() if link["from"].x0 >= offset]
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
                pin, back = sorted(page.get_links(), key=lambda l: l["from"].x0)
                self.assertAlmostEqual(pin["from"].x0, marker["rect"].x0, delta=0.01)
                self.assertAlmostEqual(back["to"].x, (pin["from"].x0 + pin["from"].x1) / 2, delta=0.01)
                self.assertLess(back["to"].y, pin["from"].y0)

    def test_blank_and_unannotated_manuscripts_keep_all_sheets(self):
        self.paper.new_page(width=600, height=400)
        out = self.publish()
        self.assertEqual(len(out), 4)
        self.assertTrue(all(p.rect.width == 2 * A4_W for p in out))
        self.assertFalse(any(p.get_links() for p in out))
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
        button, options = app.actions[4:6]
        self.assertIsInstance(options, ttk.Menubutton)
        menu = options.nametowidget(str(options["menu"]))
        app.project.publish = Mock()
        app._run = lambda _, op, done: done(op())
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
