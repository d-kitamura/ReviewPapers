"""Navigation is transient, independent of review edits and saved positions."""

from copy import deepcopy
from datetime import datetime
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz
from PIL import Image

from packages.review import preview
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.originalview import OriginalText
from packages.review.record import COLORS, ReviewRecord, TextSelection, new_comment_pin
from review_support import descendants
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
        self.assertEqual(h.next_visit(b, forward=False), c)
        self.assertEqual(h.next_visit(b, forward=False), c)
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

    def test_space_is_local_to_the_canvas_and_survives_new_page_items(self):
        app = self.app
        c = app.canvas
        self.key(c, "<KeyPress-space>")
        self.assertTrue(app._marks_hidden)
        app._go_to_page(2)
        app._zoom_center(125)
        self.root.update()
        pins = c.find_withtag("pin")
        self.assertTrue(pins)
        self.assertTrue(all(c.itemcget(i, "state") == "hidden" for i in pins))
        app._open_search()
        self.root.update()
        self.assertFalse(app._marks_hidden)
        self.assertTrue(all(c.itemcget(i, "state") == "normal" for i in c.find_withtag("pin")))
        self.key(app.search.entry, "<KeyPress-space>")
        self.assertFalse(app._marks_hidden)
        self.key(app.search.entry, "<Escape>")
        self.key(c, "<KeyPress-space>")
        app._on_workspace_hidden(type("Unmap", (), {"widget": self.root})())
        self.assertFalse(app._marks_hidden)
        self.assertFalse(app.dirty)

    def test_footer_shows_actual_jumps_and_defers_to_saving_and_export(self):
        app = self.app
        app._on_leave(None)
        self.assertIn("クリックで追加", app.status["text"])
        app._go_to_page(3)
        self.root.update()
        self.assertIn("Alt＋← で p. 1 に戻る", app.status["text"])
        app._go_to_page(5)
        self.root.update()
        self.key(app.canvas, "<Alt-Left>")
        self.assertIn("Alt＋→ で p. 6 に進む", app.status["text"])
        self.key(app.canvas, "<Alt-Right>")
        self.assertEqual(app.page_index, 5)
        app._zoom_center(150)
        self.assertIn("Ctrl＋0", app.status["text"])
        app.busy = True
        app._message("保存中")
        app._hint()
        self.assertEqual(app.status["text"], "保存中")
        app.busy = False
        app._published(Path("sample.pdf"))
        app._on_leave(None)
        app._hint()
        self.assertTrue(app.export_status.winfo_manager())
        app._changed()
        self.root.update()
        self.assertFalse(app.export_status.winfo_ismapped())
        self.assertIn("Ctrl＋0", app.status["text"])

    def test_back_hint_matches_page_label_when_two_sheets_are_visible(self):
        app = self.app
        box = app.page_layout[0]
        app.canvas.yview_scroll(round(box["height"] - 80), "units")
        self.root.update()
        self.assertEqual(app._current_view().page, 0)
        self.assertEqual(app.page_index, 1)
        app._go_to_page(3)
        self.assertIn("p. 2 に戻る", app.status["text"])
        self.key(app.canvas, "<Alt-Left>")
        self.assertEqual(app.page_index, 1)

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
        self.assertIn("Alt＋← で p. 4 に戻る", app.status["text"])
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

    def test_creation_column_resizes_and_selected_date_follows_id(self):
        self.first.created_at = datetime.fromisoformat("2026-12-31T23:59:41+09:00")
        self.second.created_at = datetime.fromisoformat("2027-01-01T00:03:05+09:00")
        listing = self.show_list()
        tree = listing.tree
        self.assertEqual(tree.set(self.first.id, "created"), "12/31 23:59")
        self.assertEqual(tree.set(self.third.id, "created"), "")
        tree.selection_set(self.second.id)
        self.root.update()
        self.assertEqual(listing.created["text"], "作成　2027/01/01 00:03")
        for width, visible in ((420, False), (670, True)):
            listing.window.geometry(f"{round(width * listing.scale)}x{round(420 * listing.scale)}")
            self.root.update()
            self.assertEqual(bool(tree.bbox(self.second.id, "created")), visible)
            self.assertEqual(listing.created["text"], "作成　2027/01/01 00:03")
            self.assertGreaterEqual(listing.created.winfo_width(), listing.created.winfo_reqwidth())
        tree.selection_set(self.third.id)
        self.root.update()
        self.assertEqual(listing.created["text"], "")
        tree.selection_set(self.first.id)
        self.root.update()
        self.assertIn("2026/12/31", listing.created["text"])
        listing.clear_selection()
        self.assertEqual(listing.created["text"], "")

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
            edit.assert_called_once()
            self.assertEqual(edit.call_args.args[0], self.first.id)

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

    def open_row(self, listing, pin):
        listing.tree.selection_set(pin.id)
        self.root.update()
        self.key(listing.tree, "<Return>")
        dialog = self.app.editor._active
        self.assertIsNotNone(dialog)
        dialog.attributes("-alpha", 0)
        self.root.update()
        self.assertEqual(listing.window.state(), "withdrawn")
        self.assertEqual(self.app.editor.read_input(), (pin.text, pin.color))
        return {w["text"]: w for w in descendants(dialog) if isinstance(w, ttk.Button)}

    def filter_rows(self, listing, color=None):
        combo = listing.filter
        combo.current(list(COLORS).index(color) + 1 if color else 0)
        combo.event_generate("<<ComboboxSelected>>")
        self.root.update()

    def test_editor_returns_to_same_scroll_and_arrow_continues(self):
        app = self.app
        pins = [new_comment_pin(i // 24, 80, 40 + i % 24 * 25, f"指摘{i}") for i in range(106)]
        app.record.comments[:] = pins
        app._changed()
        listing = self.show_list()
        tree = listing.tree
        tree.yview_moveto(60 / len(pins))
        self.root.update()
        top = tree.yview()[0]
        pin = pins[61]
        actions = self.open_row(listing, pin)
        actions["キャンセル"].invoke()
        self.root.update()
        self.assertEqual(listing.window.state(), "normal")
        self.assertEqual(tree.selection(), (pin.id,))
        self.assertEqual(tree.yview()[0], top)
        self.assertIs(self.root.focus_get(), tree)
        self.assertFalse(app.dirty)
        tree.event_generate("<Down>")
        self.root.update()
        self.assertEqual(tree.selection(), (pins[62].id,))
        actions = self.open_row(listing, pins[62])
        field = next(w for w in descendants(app.editor._active)
                     if isinstance(w, tk.Text) and str(w["state"]) == "normal")
        field.insert("end", " 修正")
        actions["変更を反映"].invoke()
        self.root.update()
        self.assertEqual(tree.yview()[0], top)
        self.assertEqual(tree.focus(), pins[62].id)
        self.assertEqual(listing.body.get("1.0", "end-1c"), "指摘62 修正")
        self.assertEqual(app._listed_pin, pins[62].id)
        self.assertTrue(app.dirty)

    def test_delete_returns_to_next_then_previous_then_empty(self):
        self.second.text = "中央"
        listing = self.show_list()
        with patch("packages.review.editor.messagebox.askyesno", return_value=True):
            for pin, target in [(self.second, self.third), (self.third, self.first),
                                (self.first, None)]:
                self.open_row(listing, pin)["削除"].invoke()
                self.root.update()
                self.assertEqual(listing.window.state(), "normal")
                self.assertEqual(listing.tree.selection(), (target.id,) if target else ())
                self.assertEqual(self.app._listed_pin, target.id if target else None)
        self.assertIn("まだコメントがありません", listing.caption["text"])
        self.assertEqual(listing.body.get("1.0", "end-1c"), "")

    def test_direct_editor_does_not_reopen_list_after_cancel(self):
        listing = self.show_list()
        actions = self.open_row(listing, self.first)
        actions["キャンセル"].invoke()
        self.root.update()
        listing.hide()
        self.app._edit_pin(self.third.id)
        dialog = self.app.editor._active
        dialog.attributes("-alpha", 0)
        self.root.update()
        self.assertFalse(any(isinstance(w, OriginalText) for w in descendants(dialog)))
        next(w for w in descendants(dialog) if isinstance(w, ttk.Button)
             and w["text"] == "キャンセル").invoke()
        self.root.update()
        self.assertEqual(listing.window.state(), "withdrawn")
        self.assertFalse(self.app.dirty)

    def test_color_filter_keeps_document_numbers_without_changing_project(self):
        app = self.app
        pins = [new_comment_pin(0, 50, 100 + i * 40, key, color=key)
                for i, key in enumerate(COLORS)]
        app.record.comments[:] = list(reversed(pins))
        app._changed()
        original = deepcopy(app.record)
        listing = self.show_list()
        tree = listing.tree
        for index, pin in enumerate(pins, start=1):
            self.filter_rows(listing, pin.color)
            self.assertEqual(tree.get_children(), (pin.id,))
            self.assertEqual(tree.set(pin.id, "no"), str(index))
            self.assertEqual(tree.item(pin.id, "text").strip(), COLORS[pin.color][0])
            self.assertIn(str(listing._swatches[pin.color]), tree.item(pin.id, "image"))
            self.assertIn("1 / 6", listing.count["text"])
            self.key(tree, "<Down>")
            self.assertEqual(app._listed_pin, pin.id)
            self.assertEqual(app.record, original)
            self.assertEqual(len(app._pin_layout.centers), 6)
        self.filter_rows(listing)
        self.assertEqual(tree.get_children(), tuple(p.id for p in pins))
        self.assertEqual(tree.selection(), (pins[-1].id,))
        self.assertFalse(app.dirty)

    def test_filter_recolor_and_undo_preserve_scope(self):
        self.second.color = "blue"
        listing = self.show_list()
        self.filter_rows(listing, "yellow")
        self.assertEqual(listing.tree.get_children(), (self.first.id, self.third.id))
        self.assertEqual(listing.tree.set(self.third.id, "no"), "3")
        for pin, expected in ((self.first, (self.third.id,)), (self.third, ())):
            actions = self.open_row(listing, pin)
            next(w for w in descendants(self.app.editor._active)
                 if isinstance(w, tk.Radiobutton) and str(w["value"]) == "blue").invoke()
            actions["変更を反映"].invoke()
            self.root.update()
            self.assertEqual(listing.tree.selection(), expected)
            self.assertEqual(listing.filter.get(), "黄")
        self.assertIn("この色", listing.caption["text"])
        self.assertFalse(self.app.canvas.find_withtag("listed"))
        self.key(listing.tree, "<Control-z>")
        self.assertEqual(listing.tree.get_children(), (self.third.id,))
        self.key(listing.tree, "<Control-y>")
        self.assertFalse(listing.tree.get_children())
        self.filter_rows(listing)
        self.assertEqual(len(listing.tree.get_children()), 3)

    def test_long_original_is_literal_and_editor_keeps_draft_and_selection(self):
        text = ("段落 $x$ と Fig. 2.3 😀\n" * 40) + "最後の行"
        self.first.selection = TextSelection(text, [(100, 202, 155, 227)])
        listing = self.show_list()
        listing.tree.selection_set(self.first.id)
        self.root.update()
        original = listing.original
        self.assertTrue(original.toggle.winfo_ismapped())
        self.assertTrue(original.line["text"].endswith("…"))
        original.line.event_generate("<Button-1>")
        self.root.update()
        self.assertEqual(original.toggle["text"], "折りたたむ")
        source = next(w for w in descendants(original) if isinstance(w, tk.Text))
        self.assertEqual(source.get("1.0", "end-1c"), text)
        self.assertEqual(str(source["state"]), "disabled")
        self.assertFalse(source.image_names())
        source.yview_moveto(1)
        self.root.update()
        self.assertAlmostEqual(source.yview()[1], 1)
        listing.tree.selection_set(self.third.id)
        self.root.update()
        self.assertFalse(original.winfo_ismapped())
        actions = self.open_row(listing, self.first)
        dialog = self.app.editor._active
        src = next(w for w in descendants(dialog) if isinstance(w, tk.Text))
        src.mark_set("insert", "1.1")
        src.tag_add("sel", "1.0", "1.1")
        before = self.app.editor.read_input()
        actions["全文を見る"].invoke()
        self.root.update()
        excerpt = next(w for w in descendants(dialog) if isinstance(w, OriginalText))
        self.assertEqual(next(w for w in descendants(excerpt) if isinstance(w, tk.Text))
                         .get("1.0", "end-1c"), text)
        actions["全文を見る"].invoke()
        self.root.update()
        self.assertEqual(src.index("insert"), "1.1")
        self.assertEqual(src.get("sel.first", "sel.last"), "全")
        self.assertEqual(self.app.editor.read_input(), before)
        actions["キャンセル"].invoke()
        self.root.update()
        self.assertFalse(self.app.dirty)
        self.assertEqual(self.first.selection.text, text)

    def test_short_original_has_no_expander_and_point_has_no_excerpt(self):
        self.first.selection = TextSelection("分離行列", [(100, 202, 155, 227)])
        listing = self.show_list()
        listing.tree.selection_set(self.first.id)
        self.root.update()
        self.assertEqual(listing.original.line["text"], "分離行列")
        self.assertFalse(listing.original.toggle.winfo_ismapped())
        listing.tree.selection_set(self.third.id)
        self.root.update()
        self.assertFalse(listing.original.winfo_ismapped())
        self.assertEqual(listing.body.get("1.0", "end-1c"), self.third.text)

    def test_small_list_keeps_last_row_and_feedback_visible_when_expanded(self):
        rows = [new_comment_pin(0, 70, 30 + 25*i, f"コメント{i}", color="blue") for i in range(20)]
        rows[-1].selection = TextSelection("選択した本文。\n" * 24, [(55, 655, 166, 680)])
        self.app.record.comments[:] = rows
        self.app._changed()
        listing = self.show_list()
        width, height = listing.window.minsize()
        listing.window.geometry(f"{width}x{height}")
        self.root.update()
        self.filter_rows(listing, "blue")
        self.key(listing.tree, "<Up>")
        selected = rows[-1]
        self.assertEqual(listing.tree.selection(), (selected.id,))
        for _ in range(2):
            listing.original.toggle.invoke()
            self.root.update()
            _, y, _, h = listing.tree.bbox(selected.id)
            self.assertLessEqual(y + h, listing.tree.winfo_height())
            self.assertIsNotNone(listing.body.dlineinfo("1.0"))
            self.assertEqual(listing.body.get("1.0", "end-1c"), selected.text)
            self.assertLessEqual(listing._hint.winfo_reqwidth(), listing._hint.winfo_width())

    def test_filter_does_not_reduce_save_or_publish(self):
        app = self.app
        self.first.text, self.second.text, self.third.text = "1番の指摘", "2番の指摘", "3番の指摘"
        self.third.color = "green"
        listing = self.show_list()
        self.filter_rows(listing, "green")
        self.assertEqual(listing.tree.get_children(), (self.third.id,))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "all.rps"
            app.project.save(path)
            self.assertEqual(Project.load(path).record.comments, app.record.comments)
            for mode in (False, True):
                pdf = path.with_name(f"result{mode}.pdf")
                app.project.publish(pdf, two_up=mode)
                with fitz.open(pdf) as doc:
                    self.assertEqual(sum(len(list(p.widgets())) for p in doc), 3)
                    text = "".join(p.get_text() for p in doc)
                    for pin in app.record.comments:
                        self.assertIn(pin.text, text)
        self.assertEqual(listing.tree.get_children(), (self.third.id,))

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
