"""Regression coverage for Windows Show Desktop with an uncommitted comment."""

import ctypes
from ctypes import wintypes
import sys
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from review_support import descendants
from packages.review.app import ReviewApp
from packages.review.editor import CommentEditor
from packages.review.tkinput import modal_while_visible
from packages.review.record import TextSelection, new_comment_pin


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
            self.assertTrue(root.attributes("-disabled"))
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
                self.assertTrue(root.attributes("-disabled"))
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
                    self.assertTrue(root.attributes("-disabled"))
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
