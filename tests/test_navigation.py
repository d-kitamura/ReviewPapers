"""Navigation is transient, independent of review edits and saved positions."""

from copy import deepcopy
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz
from PIL import Image

from packages.review import preview
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, new_comment_pin
from packages.review.search import Source, find_all, selection_query
from packages.review.viewstate import ViewHistory, ViewState, Visit


class NavigationTests(unittest.TestCase):
    def test_query_preserves_spelling_and_matches_line_wraps(self):
        for original, expected in [("分離\n行列", "分離行列"), ("Fig.\n2.3", "Fig. 2.3"),
                                   ("NMF\n法", "NMF 法"), ("α\nβ", "α β"),
                                   ("ＡＢＣ", "ＡＢＣ"), ("", "")]:
            self.assertEqual(selection_query(original), expected)
            if expected:
                self.assertTrue(find_all(expected, [Source(0, original)]))

    def test_jumps_are_grouped_and_forward_branch_is_replaced(self):
        h = ViewHistory()
        a, b, c, d = [Visit(ViewState(i, 10, i * 2, 125)) for i in range(4)]
        h.record(a, b, "search")
        h.record(b, c, "search")
        h.finish("search")
        h.record(c, d, "search")
        self.assertEqual(h.move(d, forward=False), c)
        self.assertEqual(h.move(c, forward=False), a)
        self.assertIsNone(h.move(a, forward=False))
        self.assertEqual(h.move(a, forward=True), c)
        h.record(c, b)
        self.assertIsNone(h.move(b, forward=True))
        h.record(b, d, "list")
        h.record(d, b, "list")
        self.assertEqual(h.move(b, forward=False), c)


class NavigationWindowTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        try:
            self.root = root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.attributes("-alpha", 0)
        self.errors = []
        root.report_callback_exception = lambda _, error, tb: self.errors.append(error)
        app = self.app = ReviewApp(root)
        root.geometry("1150x790+15+15")
        self.addCleanup(self.close)
        with fitz.open() as doc:
            for width in (600, 550, 600, 600, 500):
                page = doc.new_page(width=width, height=820)
                page.insert_text((100, 104), "分離行列の定義", fontname="japan", fontsize=15)
            doc.new_page(width=600, height=60)
            self.first = new_comment_pin(0, 180, 220, "全文\n" + "長い指摘です。" * 75 + "末尾")
            self.second = new_comment_pin(2, 430, 300, "見直す $x_1$")
            self.third = new_comment_pin(4, 270, 215, "未完の式 $x")
            notes = [self.first, self.second, self.third]
            record = ReviewRecord("test", "test", "sample.pdf", comments=notes)
            self.original = deepcopy(record)
            app._start(Project(doc.tobytes(), record))
        self.wait(lambda: app.page_layout and app._resize_after_id is None)
        app.canvas.focus_force()
        root.update()

    def close(self):
        self.app._cancel_resize()
        self.app.doc.close()
        self.root.destroy()
        if self.errors:
            raise self.errors[0]

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors.pop(0)
            if condition():
                return
            time.sleep(.012)
        self.fail("Timed out waiting for Tk")

    def key(self, widget, key):
        widget.focus_force()
        self.root.update()
        widget.event_generate(key)
        self.root.update()

    def select_word(self):
        app = self.app
        c = app.canvas
        box = app.page_layout[3]
        chars = app._text_for(3).lines[0].chars
        for event, i in (("<ButtonPress-1>", 0), ("<ButtonRelease-1>", 2)):
            rect = chars[i].box
            c.event_generate(event, x=round(box["x0"] + (rect.x0 + rect.x1) / 2 * app.zoom - c.canvasx(0)),
                             y=round(box["y0"] + (rect.y0 + rect.y1) / 2 * app.zoom - c.canvasy(0)))
            self.root.update()
        self.assertEqual(app._selection.text, "分離行")
        self.key(app._selection_menu, "<Shift-Right>")
        self.assertEqual(app._selection.text, "分離行列")

    def test_selection_and_search_group_restore_origin_without_editing(self):
        app = self.app
        app._go_to_page(3)
        self.root.update()
        origin = app._current_view()
        self.select_word()
        self.key(app._selection_menu, "<Control-f>")
        bar = app.search
        self.assertIsNone(app._selection)
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(bar.query.get(), "分離行列")
        self.wait(lambda: len(bar.hits) == 5)
        self.assertEqual(bar.active.source.page, 0)
        self.key(bar.entry, "<Return>")
        self.key(bar.entry, "<F3>")
        self.assertEqual(bar.active.source.page, 2)
        target = app._current_view()
        self.key(bar.entry, "<Alt-Left>")
        self.assertEqual(app._current_view(), origin)
        self.assertEqual(bar.query.get(), "分離行列")
        self.key(bar.entry, "<Alt-Right>")
        self.assertEqual(app._current_view(), target)
        self.key(bar.entry, "<Escape>")
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app._current_view(), origin)
        self.assertEqual(app.record, self.original)
        self.assertFalse(app.dirty)
        self.assertFalse(app.history.available(False))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "work.rps"
            app.project.save(path)
            with ZipFile(path) as saved:
                self.assertEqual(set(json.loads(saved.read("review.json"))), {"version", "record"})
            self.assertEqual(Project.load(path).record, self.original)

    def test_selection_replaces_previous_query_when_search_already_open(self):
        app = self.app
        app._open_search()
        bar = app.search
        bar.scope.current(2)
        bar.query.set("見直す")
        self.wait(lambda: bar.active)
        app._go_to_page(3)
        self.root.update()
        self.select_word()
        self.key(app._selection_menu, "<Control-f>")
        self.wait(lambda: len(bar.hits) == 5)
        self.assertEqual(bar.scope.current(), 0)
        self.assertEqual(bar.query.get(), "分離行列")
        self.key(bar.entry, "<Alt-Left>")
        self.assertEqual(app._current_view().page, 3)

    def test_page_navigation_restores_zoom_horizontal_offset_and_short_page(self):
        app = self.app
        app._zoom_center(200)
        self.wait(lambda: not app._resize_after_id)
        app.canvas.xview_moveto(.21)
        app.canvas.yview_moveto(.31)
        self.root.update()
        before = app._current_view()
        self.key(app.canvas, "<Control-g>")
        entry = app.picker.entry
        entry.delete(0, "end")
        entry.insert("end", "６")
        self.key(entry, "<Return>")
        self.assertEqual(app.page_index, 5)
        app._zoom_center(100)
        self.wait(lambda: not app._resize_after_id)
        after = app._current_view()
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app._current_view(), before)
        self.key(app.canvas, "<Alt-Right>")
        self.assertEqual(app._current_view(), after)
        self.assertFalse(app.dirty)

    def test_late_search_results_do_not_steal_navigation(self):
        app = self.app
        app._go_to_page(2)
        app._open_search()
        bar = app.search
        bar.query.set("分離行列")
        app._go_to_page(4)
        self.wait(lambda: len(bar.hits) == 5)
        self.assertEqual(app.page_index, 4)
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app.page_index, 2)
        app._go_to_page(5)
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app.page_index, 2)
        self.key(app.canvas, "<Alt-Right>")
        self.assertEqual(app.page_index, 5)

    def assert_visible_marker(self, pin_id):
        app = self.app
        canvas = app.canvas
        self.assertEqual(app._listed_pin, pin_id)
        left, top, right, bottom = canvas.coords("listed")
        self.assertGreaterEqual(left, canvas.canvasx(0))
        self.assertLessEqual(right, canvas.canvasx(canvas.winfo_width()))
        self.assertGreaterEqual(top, canvas.canvasy(0))
        self.assertLessEqual(bottom, canvas.canvasy(canvas.winfo_height()))
        pin = app._comment_at((left + right) / 2 - canvas.canvasx(0),
                              (top + bottom) / 2 - canvas.canvasy(0))
        self.assertEqual(pin.id, pin_id)

    def show_list(self):
        self.app._show_comment_window()
        listing = self.app.comment_list
        listing.window.attributes("-alpha", 0)
        self.root.update()
        listing.tree.focus_force()
        self.root.update()
        return listing

    def test_click_arrow_browse_enter_edit_and_back(self):
        app = self.app
        app._go_to_page(1)
        origin = app._current_view()
        listing = self.show_list()
        tree = listing.tree
        x, y, w, h = tree.bbox(self.first.id)
        with patch.object(app.editor, "open") as edit:
            for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                tree.event_generate(event, x=x+20, y=y+h//2)
                self.root.update()
            self.assertEqual(listing.body.get("1.0", "end-1c"), self.first.text)
            self.assertEqual(str(listing.body["state"]), "disabled")
            self.assertTrue(app.canvas.find_withtag("listed"))
            self.key(tree, "<Down>")
            self.assertEqual(tree.selection(), (self.second.id,))
            self.assert_visible_marker(self.second.id)
            self.key(tree, "<Down>")
            self.assertEqual(listing.body.get("1.0", "end-1c"), self.third.text)
            self.assertEqual(app._listed_pin, self.third.id)
            edit.assert_not_called()
            self.assert_visible_marker(self.third.id)
            target = app._current_view()
            self.key(tree, "<Alt-Left>")
            self.assertEqual(app._current_view(), origin)
            self.assertFalse(app.canvas.find_withtag("listed"))
            self.key(tree, "<Alt-Right>")
            self.assertEqual(app._current_view(), target)
            self.key(tree, "<Up>")
            self.assertEqual(tree.selection(), (self.second.id,))
            self.key(tree, "<Return>")
            edit.assert_called_once()
            self.assertIs(edit.call_args.args[1], self.second)
        self.assertEqual(listing.window.state(), "withdrawn")
        self.assertFalse(app.canvas.find_withtag("listed"))
        self.assertFalse(app.dirty)

    def test_double_click_uses_first_press_even_if_list_scrolls(self):
        listing = self.show_list()
        tree = listing.tree
        x, y, _, height = tree.bbox(self.first.id)
        # Simulate the scroll that ttk's "see" applies on the first press
        # when the last visible row is only partially inside the viewport.
        with patch.object(listing, "edit") as edit:
            for i in range(2):
                for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                    tree.event_generate(event, x=x+20, y=y+height//2, time=1000+i*80)
                    self.root.update()
                if not i:
                    self.assertEqual(tree.selection(), (self.first.id,))
                    tree.move(self.second.id, "", 0)
                    self.root.update()
                    self.assertEqual(tree.identify_row(y+height//2), self.second.id)
            edit.assert_called_once_with(self.first.id)

    def test_double_click_on_blank_space_does_not_edit_previous_row(self):
        listing = self.show_list()
        tree = listing.tree
        tree.selection_set(self.first.id)
        self.root.update()
        tree.detach(self.second.id, self.third.id)
        self.root.update()
        self.assertFalse(tree.identify_row(tree.winfo_height()-1))
        with patch.object(listing, "edit") as edit:
            for i in range(2):
                for event in ("<ButtonPress-1>", "<ButtonRelease-1>"):
                    tree.event_generate(event, x=20, y=tree.winfo_height()-1, time=1000+i*80)
                    self.root.update()
            edit.assert_not_called()
        self.assertEqual(listing.window.state(), "normal")

    def test_keyboard_only_browsing_from_an_unselected_list(self):
        app = self.app
        app._go_to_page(1)
        origin = app._current_view()
        listing = self.show_list()
        self.assertEqual(app._current_view(), origin)
        self.assertFalse(listing.tree.selection())
        self.key(listing.tree, "<Down>")
        self.assertEqual(listing.tree.selection(), (self.first.id,))
        self.assert_visible_marker(self.first.id)
        self.key(listing.tree, "<Escape>")
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app._current_view(), origin)

    def test_preview_formula_replacement_and_close(self):
        app = self.app
        listing = self.show_list()
        with patch.object(preview.pdfworker, "run", lambda f, *a: f(*a)), \
                patch.object(preview.texrender, "render_formula_image",
                             return_value=Image.new("RGB", (56, 16), "white")):
            listing.tree.selection_set(self.second.id)
            self.wait(lambda: len(listing.body.image_names()) == 1)
            listing.tree.selection_set(self.first.id)
            self.root.update()
            self.assertFalse(listing.body.image_names())
            self.assertEqual(listing.body.get("1.0", "end-1c"), self.first.text)
            listing.tree.selection_set(self.second.id)
            self.root.update()
            self.key(listing.tree, "<Escape>")
            self.assertIsNone(listing._previews._timer)
            self.assertFalse(app.canvas.find_withtag("listed"))
            self.assertFalse(app.dirty)

    def test_search_and_browse_have_only_one_outline_and_jump_group_each(self):
        app = self.app
        app._go_to_page(3)
        origin = app._current_view()
        app._open_search()
        app.search.query.set("分離行列")
        self.wait(lambda: bool(app.search.hits))
        found = app._current_view()
        listing = self.show_list()
        listing.tree.selection_set(self.third.id)
        self.root.update()
        self.assertFalse(app.canvas.find_withtag("search"))
        self.assert_visible_marker(self.third.id)
        self.key(listing.tree, "<Alt-Left>")
        self.assertEqual(app._current_view(), found)
        self.assertTrue(app.canvas.find_withtag("search"))
        self.assertFalse(app.canvas.find_withtag("listed"))
        self.key(listing.tree, "<Alt-Left>")
        self.assertEqual(app._current_view(), origin)

    def test_undo_delete_refresh_by_id_and_busy_guard(self):
        app = self.app
        listing = self.show_list()
        tree = listing.tree
        tree.selection_set(self.third.id)
        self.root.update()
        app.session.change(self.first, None)
        app._changed()
        self.root.update()
        self.assertEqual(tree.selection(), (self.third.id,))
        self.assertEqual(tree.set(self.third.id, "no"), "2")
        app._move_history(False)
        self.root.update()
        self.assertEqual(tree.set(self.third.id, "no"), "3")
        app.session.change(self.third, None)
        app._changed()
        self.root.update()
        self.assertEqual(listing.body.get("1.0", "end-1c"), "")
        self.assertFalse(app.canvas.find_withtag("listed"))
        before = app._current_view()
        app.busy = True
        tree.selection_set(self.first.id)
        self.root.update()
        self.assertFalse(tree.selection())
        self.assertEqual(app._current_view(), before)
