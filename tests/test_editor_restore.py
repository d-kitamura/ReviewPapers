"""Window restoration and read-only paper scrolling with an open draft."""

import ctypes
from ctypes import wintypes
import sys
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import fitz

from review_support import ReviewWindowMixin, descendants
from packages.review.app import ReviewApp
from packages.review.editor import CommentEditor
from packages.review.tkinput import modal_while_visible
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin


class ModalTests(unittest.TestCase):
    def setUp(self):
        self.dialog = Mock()
        self.dialog.tk.call.return_value = "win32"
        self.source = Mock()
        self.event = SimpleNamespace(widget=self.dialog)
        self.handlers = {}
        self.dialog.bind.side_effect = lambda event, fn, **kw: self.handlers.update({event: fn})
        modal_while_visible(self.dialog, self.source)

    def test_unmap_releases_only_this_dialog_and_map_returns_focus(self):
        self.dialog.grab_current.return_value = self.dialog
        self.handlers["<Unmap>"](self.event)
        self.dialog.grab_release.assert_called_once_with()
        self.dialog.grab_current.return_value = None
        self.handlers["<Map>"](self.event)
        self.dialog.grab_set.assert_called_once_with()
        self.source.focus_set.assert_called_once_with()

    def test_child_layout_and_another_modal_are_ignored(self):
        self.dialog.grab_current.return_value = self.dialog
        self.handlers["<Unmap>"](SimpleNamespace(widget=self.source))
        self.dialog.grab_current.return_value = None
        self.handlers["<Map>"](SimpleNamespace(widget=self.source))
        self.dialog.grab_current.return_value = Mock()
        for handler in self.handlers.values():
            handler(self.event)
        self.dialog.grab_release.assert_not_called()
        self.dialog.grab_set.assert_not_called()
        self.source.focus_set.assert_not_called()

    def test_minimizing_clears_temporary_menu_even_without_focus_out(self):
        app = ReviewApp.__new__(ReviewApp)
        app.root = Mock()
        app._marks = Mock(hidden=False)
        app._selection_menu = Mock()
        app._selection_menu.winfo_manager.return_value = "place"
        app._clear_selection = Mock()
        app._on_workspace_hidden(SimpleNamespace(widget=app._selection_menu))
        app._clear_selection.assert_not_called()
        app._on_workspace_hidden(SimpleNamespace(widget=app.root))
        app._clear_selection.assert_called_once_with()


@unittest.skipUnless(sys.platform == "win32", "Windows editor input routing")
class EditorScrollTests(ReviewWindowMixin, unittest.TestCase):
    def setUp(self):
        self.start_window()
        with fitz.open() as doc:
            for i in range(4):
                doc.new_page().insert_text((60, 80), f"Page {i + 1}")
            self.app._start(Project(doc.tobytes(), ReviewRecord("paper", "paper", "paper.pdf")))
        self.wait(lambda: bool(self.app.page_layout))
        self.paper = self.app.canvas

    def open_editor(self, pin=None):
        self.app._open_comment_dialog(0, 60, 80, pin)
        dialog = self.app.editor._active
        dialog.attributes("-alpha", 0)
        self.wait(dialog.winfo_ismapped)
        self.assertFalse(self.root.attributes("-disabled"))
        self.assertIsNone(self.root.grab_current())
        widgets = list(descendants(dialog))
        self.source = next(w for w in widgets if isinstance(w, tk.Text) and w["state"] == "normal")
        self.preview = next(w for w in widgets if isinstance(w, tk.Text) and w["state"] == "disabled")
        self.buttons = {w["text"]: w for w in widgets if isinstance(w, ttk.Button)}
        self.source.focus_force()
        self.root.update()

    def wheel(self, widget, delta=-120, state=0):
        widget.event_generate("<MouseWheel>", x=20, y=20, delta=delta, state=state)
        self.root.update()

    def test_independent_wheels_and_original_anchor_after_page_change(self):
        self.open_editor()
        draft = "\n".join(f"指摘 {i}" for i in range(80))
        self.source.insert("1.0", draft)
        self.source.mark_set("insert", "2.1")
        self.buttons["再表示"].invoke()
        self.wait(lambda: self.preview.get("1.0", "end-1c") == draft)
        toggle = self.buttons["左右に並べる"]
        for label in ("左右に並べる", "上下に並べる"):
            self.assertEqual(toggle["text"], label)
            toggle.invoke()
            self.root.update()
            panes = (self.paper, self.source, self.preview)
            for target in panes:
                for widget in panes:
                    widget.yview_moveto(0)
                self.root.update()
                self.wheel(target)
                for widget in panes:
                    self.assertEqual(widget.yview()[0] > 0, widget is target)
                self.wheel(target, 120)
                self.assertEqual(target.yview()[0], 0)
        self.wheel(self.paper, -120 * 100)
        self.assertGreater(self.app.page_index, 0)
        self.assertEqual(self.source.index("insert"), "2.1")
        self.assertEqual(self.app.editor.read_input(), (draft, "yellow"))
        self.buttons["追加"].invoke()
        self.root.update()
        pin, = self.app.record.comments
        self.assertEqual((pin.page, pin.pdf_x, pin.pdf_y, pin.text), (0, 60, 80, draft))

    def test_ctrl_wheel_during_edit_keeps_anchor_range_and_draft(self):
        app, paper = self.app, self.paper
        selection = TextSelection("Page", [(60, 68, 86, 83)])
        pin = new_comment_pin(0, 60, 80, "元の指摘", selection, "blue")
        app.record.comments.append(pin)
        app._changed()
        self.open_editor(pin)
        self.source.insert("end", "・追記")
        self.source.mark_set("insert", "1.2")
        draft = app.session.draft(app.editor.read_input)
        base = app._page_point(20, 20, 0)
        self.wheel(paper, 120, state=4)
        self.wait(lambda: app.zoom_percent > 100 and app.hsb.winfo_ismapped())
        for old, new in zip(base, app._page_point(20, 20, 0)):
            self.assertAlmostEqual(old, new, delta=1)
        self.assertTrue(paper.find_withtag("draft"))
        zoom = app.zoom_percent
        for target in (self.source, self.preview):
            self.wheel(target, 120, state=4)
            self.assertIsNone(app._zoom_after_id)
            self.assertEqual(app.zoom_percent, zoom)
        self.wheel(paper, -120, state=4)
        self.wait(lambda: app.zoom_percent == 100 and not app.hsb.winfo_ismapped())
        self.assertEqual(app.session.draft(app.editor.read_input), draft)
        self.assertEqual(self.source.index("insert"), "1.2")
        self.assertIs(self.root.focus_get(), self.source)
        self.buttons["変更を反映"].invoke()
        self.root.update()
        saved, = app.record.comments
        self.assertEqual((saved.id, saved.selection, saved.color, saved.text),
                         (pin.id, selection, "blue", "元の指摘・追記"))

    def scrollbar_action(self, bar, element, delta=0):
        # Find a real element at the test machine's DPI. Exercise the ttk
        # bindings rather than invoking xview/yview or a scrollbar command.
        vertical = str(bar["orient"]) == "vertical"
        width, height = bar.winfo_width(), bar.winfo_height()

        def coords(pos):
            return dict(x=width // 2, y=pos) if vertical else dict(x=pos, y=height // 2)

        points = [i for i in range(height if vertical else width)
                  if bar.identify(**coords(i)).endswith(element)]
        self.assertTrue(points, element)
        start = points[len(points) // 2]
        self.root.focus_force()
        self.root.update()
        bar.event_generate("<ButtonPress-1>", **coords(start))
        if delta:
            bar.event_generate("<B1-Motion>", **coords(start + delta))
        bar.event_generate("<ButtonRelease-1>", **coords(start + delta))
        self.root.update()
        self.assertIs(self.root.focus_get(), self.source)
        self.assertIsNone(self.app._gesture)

    def test_drag_both_bars_and_use_trough_and_arrows_with_open_draft(self):
        app, paper = self.app, self.paper
        self.open_editor()
        self.source.insert("1.0", "確認")
        self.source.mark_set("insert", "1.1")
        self.buttons["左右に並べる"].invoke()
        self.wheel(paper, 120 * 3, state=4)
        self.wait(lambda: app.hsb.winfo_ismapped())
        left = paper.xview()[0]
        self.scrollbar_action(app.hsb, "thumb", app.hsb.winfo_width() // 8)
        self.assertGreater(paper.xview()[0], left)
        top = paper.yview()[0]
        self.scrollbar_action(app.vsb, "downarrow")
        self.assertGreater(paper.yview()[0], top)
        top = paper.yview()[0]
        self.scrollbar_action(app.vsb, "trough")
        self.assertGreater(paper.yview()[0], top)
        self.scrollbar_action(app.vsb, "thumb", app.vsb.winfo_height() // 3)
        self.assertGreater(app.page_index, 0)
        self.assertEqual(self.source.index("insert"), "1.1")
        self.source.insert("insert", "認後に再確")
        self.buttons["追加"].invoke()
        self.root.update()
        pin, = app.record.comments
        self.assertEqual((pin.page, pin.pdf_x, pin.pdf_y, pin.text), (0, 60, 80, "確認後に再確認"))

    def test_parent_clicks_and_keys_blocked_only_during_edit(self):
        app, paper = self.app, self.paper
        pin = new_comment_pin(0, 60, 80, "変更前")
        app.record.comments.append(pin)
        app._changed()
        initial = {w: w.bindtags() for w in (self.root, paper, app.list_button, app.vsb, app.hsb)}
        for _ in range(2):
            self.open_editor(pin)
            self.source.insert("end", "・編集中")
            self.assertIn("コメント編集中", app._guide_parts())
            self.root.focus_force()
            self.root.update()
            self.root.event_generate("<Control-g>")
            self.root.update()
            self.assertFalse(app.picker.entry.winfo_manager())
            for widget in (paper, app.list_button):
                widget.event_generate("<ButtonPress-1>", x=6, y=6)
                self.assertIsNone(app._gesture)
                widget.event_generate("<B1-Motion>", x=6, y=2)
                widget.event_generate("<ButtonRelease-1>", x=6, y=2)
            self.root.update()
            self.assertIsNone(app.comment_list)
            self.assertIs(self.root.focus_get(), self.source)
            self.assertEqual(app.editor.read_input()[0], "変更前・編集中")
            self.buttons["キャンセル"].invoke()
            self.root.update()
            self.assertEqual(pin.text, "変更前")
            self.assertEqual(initial, {w: w.bindtags() for w in initial})
        self.wheel(paper, 120, state=4)
        self.wait(lambda: app.zoom_percent > 100)
        paper.event_generate("<ButtonPress-1>", x=10, y=10)
        self.assertIsNotNone(app._gesture)
        app._cancel_gesture()


@unittest.skipUnless(sys.platform == "win32", "Requires the Windows Tk window manager")
class WindowsRestoreTests(unittest.TestCase):
    def test_caption_buttons_preserve_normal_geometry_and_zoomed_draft(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.update()
        editor = CommentEditor(root, 1)
        editor.open(0, None, None, "yellow", Mock(), Mock())
        dialog = editor._active
        dialog.geometry("720x540+30+30")
        root.update()
        source = next(w for w in descendants(dialog) if isinstance(w, tk.Text) and w["state"] == "normal")
        source.insert("1.0", "未確定の入力")
        source.mark_set("insert", "1.2")

        def command(target, action, state):
            hwnd = user32.GetAncestor(target.winfo_id(), 2)
            if target is dialog:
                self.assertEqual(user32.GetWindowLongW(hwnd, -16) & 0x30000, 0x30000)
            self.assertTrue(user32.PostMessageW(hwnd, 0x0112, action, 0))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                root.update()
                if (root.state(), dialog.state()) == state:
                    return
                time.sleep(.01)
            self.fail((action, root.state(), dialog.state(), state))

        for mode in ("normal", "zoomed"):
            if mode == "zoomed":
                command(dialog, 0xF030, ("normal", "zoomed"))
            command(dialog, 0xF020, ("iconic", "withdrawn"))
            self.assertFalse(root.attributes("-disabled"))
            command(root, 0xF120, ("normal", mode))
            self.assertFalse(root.attributes("-disabled"))
            self.assertEqual(editor.read_input(), ("未確定の入力", "yellow"))
            self.assertEqual(source.index("insert"), "1.2")
        command(dialog, 0xF120, ("normal", "normal"))
        self.assertEqual(dialog.geometry(), "720x540+30+30")
        command(dialog, 0xF030, ("normal", "zoomed"))
        next(w for w in descendants(dialog) if isinstance(w, ttk.Button) and w["text"] == "キャンセル").invoke()
        root.update()
        self.assertFalse(root.attributes("-disabled"))
        editor.open(0, None, None, "yellow", Mock(), Mock())
        root.update()
        self.assertEqual(editor._active.geometry(), "720x540+30+30")

    def test_native_restore_preserves_uncommitted_new_and_edited_comments(self):
        # Only target our own window. A direct deiconify() would bypass the
        # WM_SYSCOMMAND handler that rejects SC_RESTORE in Tk ticket ed6c3a.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.title("ReviewPapers 復元テスト")
        root.update()

        def frame(window):
            handle = user32.GetAncestor(window.winfo_id(), 2)  # GA_ROOT
            self.assertTrue(handle)
            return handle

        editor = CommentEditor(root, 1.0)
        selection = TextSelection("選択", [(10, 10, 30, 20)])
        pin = new_comment_pin(0, 10, 10, "変更前", selection)
        for existing in (None, pin):
            with self.subTest(edit=existing is not None):
                commit, remove = Mock(), Mock()
                editor.open(0, existing, None, "yellow", commit, remove)
                root.update()
                dialog = editor._active
                self.assertFalse(root.attributes("-disabled"))
                self.assertIsInstance(dialog, tk.Toplevel)
                widgets = list(descendants(dialog))
                source = next(w for w in widgets if isinstance(w, tk.Text) and w["state"] == "normal")
                blue = next(w for w in widgets if isinstance(w, tk.Radiobutton) and w["value"] == "blue")
                blue.invoke()
                source.insert("end", "未確定\nコメント")
                source.mark_set("insert", "2.1")
                draft = source.get("1.0", "end-1c")
                # A second request must return to this same draft.
                editor.open(0, None, None, "orange", Mock(), Mock())
                root.update()
                self.assertEqual(root.winfo_children(), [dialog])
                for _ in range(2):
                    root.iconify()
                    root.update()
                    self.assertEqual(root.state(), "iconic")
                    self.assertFalse(root.attributes("-disabled"))
                    self.assertTrue(user32.PostMessageW(frame(root), 0x0112, 0xF120, 0))
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        root.update()
                        if root.winfo_ismapped() and dialog.winfo_ismapped():
                            break
                        time.sleep(0.01)
                    self.assertTrue(root.winfo_ismapped())
                    # Tk may recreate the native frame while remapping.
                    self.assertTrue(user32.IsWindowVisible(frame(dialog)))
                    self.assertFalse(root.attributes("-disabled"))
                    self.assertIs(dialog.focus_lastfor(), source)
                    self.assertEqual(source.get("1.0", "end-1c"), draft)
                    self.assertEqual(source.index("insert"), "2.1")
                    commit.assert_not_called()
                    remove.assert_not_called()
                source.insert("end", "続き")
                confirm = "変更を反映" if existing else "追加"
                next(w for w in widgets if isinstance(w, ttk.Button) and w["text"] == confirm).invoke()
                root.update()
                commit.assert_called_once_with(draft + "続き", "blue")
                self.assertFalse(root.attributes("-disabled"))
                self.assertFalse(dialog.winfo_exists())
                self.assertFalse(editor.resume_if_open())
