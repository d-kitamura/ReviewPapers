"""Canvas gestures, legacy selections and their published positions."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch
from zipfile import ZipFile

import fitz

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.reportpdf import HIGHLIGHT_FILL_OPACITY
from packages.review.selection import PageText, selection_anchor


def manuscript():
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=820)
        for y, text in [(120, "ということが予想される．"), (142, "次の行の予想される．")]:
            page.insert_text((90, y), text, fontname="japan", fontsize=12)
        return doc.tobytes()


class EndpointTests(unittest.TestCase):
    def setUp(self):
        doc = fitz.open(stream=manuscript(), filetype="pdf")
        self.addCleanup(doc.close)
        self.page = doc[0]

    def test_roundtrip_repeated_words_single_character_multiline_and_rotation(self):
        for rotation in (0, 90, 180, 270):
            self.page.set_rotation(rotation)
            text = PageText(self.page)
            for start, end in [((0, 6), (0, 10)), ((1, 4), (1, 8)),
                               ((1, 4), (1, 4)), ((0, 6), (1, 4))]:
                chosen = text.select(end, start)
                self.assertEqual(text.endpoints(chosen), (start, end))
                self.assertIsNone(text.endpoints(replace(chosen, text="違う")))

    def test_ambiguous_text_layer_has_no_handles(self):
        text = PageText(self.page)
        chosen = text.select((0, 6), (0, 10))
        text.lines.append(text.lines[0])
        self.assertIsNone(text.endpoints(chosen))

    def test_step_whitespace_interleaved_columns_and_page_limit(self):
        for i in range(3):
            for x in (90, 320):
                self.page.insert_text((x, 180 + i * 20), "a b", fontsize=12)
        text = PageText(self.page)
        self.assertEqual(text.step((2, 0), 1), (2, 2))
        self.assertEqual(text.step((2, 2), 1), (4, 0))
        self.assertEqual(text.step((4, 0), -1), (2, 2))
        self.assertEqual(text.step((0, 0), -1), (0, 0))
        self.assertEqual(text.step((7, 2), 1), (7, 2))


class GestureTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0)
        self.errors = []
        root.report_callback_exception = lambda _, error, tb: self.errors.append(error)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        pdf = self.folder / "sample.pdf"
        pdf.write_bytes(manuscript())
        project = Project.from_pdf(pdf)
        with project.open_document() as doc:
            selection = PageText(doc[0]).select((0, 6), (0, 10))
        project.record.comments = [
            new_comment_pin(0, 42, 50, "分かる", selection, "green"),
            new_comment_pin(0, 270, 90, r"$\bm{x}$", color="pink"),
        ]
        self.saved = pdf.with_suffix(".rps")
        project.save(self.saved)
        self.app = app = ReviewApp(root)
        app._start(Project.load(self.saved))
        self.addCleanup(app.doc.close)
        self.addCleanup(app._preview.hide)
        app.editor.open = Mock()
        self.note, self.pin = app.record.comments
        root.update()
        if app._resize_after_id:
            root.after_cancel(app._resize_after_id)
            app._resize_after_id = None
        app._rebuild_page_layout()
        app.canvas.focus_force()
        root.update()
        self.addCleanup(self.clear_timers)

    def clear_timers(self):
        if self.app._resize_after_id:
            self.root.after_cancel(self.app._resize_after_id)
        self.assertFalse(self.errors)

    def event(self, x, y):
        canvas = self.app.canvas
        return SimpleNamespace(x=round(x - canvas.canvasx(0)), y=round(y - canvas.canvasy(0)))

    def point(self, x, y):
        box = self.app.page_layout[0]
        return self.event(box["x0"] + x * self.app.zoom, box["y0"] + y * self.app.zoom)

    def char(self, index, row=0):
        b = self.app._text_for(0).lines[row].chars[index].box
        return self.point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)

    def offset(self, start, dx=0, dy=0):
        return SimpleNamespace(x=start.x + round(dx * self.app.zoom),
                               y=start.y + round(dy * self.app.zoom))

    def grip(self, side):
        app = self.app
        app._on_hover(self.char(7))
        self.assertEqual(len(app._handles.centers), 2)
        event = self.event(*app._handles.centers[side])
        app._on_hover(event)
        self.assertEqual(app.canvas.cget("cursor"), "sb_h_double_arrow")
        return event

    def drag(self, start, end):
        self.app._on_canvas_button_press(start)
        self.app._on_canvas_button_release(end)

    def test_hidden_list_defers_changes_and_reopens_with_current_rows(self):
        app = self.app
        app._show_comment_window()
        listing = app.comment_list
        tree = listing.tree
        self.assertEqual(len(tree.get_children()), 2)
        with patch.object(listing, "refresh", wraps=listing.refresh) as refresh:
            tree.selection_set(self.note.id)
            listing._choose(None)
            commit = app.editor.open.call_args.args[-2]
            commit("修正後", "pink")
            app.session.change(self.pin, None)
            app._changed()
            self.assertIn("1", app.list_button["text"])
            app._move_history(False)
            app._move_history(True)
            refresh.assert_not_called()
            app._show_comment_window()
            refresh.assert_called_once()
            self.assertEqual(tree.get_children(), (self.note.id,))
            self.assertEqual(tree.item(self.note.id, "values")[-1], "修正後")
            listing.window.withdraw()
            app._show_comment_window()
            refresh.assert_called_once()
            app._move_history(False)
            self.assertEqual(len(tree.get_children()), 2)
            self.assertEqual(refresh.call_count, 2)

    def press_key(self, key):
        self.root.update()
        self.app._selection_menu.event_generate(key)
        self.root.update()

    def test_shift_arrows_and_enter_on_actual_button(self):
        app = self.app
        self.drag(self.char(6), self.char(11))
        self.assertEqual(app._selection.text, "予想される．")
        self.press_key("<Shift-Left>")
        self.assertEqual(app._selection.text, "予想される")
        self.assertEqual(app._pending_range.start, (0, 6))
        self.assertIs(self.root.grab_current(), app._selection_menu)
        self.press_key("<Return>")
        app.editor.open.assert_called_once()
        self.assertEqual(app.editor.open.call_args.args[2].text, "予想される")
        self.assertIsNone(self.root.grab_current())
        self.assertFalse(app.dirty)

    def test_reverse_shift_wrap_and_escape(self):
        app = self.app
        self.drag(self.char(10), self.char(5))
        self.press_key("<Shift-Right>")
        self.assertEqual(app._selection.text, "予想される")
        self.press_key("<Escape>")
        self.assertIsNone(app._selection)
        self.drag(self.char(10), self.char(11))
        self.press_key("<Shift-Right>")
        self.assertEqual(app._selection.text, "る．\n次")
        self.press_key("<Shift-Left>")
        self.assertEqual(app._selection.text, "る．")
        self.press_key("<Escape>")
        self.assertIsNone(self.root.grab_current())
        app.editor.open.assert_not_called()

    def test_drag_reuses_displayed_number_until_drop(self):
        app = self.app
        # Move the first pin below the selected text, then drag its range handle.
        # The two pins change order only when the first drag is committed.
        start, end = self.point(270, 90), self.point(170, 190)
        app._on_canvas_button_press(start)
        with patch.object(type(self.pin), "reading_position", new_callable=PropertyMock,
                          side_effect=AssertionError("unexpected sort during drag")):
            app._on_canvas_b1_motion(end)
        self.assertEqual(app._pin_drag.number, 1)
        app._on_canvas_button_release(end)
        self.assertEqual(app._pin_layout.number_for(self.pin), 2)
        start = self.grip(1)
        app._on_canvas_button_press(start)
        app._on_canvas_b1_motion(self.offset(start, -24))
        self.assertEqual(app._pin_drag.number, 1)
        app._on_canvas_button_release(self.offset(start, -24))

    def test_point_preview_one_undo_redo_and_click(self):
        app = self.app
        original = replace(self.pin)
        start = self.point(270, 90)
        app._on_hover(start)
        self.assertEqual(app.canvas.cget("cursor"), "fleur")
        self.drag(start, self.offset(start, 1))
        self.assertIs(app.editor.open.call_args.args[1], self.pin)
        app.editor.open.reset_mock()
        app._on_canvas_button_press(start)
        app._on_canvas_b1_motion(self.point(150, 180))
        self.assertEqual(self.pin, original)
        self.assertFalse(app.dirty)
        self.assertEqual(len(app.canvas.find_withtag("selection")), 2)
        app._on_canvas_button_release(self.point(170, 190))
        app.editor.open.assert_not_called()
        moved = replace(self.pin)
        self.assertAlmostEqual(moved.pdf_x, 170, delta=1)
        self.assertAlmostEqual(moved.pdf_y, 190, delta=1)
        self.assertEqual(replace(moved, pdf_x=270, pdf_y=90), original)
        app._move_history(False)
        self.assertFalse(app.dirty)
        self.assertEqual(self.pin, original)
        app._move_history(True)
        self.assertEqual(self.pin, moved)

    def test_escape_outside_and_blur_do_not_commit(self):
        app = self.app
        original = replace(self.note)
        for cancel in ("escape", "outside", "blur"):
            start = self.grip(1)
            app._on_canvas_button_press(start)
            end = self.offset(start, -24)
            app._on_canvas_b1_motion(end)
            self.assertEqual(app._pin_drag.candidate.selection.text, "予想さ")
            if cancel == "escape":
                app.canvas.event_generate("<Escape>")
                self.root.update()
            elif cancel == "blur":
                app.canvas.event_generate("<FocusOut>")
            else:
                end = self.point(-10, 100)
            app._on_canvas_button_release(end)
            self.assertEqual(self.note, original)
            self.assertFalse(app.dirty)
            self.assertIsNone(app._gesture)
            self.assertFalse(app.canvas.find_withtag("selection"))
        app.editor.open.assert_not_called()

    def test_both_grips_after_zoom_scroll_one_character_and_noop(self):
        app = self.app
        app._zoom_at(150, 0, 0)
        app.canvas.xview_scroll(60, "units")
        app.canvas.yview_scroll(60, "units")
        original = replace(self.note)
        start = self.grip(0)
        self.drag(start, start)
        app.editor.open.assert_not_called()
        self.assertFalse(app.dirty)
        self.drag(start, self.offset(start, -12))
        self.assertEqual(self.note.selection.text, "が予想される")
        self.assertEqual((self.note.pdf_x, self.note.pdf_y), selection_anchor(self.note.selection))
        start = self.grip(1)
        self.drag(start, self.offset(start, -90))
        self.assertEqual(self.note.selection.text, "が")
        app._on_hover(self.char(5))
        for side, center in enumerate(app._handles.centers):
            self.assertEqual(app._handles.hit(*center), side)
        app._move_history(False)
        self.assertEqual(self.note.selection.text, "が予想される")
        app._move_history(False)
        self.assertEqual(self.note, original)
        self.assertFalse(app.dirty)

    def test_pointer_can_reach_grip_and_drag_body_still_reselects(self):
        app = self.app
        app._on_hover(self.char(7))
        x, y = app._handles.centers[1]
        app._on_hover(self.event(x, y - 1.6 * app._handles.radius))
        self.assertIsNotNone(app._handles)
        app._on_hover(self.event(x, y))
        self.assertEqual(app.canvas.cget("cursor"), "sb_h_double_arrow")
        app._on_hover(self.point(360, 180))
        self.assertIsNone(app._handles)
        app._on_hover(self.char(7))
        self.drag(self.char(7), self.char(9))
        self.assertEqual(app._selection.text, "想され")
        self.assertIsNone(app._handles)
        self.press_key("<Escape>")
        self.assertFalse(app.dirty)

    def test_moved_point_over_text_does_not_select_or_steal_click(self):
        app = self.app
        self.drag(self.point(270, 90), self.char(7))
        self.assertIs(app._comment_at(self.char(7).x, self.char(7).y), self.pin)
        self.drag(self.char(7), self.point(264, 145))
        self.assertIsNone(app._selection)
        self.assertAlmostEqual(self.pin.pdf_y, 145, delta=1)
        app.editor.open.assert_not_called()
        app._move_history(False)
        self.assertAlmostEqual(self.pin.pdf_y, 115, delta=2)

    def test_multiline_saved_and_published_with_correct_destinations(self):
        app = self.app
        before = self.saved.read_bytes()
        self.drag(self.point(270, 90), self.point(280, 175))
        start = self.grip(1)
        self.drag(start, self.offset(start, -108, 22))
        self.assertEqual(self.note.selection.text, "予想される．\n次の")
        updated = self.folder / "updated.rps"
        app.project.save(updated)
        with ZipFile(updated) as z:
            self.assertEqual(json.loads(z.read("review.json"))["version"], 1)
        again = Project.load(updated)
        self.assertEqual(self.saved.read_bytes(), before)
        self.assertEqual(again.pdf, Project.load(self.saved).pdf)
        self.assertEqual(again.record, app.record)
        self.assertEqual(again.record.comments[1].text, r"$\bm{x}$")
        # Keep this test independent of the developer's TeX cache.
        again.record.comments[1].text = "Fig. 2.3"
        target = self.folder / "published.pdf"
        again.publish(target, two_up=False)
        with fitz.open(target) as doc:
            self.assertEqual(len(doc[1].get_links()), 2)
            for pin in app.record.comments:
                self.assertTrue(any(app._pin_layout.centers[pin.id] in link["from"]
                                    and link["page"] == 1 for link in doc[0].get_links()))
            rects = [d["rect"] for d in doc[0].get_drawings()
                     if abs(d["fill_opacity"] - HIGHLIGHT_FILL_OPACITY) < 1e-5]
            self.assertEqual(len(rects), 2)
            for actual, expected in zip(rects, self.note.selection.rects):
                for a, b in zip(actual, expected):
                    self.assertAlmostEqual(a, b, places=3)
