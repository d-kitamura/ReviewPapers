"""Hit testing against actual Tk canvas items, including saved v1 reviews."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

import fitz

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import TextSelection, new_comment_pin


class DirectEditTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        self.app = app = ReviewApp(root)
        # Dispatch ttk's pending ThemeChanged before this test destroys Tk.
        root.update_idletasks()
        self.app.editor.open = Mock()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        pdf = Path(folder.name) / "paper.pdf"
        self.path = pdf.with_suffix(".rps")
        with fitz.open() as doc:
            doc.new_page(width=600, height=800)
            page = doc.new_page(width=500, height=800)
            page.insert_text((160, 280), "予想される", fontname="japan", fontsize=12)
            doc.save(pdf)
        project = Project.from_pdf(pdf)
        selected = TextSelection("予想される\n続き", [(160, 268, 220, 282), (160, 300, 184, 314)])
        # The saved point of a legacy range need not be the displayed center.
        project.record.comments = [
            new_comment_pin(1, 100, 100, "置き換え", selected, "blue"),
            new_comment_pin(1, 280, 320, "位置", color="green"),
        ]
        project.save(self.path)
        app._start(Project.load(self.path), self.path)
        self.addCleanup(app.doc.close)
        self.note, self.point = app.record.comments
        self.draw(2.0)

    def draw(self, zoom):
        app = self.app
        app.zoom = zoom
        app.page_layout = [{"x0": 0, "y0": 0, "height": 800 * zoom},
                           {"x0": 50 * zoom, "y0": 800 * zoom + 16, "height": 800 * zoom}]
        app.canvas.configure(scrollregion=(0, 0, 600 * zoom, 1600 * zoom + 16))
        app.canvas.xview_moveto(0.2)
        app.canvas.yview_moveto(0.55)
        # This withdrawn canvas has a synthetic second page, with no
        # manuscript raster. Mark it as loaded for the overlay renderer.
        app._pages.photos = {1: None}
        app._draw_pins()

    def event(self, x, y):
        app = self.app
        box = app.page_layout[1]
        return SimpleNamespace(x=round(box["x0"] + x * app.zoom - app.canvas.canvasx(0)),
                               y=round(box["y0"] + y * app.zoom - app.canvas.canvasy(0)))

    def click(self, x, y, dx=0):
        app = self.app
        app.editor.open.reset_mock()
        event = self.event(x, y)
        app._on_canvas_button_press(event)
        app._on_canvas_button_release(SimpleNamespace(x=event.x + dx, y=event.y))
        app.editor.open.assert_called_once()
        return app.editor.open.call_args.args[1]

    def test_saved_range_lines_and_both_markers_after_scroll_and_zoom(self):
        app = self.app
        for zoom in (0.5, 1.25, 4.0):
            with self.subTest(zoom=zoom):
                self.draw(zoom)
                self.assertIs(self.click(200, 275), self.note)
                self.assertIs(self.click(170, 308), self.note)
                self.assertIs(self.click(*app._marks.layout.centers[self.note.id]), self.note)
                self.assertIs(self.click(*app._marks.layout.centers[self.point.id]), self.point)
                self.assertIsNone(self.click(170, 291))  # between lines
                self.assertIsNone(self.click(210, 308))  # beyond the shorter line
                self.assertIsNone(self.click(100, 100))  # original, now unused anchor

    def test_direct_edit_keeps_original_pdf_ids_selection_and_version(self):
        app = self.app
        original = self.path.read_bytes()
        # A slight wobble to the right of the last glyph is still a click.
        self.assertIs(self.click(219, 275, dx=4), self.note)
        commit = app.editor.open.call_args.args[-2]
        commit("修正後", "pink")
        self.assertTrue(app.dirty)
        updated = self.path.with_name("edited.rps")
        app.project.save(updated)
        self.assertEqual(self.path.read_bytes(), original)
        with ZipFile(updated) as archive:
            self.assertEqual(json.loads(archive.read("review.json"))["version"], 1)
        saved = Project.load(updated)
        expected = Project.load(self.path)
        expected.record.comments[0].text = "修正後"
        expected.record.comments[0].color = "pink"
        self.assertEqual(saved.pdf, expected.pdf)
        self.assertEqual(saved.record, expected.record)

    def test_frontmost_range_and_number_take_priority_until_removed(self):
        app = self.app
        other = new_comment_pin(1, 180, 275, "別の指摘", TextSelection("一部", [(180, 268, 210, 282)]))
        app.record.comments.append(other)
        self.point.pdf_x, self.point.pdf_y = 199, 275
        app._changed()
        self.assertIs(self.click(199, 275), self.point)
        self.assertIs(self.click(185, 275), other)
        self.assertIs(self.click(*app._marks.layout.centers[self.note.id]), self.note)
        self.assertIs(self.click(*app._marks.layout.centers[other.id]), other)
        remove = app.editor.open.call_args.args[-1]
        remove()
        self.assertIs(self.click(185, 275), self.note)
        app.editor.open.call_args.args[-1]()
        self.assertIsNone(self.click(185, 275))

    def test_highlight_hover_and_drag_still_allow_a_new_selection(self):
        app = self.app
        app._show_selection_menu = Mock()
        start, end = self.event(166, 275), self.event(214, 275)
        app._on_hover(start)
        self.assertEqual(app.canvas.cget("cursor"), "hand2")
        app._on_canvas_button_press(start)
        app._on_canvas_button_release(end)
        app._show_selection_menu.assert_called_once()
        self.assertEqual(app._selection.text, "予想される")
        app.editor.open.assert_not_called()
        # Dismissing a temporary selection on an existing mark only cancels.
        app._on_canvas_button_press(start)
        app._on_canvas_button_release(start)
        app.editor.open.assert_not_called()
        self.assertIsNone(app._selection)
        self.assertIs(self.click(166, 275), self.note)
