"""Regression tests for point and text-range review comments."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import fitz

from packages.review.app import ReviewApp
from review_support import canvas_session
from packages.review.record import (
    ReviewRecord, load_record, new_comment_pin, save_record, sorted_pins,
)
from packages.review.reportpdf import (
    HIGHLIGHT_FILL_OPACITY, LINK_VIEW_PADDING, PIN_RADIUS, generate_comment_pdf,
)
from packages.review.selection import PageText, PageTextCache, pin_positions, selection_anchor


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.doc = fitz.open()
        self.addCleanup(self.doc.close)
        self.page = self.doc.new_page()
        self.page.insert_text((60, 120), "ということが予想される．", fontname="japan", fontsize=12)
        self.text = PageText(self.page)

    def test_cache_reuses_only_recent_pages_of_this_manuscript(self):
        for _ in range(3):
            self.doc.new_page()
        cache = PageTextCache(self.doc)
        first, second, third = [cache.get(i) for i in range(3)]
        self.assertIs(cache.get(0), first)
        cache.get(3)
        self.assertIs(cache.get(2), third)
        self.assertIs(cache.get(0), first)
        self.assertIsNot(cache.get(1), second)
        with fitz.open() as other:
            other.new_page()
            self.assertFalse(PageTextCache(other).get(0).lines)
        cache.clear()
        self.assertIsNot(cache.get(0), first)

    def test_character_budget_and_oversized_active_page(self):
        for word in ("abcd", "efgh", "ijkl"):
            self.doc.new_page().insert_text((50, 60), word)
        cache = PageTextCache(self.doc)
        cache.MAX_CHARS = 8
        first, second = cache.get(1), cache.get(2)
        cache.get(3)
        self.assertIs(cache.get(2), second)
        self.assertIsNot(cache.get(1), first)
        dense = cache.get(0)
        self.assertIs(cache.get(0), dense)
        self.assertEqual(dense.select((0, 6), (0, 10)).text, "予想される")
        self.assertIsNot(cache.get(2), second)
        self.assertIsNot(cache.get(0), dense)

    def test_single_character_and_reverse_drag(self):
        start = self.text.locate(134, 115)
        end = self.text.locate(190, 115)
        self.assertEqual(self.text.select(start, start).text, "予")
        selected = self.text.select(start, end)
        self.assertEqual(self.text.select(end, start), selected)
        self.assertEqual(selected.text, "予想される")
        self.assertEqual(len(selected.rects), 1)
        self.assertAlmostEqual(selected.rects[0][0], 132)
        self.assertAlmostEqual(selected.rects[0][2], 192)
        self.assertIsNone(self.text.locate(30, 115))

    def test_keep_spaces_and_skip_interleaved_column(self):
        for i in range(3):
            for x, word in [(60, "left side"), (320, "right side")]:
                self.page.insert_text((x, 165 + 20 * i), word, fontsize=12)
        page_text = PageText(self.page)
        start = page_text.locate(60.5, 160)
        end = page_text.locate(66, 200)
        selected = page_text.select(end, start)
        self.assertEqual(selected.text, "left side\nleft side\nle")
        self.assertEqual(len(selected.rects), 3)
        self.assertTrue(all(rect[2] < 200 for rect in selected.rects))

    def test_no_text_on_image(self):
        page = self.doc.new_page()
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 10, 10), False)
        pixmap.clear_with(100)
        page.insert_image(fitz.Rect(20, 20, 60, 60), pixmap=pixmap)
        self.assertIsNone(PageText(page).locate(30, 30))

    def test_point_and_selection_round_trip_and_order(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / "sample.json")
            record = ReviewRecord("sample", "sample", "sample.pdf")
            point = new_comment_pin(0, 120, 115, "note")
            record.comments.append(point)
            save_record(path, record)
            self.assertNotIn("selection", json.loads(Path(path).read_text("utf8"))["comments"][0])
            loaded = load_record(path)
            self.assertIsNone(loaded.comments[0].selection)
            selected = self.text.select((0, 6), (0, 10))
            pin = new_comment_pin(0, 45, 115, "分かる", selected)
            loaded.comments.insert(0, pin)
            save_record(path, loaded)
            reloaded = load_record(path)
            self.assertEqual(sorted_pins(reloaded.comments), [point, pin])
            reloaded.comments[0].text = "編集後"
            save_record(path, reloaded)
            self.assertEqual(load_record(path).comments[0].selection, selected)

    def test_selection_published_with_original_text_and_links(self):
        self.page.insert_text((60, 144), "この結果", fontname="japan", fontsize=12)
        with TemporaryDirectory() as folder:
            source = Path(folder) / "paper.pdf"
            output = Path(folder) / "review.pdf"
            self.doc.save(source)
            original = source.read_bytes()
            text = PageText(self.page)
            selection = text.select((0, 6), (1, 1))
            x, y = selection_anchor(selection)
            self.assertNotIn((x, y), fitz.Rect(selection.rects[0]))
            pin = new_comment_pin(0, x, y, "分かる", selection)
            x, y = pin_positions([pin], self.page)[pin.id]
            record = ReviewRecord("sample", "sample", source.name, comments=[pin])
            generate_comment_pdf(record, str(source), str(output), "Review", two_up=False)
            self.assertEqual(source.read_bytes(), original)
            with fitz.open(output) as doc:
                self.assertEqual(len(doc), 2)
                self.assertIn("予想される．", doc[0].get_text())
                forward, = doc[1].get_links()
                back, = doc[0].get_links()
                self.assertEqual((forward["page"], back["page"]), (0, 1))
                self.assertIn((x, y), back["from"])
                self.assertAlmostEqual(forward["to"].y,
                                       min(y - PIN_RADIUS, selection.rects[0][1])
                                       - LINK_VIEW_PADDING, places=3)
                marks = [d for d in doc[0].get_drawings()
                         if abs(d["fill_opacity"] - HIGHLIGHT_FILL_OPACITY) < 1e-5]
                self.assertEqual(len(marks), 2)
                for mark, rect in zip(marks, selection.rects):
                    for actual, expected in zip(mark["rect"], rect):
                        self.assertAlmostEqual(actual, expected, places=3)

    def test_click_drag_and_pan_with_scroll_and_zoom(self):
        # Only the coordinate conversion and the event handlers are under
        # test here. No Tk display or system mouse input is needed.
        app = ReviewApp.__new__(ReviewApp)
        app.canvas = Mock()
        app.canvas.canvasx.side_effect = lambda x: x + 100
        app.canvas.canvasy.side_effect = lambda y: y + 60
        app.page_layout = [{"x0": 0, "y0": 0, "height": 1684}]
        app.busy = False
        app.UI_SCALE = 1
        app.zoom = 2
        app.doc = self.doc
        app.session = canvas_session(ReviewRecord("sample", "sample", "sample.pdf"))
        app.root = Mock()
        app._selection_menu = Mock()
        app._selection_menu.winfo_manager.return_value = ""
        app._comment_items = {}
        app._preview = Mock()
        app.editor = Mock(read_input=None)
        app._show_selection_menu = Mock()
        app._selection_photos = []
        app._text_page = app._page_text = None
        app._text_cache = PageTextCache(app.doc)
        app._open_comment_dialog = Mock()
        app._draw_range = Mock()

        def drag(x0, x1):
            app._on_canvas_button_press(SimpleNamespace(x=x0, y=170))
            app._on_canvas_button_release(SimpleNamespace(x=x1, y=170, x_root=x1, y_root=170))

        drag(168, 168)
        app._open_comment_dialog.assert_called_once_with(0, 134, 115)
        self.assertIsNone(app._page_text)
        drag(0, 30)
        app.canvas.scan_dragto.assert_called_once()
        app._show_selection_menu.assert_not_called()
        drag(168, 280)
        app._show_selection_menu.assert_called_once_with(280, 170)
        app._comment_selection()
        self.assertEqual(app._open_comment_dialog.call_args.kwargs["selection"].text, "予想される")
        self.assertIsNone(app._selection)
        app.canvas.scan_dragto.assert_called_once()
