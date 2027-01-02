"""Canvas gestures, legacy selections and their published positions."""

from dataclasses import replace
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch
from zipfile import ZipFile

import fitz

from review_support import descendants, marker_pixels
from packages.review.markerimage import marker_image
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import COLORS, new_comment_pin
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

    def mouse_activation(self, widget, button=0x0201):
        """Ask the actual Tk child HWND how Windows should route this press."""
        import ctypes as ct
        from ctypes import wintypes as wt

        user = ct.WinDLL("user32")
        user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        user.GetAncestor.restype = wt.HWND
        user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user.SendMessageW.restype = ct.c_ssize_t
        hwnd = widget.winfo_id()
        parent = user.GetAncestor(hwnd, 2)  # GA_ROOT
        return user.SendMessageW(hwnd, 0x0021, parent, (button << 16) | 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows mouse activation")
    def test_external_activation_only_then_normal_add_and_edit(self):
        app = self.app
        for point, pin in [(self.point(270, 90), self.pin), (self.char(8), self.note),
                           (self.point(160, 180), None)]:
            with self.subTest(point=point):
                app.editor.open.reset_mock()
                with patch("packages.review.paperactivation._active_window", return_value=None):
                    self.assertEqual(self.mouse_activation(app.canvas), 2)  # MA_ACTIVATEANDEAT
                # Windows still sends the release. No press means no edit.
                app.canvas.event_generate("<ButtonRelease-1>", **vars(point))
                self.assertIsNone(app._gesture)
                app.editor.open.assert_not_called()
                # A second click is valid immediately, with no cooldown.
                with patch("packages.review.paperactivation._active_window",
                           return_value=int(self.root.wm_frame(), 0)):
                    self.assertEqual(self.mouse_activation(app.canvas), 1)
                app.canvas.event_generate("<ButtonPress-1>", **vars(point))
                app.canvas.event_generate("<ButtonRelease-1>", **vars(point))
                app.editor.open.assert_called_once()
                self.assertIs(app.editor.open.call_args.args[1], pin)

    @unittest.skipUnless(sys.platform == "win32", "Windows mouse activation")
    def test_activation_is_scoped_to_paper_and_inactive_app(self):
        from packages.review import paperactivation

        app = self.app
        sibling = tk.Toplevel(self.root)
        sibling.withdraw()
        with patch.object(paperactivation, "_active_window", return_value=sibling.winfo_id()):
            self.assertEqual(self.mouse_activation(app.canvas), 1)  # MA_ACTIVATE
        self.root.withdraw()
        self.root.update()
        self.root.deiconify()
        self.root.update()
        with patch.object(paperactivation, "_active_window", return_value=None):
            self.assertEqual(self.mouse_activation(app.canvas), 2)
            self.assertEqual(self.mouse_activation(app.canvas, button=0x0203), 2)
            self.assertEqual(self.mouse_activation(app.canvas, button=0x0204), 1)
            self.assertEqual(self.mouse_activation(app.vsb), 1)
            self.assertEqual(self.mouse_activation(app.canvas.master), 1)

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
            self.assertEqual(tree.set(self.note.id, "text"), "修正後")
            self.assertEqual(tree.set(self.note.id, "created"), "")
            listing.window.withdraw()
            app._show_comment_window()
            refresh.assert_called_once()
            app._move_history(False)
            self.assertEqual(len(tree.get_children()), 2)
            self.assertEqual(refresh.call_count, 2)
        # Process the list style change while this test's Tk root still exists.
        self.root.update_idletasks()

    def press_key(self, key):
        self.root.update()
        self.app._selection_menu.event_generate(key)
        self.root.update()

    def editor_controls(self):
        dialog = self.app.editor._active
        dialog.attributes("-alpha", 0)
        self.root.update()
        widgets = list(descendants(dialog))
        entry = next(w for w in widgets if isinstance(w, tk.Text) and str(w["state"]) == "normal")
        blue = next(w for w in widgets if isinstance(w, tk.Radiobutton) and w["value"] == "blue")
        buttons = {w["text"]: w for w in widgets if isinstance(w, ttk.Button)}
        return entry, blue, buttons

    def assert_overlay(self, tag, pin):
        app = self.app
        items = app.canvas.find_withtag(tag)
        self.assertEqual(len(items), len(pin.selection.rects))
        for item in items:
            image = app.canvas.itemcget(item, "image")
            self.assertEqual(app.canvas.tk.call(image, "get", 0, 0), pin.rgb)
            self.assertEqual(item in app._marks.owners, tag == "highlight")

    def test_first_multiline_draft_live_color_escape_and_cancel(self):
        app = self.app
        del app.editor.open  # Exercise the real modal editor.
        app.record.comments.clear()
        app._changed()
        before = app.dirty
        self.drag(self.char(2), self.char(4, 1))
        selected = app._selection
        self.press_key("<Return>")
        entry, blue, buttons = self.editor_controls()
        self.assertEqual(app._edit_preview.selection, selected)
        self.assertEqual(len(selected.rects), 2)
        self.assert_overlay("draft", app._edit_preview)
        self.assertFalse(app.canvas.find_withtag("selection"))
        blue.invoke()
        self.assert_overlay("draft", replace(app._edit_preview, color="blue"))
        app._rebuild_page_layout()
        self.root.update()
        entry.insert("1.0", "入力途中")
        entry.focus_force()
        self.root.update()
        entry.event_generate("<Escape>")
        self.root.update()
        self.assertEqual(app.editor.read_input(), ("入力途中", "blue"))
        self.assert_overlay("draft", replace(app._edit_preview, color="blue"))
        buttons["キャンセル"].invoke()
        self.assertFalse(app.canvas.find_withtag("draft"))
        self.assertFalse(app.canvas.find_withtag("highlight"))
        self.assertFalse(app.record.comments)
        self.assertIsNone(app._edit_preview)
        self.assertEqual(app.dirty, before)
        self.assertFalse(app.history.available(False))

    def test_edit_color_cancel_commit_and_toolbar_history(self):
        app = self.app
        del app.editor.open
        undo, redo = app._history_buttons
        self.assertEqual([undo["text"], redo["text"]], ["元に戻す", "やり直し"])
        self.assertTrue(undo.instate(["disabled"]) and redo.instate(["disabled"]))
        for confirm in (False, True):
            app._open_comment_dialog(0, 42, 50, self.note)
            entry, blue, buttons = self.editor_controls()
            blue.invoke()
            entry.insert("end", "。")
            blue.focus_force()
            self.root.update()
            blue.event_generate("<Escape>")
            self.root.update()
            self.assertEqual(app.editor.read_input(), ("分かる。", "blue"))
            self.assertFalse(app.canvas.find_withtag("highlight"))
            self.assert_overlay("draft", replace(self.note, color="blue"))
            self.assertFalse(app.dirty)
            self.assertEqual(app.record.comments[0].color, "green")
            buttons["変更を反映" if confirm else "キャンセル"].invoke()
            self.assertFalse(app.canvas.find_withtag("draft"))
            self.assertEqual(undo.instate(["!disabled"]), confirm)
            self.assert_overlay("highlight", replace(self.note, color="blue" if confirm else "green"))
        undo.invoke()
        self.assert_overlay("highlight", self.note)
        self.assertTrue(undo.instate(["disabled"]) and redo.instate(["!disabled"]))
        redo.invoke()
        self.assertEqual(app.record.comments[0].text, "分かる。")
        self.assert_overlay("highlight", replace(self.note, color="blue"))
        self.assertTrue(undo.instate(["!disabled"]) and redo.instate(["disabled"]))

    def markers(self):
        canvas = self.app.canvas
        items = canvas.find_withtag("pin")
        markers = []
        for number, item in enumerate(items, 1):
            pixels = marker_pixels(canvas, item)
            radius = self.app._marks.radius(number, self.app.zoom)
            colors = [key for key in COLORS
                      if pixels.tobytes() == marker_image(number, key, radius).tobytes()]
            self.assertEqual(len(colors), 1)
            markers.append((str(number), COLORS[colors[0]][1], canvas.coords(item)))
        return markers

    def test_marker_hit_ignores_transparent_corners(self):
        app = self.app
        center = self.point(*app._marks.layout.centers[self.pin.id])
        self.assertIs(app._marks.comment_at(center.x, center.y), self.pin)
        offset = app._marks.radius(app._marks.layout.number_for(self.pin), app.zoom) - 1
        self.assertIsNone(app._marks.comment_at(center.x + offset, center.y + offset))

    def test_click_point_live_number_collision_cancel_then_add(self):
        app = self.app
        del app.editor.open
        before = self.markers()
        # Insert before the existing comments, forcing a change of numbering.
        start = self.point(150, 38)
        self.drag(start, start)
        entry, blue, buttons = self.editor_controls()
        self.assertEqual(len(self.markers()), 3)
        self.assertEqual(self.markers()[0][:2], ("1", COLORS["pink"][1]))
        blue.invoke()
        self.assertEqual(self.markers()[0][:2], ("1", COLORS["blue"][1]))
        self.assertIsNone(app._marks.comment_at(start.x, start.y))
        self.assertFalse(app.history.available(False))
        self.assertFalse(app.dirty)
        self.assertEqual(app.record.comments, [self.note, self.pin])
        buttons["キャンセル"].invoke()
        self.assertEqual(self.markers(), before)
        self.assertFalse(app.dirty)
        self.assertIsNone(app._edit_preview)

        # A nearby marker must receive the same displaced position on Add.
        app._open_comment_dialog(0, self.pin.pdf_x + 1, self.pin.pdf_y)
        entry, blue, buttons = self.editor_controls()
        blue.invoke()
        pending = self.markers()
        self.assertEqual([m[0] for m in pending], ["1", "2", "3"])
        self.assertNotEqual(pending[0][2], pending[1][2])
        app._rebuild_page_layout()
        self.assertEqual(self.markers(), pending)
        entry.insert("1.0", "位置の指摘")
        buttons["追加"].invoke()
        self.assertEqual(self.markers(), pending)
        added = app.record.comments[-1]
        self.assertEqual(added.color, "blue")
        self.assertIn(added, app._marks.owners.values())
        self.assertTrue(app.dirty)
        app._move_history(False)
        self.assertEqual(self.markers(), before)
        app._move_history(True)
        self.assertEqual(self.markers(), pending)

    def test_existing_point_color_remains_tentative_and_cancel_restores_hit(self):
        app = self.app
        del app.editor.open
        start = self.point(*app._marks.layout.centers[self.pin.id])
        before = self.markers()
        for confirm in (False, True):
            self.drag(start, start)
            entry, blue, buttons = self.editor_controls()
            blue.invoke()
            self.assertEqual(self.markers()[0][:2], ("1", COLORS["blue"][1]))
            self.assertEqual(self.pin.color, "pink")
            self.assertFalse(app.dirty)
            buttons["変更を反映" if confirm else "キャンセル"].invoke()
            self.assertIs(app._marks.comment_at(start.x, start.y), self.pin)
            if not confirm:
                self.assertEqual(before, self.markers())
        self.assertEqual(self.pin.color, "blue")
        app._move_history(False)
        self.assertEqual(self.markers(), before)

    def test_toolbar_keeps_filename_and_save_padding_at_min_width(self):
        app = self.app
        undo, redo = app._history_buttons
        save = next(w for w in app.actions if w["text"] == "途中保存")
        toolbar = save.master
        for width in (720, 1200, 720):
            self.root.geometry(f"{app.px(width)}x{app.px(580)}")
            self.root.update()
            # The Japanese UI font is proportional. Compare the space
            # around each label rather than assuming equal character widths.
            font = ttk.Style(self.root).lookup(undo["style"], "font")
            padding = [w.winfo_width() - w.tk.call("font", "measure", font, w["text"])
                       for w in (undo, redo, save, app.list_button)]
            self.assertLessEqual(max(padding) - min(padding), 1)
            self.assertEqual(redo.winfo_height(), save.winfo_height())
            self.assertGreaterEqual(toolbar.winfo_x(), 0)
            self.assertLessEqual(toolbar.winfo_x() + toolbar.winfo_width(), toolbar.master.winfo_width())
            self.assertGreater(app.save_status.winfo_width(), app.px(160))

    def test_space_temporarily_hides_annotations_without_rerender_or_edit(self):
        app = self.app
        center = self.point(*app._marks.layout.centers[self.pin.id])
        app._on_hover(center)
        self.assertIn("ドラッグで移動", app.status["text"])
        app._on_hover(self.char(7))
        self.assertIn("範囲調整", app.status["text"])
        self.assertIsNotNone(app._handles)
        ids = app.canvas.find_withtag("pin") + app.canvas.find_withtag("highlight")
        self.assertGreaterEqual(len(ids), 3)
        original = dict(app._pages.photos)
        for _ in range(2):
            app.canvas.event_generate("<KeyPress-space>")
            self.root.update()
        self.assertIn("離して", app.status["text"])
        self.assertIsNone(app._handles)
        self.assertIsNone(app._preview.pin)
        self.assertTrue(all(app.canvas.itemcget(item, "state") == "hidden" for item in ids))
        self.assertIsNone(app._marks.comment_at(center.x, center.y))
        self.drag(center, center)
        app.editor.open.assert_not_called()
        app.canvas.event_generate("<KeyRelease-space>")
        self.root.update()
        self.assertTrue(all(app.canvas.itemcget(item, "state") == "normal" for item in ids))
        self.assertIs(app._marks.comment_at(center.x, center.y), self.pin)
        self.assertEqual(app._pages.photos, original)
        self.assertFalse(app.dirty)
        self.assertFalse(app.history.available(False))

    def test_copy_adjusted_range_keeps_selection_and_original_text(self):
        app = self.app
        self.drag(self.char(10), self.char(11))
        self.press_key("<Shift-Right>")
        self.assertIn("Ctrl＋C", app.status["text"])
        # Never modify the developer's actual clipboard in automated tests.
        with patch.object(self.root, "clipboard_clear") as clear, \
                patch.object(self.root, "clipboard_append") as append:
            self.press_key("<Control-c>")
            clear.assert_called_once_with()
            append.assert_called_once_with("る．次")
            self.assertIn("コピーしました", app.status["text"])
            self.assertEqual(app._selection.text, "る．\n次")
            self.assertIs(self.root.grab_current(), app._selection_menu)
            self.press_key("<Shift-Left>")
            self.assertIn("Ctrl＋C", app.status["text"])
            self.press_key("<Control-c>")
            self.assertEqual(append.call_args.args, ("る．",))
            self.press_key("<Return>")
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(app.editor.open.call_args.args[2].text, "る．")
        self.assertFalse(app.dirty)

    def test_copy_failure_can_retry_or_escape_without_losing_selection(self):
        app = self.app
        self.drag(self.char(6), self.char(10))
        with patch.object(self.root, "clipboard_clear", side_effect=tk.TclError("busy")), \
                patch.object(self.root, "clipboard_append") as append:
            self.press_key("<Control-c>")
            append.assert_not_called()
        self.assertIn("コピーできません", app.status["text"])
        self.assertEqual(app._selection.text, "予想される")
        self.press_key("<Escape>")
        self.assertIsNone(app._selection)
        self.assertIsNone(self.root.grab_current())
        self.assertFalse(app.dirty)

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
        self.assertEqual(app._marks.layout.number_for(self.pin), 2)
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
        self.assertEqual(len(app.canvas.find_withtag("selection")), 1)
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
        self.assertIs(app._marks.comment_at(self.char(7).x, self.char(7).y), self.pin)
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
                self.assertTrue(any(app._marks.layout.centers[pin.id] in link["from"]
                                    and link["page"] == 1 for link in doc[0].get_links()))
            rects = [d["rect"] for d in doc[0].get_drawings()
                     if abs((d["fill_opacity"] or 0) - HIGHLIGHT_FILL_OPACITY) < 1e-5]
            self.assertEqual(len(rects), 2)
            for actual, expected in zip(rects, self.note.selection.rects):
                for a, b in zip(actual, expected):
                    self.assertAlmostEqual(a, b, places=3)
