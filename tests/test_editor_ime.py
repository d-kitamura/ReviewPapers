"""Exercise the Windows Tk event path, without changing the user's IME."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock

import fitz

from packages.review.editor import CommentEditor, bind_ime_text
from packages.review.project import Project
from packages.review.record import new_comment_pin


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


@unittest.skipUnless(sys.platform == "win32", "Windows Tk Unicode key events")
class WindowsInputTests(unittest.TestCase):
    def setUp(self):
        root = self.root = tk.Tk()
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0)
        root.update()
        self.editor = CommentEditor(root, 1)
        self.commit = Mock()
        self.editor.open(0, None, None, "yellow", self.commit, Mock())
        self.dialog = self.editor._active
        self.addCleanup(self.close_editor)
        self.dialog.attributes("-alpha", 0)
        self.source = next(w for w in descendants(self.dialog)
                           if isinstance(w, tk.Text) and w["state"] == "normal")
        self.root.update()
        # Tk dispatches even directly addressed Win32 key messages to the
        # focused widget. The transparent test window can start inactive.
        self.source.focus_force()
        self.root.update()
        self.send = ctypes.WinDLL("user32", use_last_error=True).SendMessageW
        self.send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self.send.restype = ctypes.c_ssize_t

    def close_editor(self):
        if self.editor._active:
            next(w for w in descendants(self.dialog)
                 if isinstance(w, ttk.Button) and w["text"] == "キャンセル").invoke()

    def input_chars(self, text, message=0x0109):
        # WM_UNICHAR and the IME result in Tk 8.6.13 both generate key events
        # with send_event=-3 and the Unicode scalar in keycode. Text.insert()
        # and event_generate(keysym="period") bypass that collision.
        for char in text:
            self.send(self.source.winfo_id(), message, ord(char), 1)
        self.root.update()

    def test_periods_survive_ime_result_and_commit(self):
        self.input_chars("Fig. 2.3")
        self.assertEqual(self.editor.read_input()[0], "Fig. 2.3")
        next(w for w in descendants(self.dialog)
             if isinstance(w, ttk.Button) and w["text"] == "追加").invoke()
        self.commit.assert_called_once_with("Fig. 2.3", "yellow")

    def test_search_entry_handles_periods_and_selection(self):
        entry = ttk.Entry(self.dialog)
        entry.grid(row=6, column=0)
        bind_ime_text(entry)
        entry.insert(0, "旧")
        entry.selection_range(0, "end")
        self.root.update()
        entry.focus_force()
        self.root.update()
        for char in "Fig. 2.3":
            self.send(entry.winfo_id(), 0x0109, ord(char), 1)
        self.root.update()
        self.assertEqual(entry.get(), "Fig. 2.3")

    def test_confirmed_text_round_trips_through_work_file_and_pdf(self):
        self.input_chars("Fig. 2.3")
        next(w for w in descendants(self.dialog)
             if isinstance(w, ttk.Button) and w["text"] == "追加").invoke()
        text, color = self.commit.call_args.args
        with TemporaryDirectory() as folder:
            source = Path(folder) / "paper.pdf"
            work = source.with_suffix(".rps")
            report = source.with_name("report.pdf")
            with fitz.open() as doc:
                doc.new_page()
                doc.save(source)
            project = Project.from_pdf(source)
            project.record.comments.append(new_comment_pin(0, 60, 70, text, color=color))
            project.save(work)
            restored = Project.load(work)
            self.assertEqual(restored.record.comments[0].text, "Fig. 2.3")
            restored.publish(report)
            with fitz.open(report) as doc:
                # The PDF font may map its space glyph to a non-breaking space.
                lines = doc[0].get_text().replace("\u00a0", " ").splitlines()
                self.assertIn("Fig. 2.3", lines)

    def test_ime_does_not_delete_following_text_or_move_the_caret(self):
        self.source.insert("1.0", "参照先はです。")
        self.source.mark_set("insert", "1.4")
        self.source.edit_reset()
        self.input_chars("Fig. 2.3 (1.5% - $x$)")
        self.assertEqual(self.editor.read_input()[0], "参照先はFig. 2.3 (1.5% - $x$)です。")
        self.source.edit_undo()
        self.assertEqual(self.editor.read_input()[0], "参照先はです。")
        self.source.edit_redo()
        self.assertIn("2.3", self.editor.read_input()[0])

    def test_selection_replacement_and_real_delete_key(self):
        self.source.insert("1.0", "前旧後")
        self.source.tag_add("sel", "1.1", "1.2")
        self.source.mark_set("insert", "1.1")
        self.input_chars(".")
        self.assertEqual(self.editor.read_input()[0], "前.後")
        self.send(self.source.winfo_id(), 0x0100, 0x2E, 1)  # WM_KEYDOWN, VK_DELETE
        self.send(self.source.winfo_id(), 0x0101, 0x2E, 1)  # WM_KEYUP
        self.root.update()
        self.assertEqual(self.editor.read_input()[0], "前.")

    def test_normal_ascii_and_japanese_punctuation_are_unchanged(self):
        self.input_chars("Fig. 2.3", message=0x0102)  # ordinary WM_CHAR
        self.input_chars("。．，、…")
        self.assertEqual(self.editor.read_input()[0], "Fig. 2.3。．，、…")

    def test_entire_overlapping_punctuation_range(self):
        symbols = "".join(chr(n) for n in range(0x21, 0x30))
        self.input_chars(symbols)
        self.assertEqual(self.editor.read_input()[0], symbols)

    def test_committed_xyz_never_activates_menu_but_real_f10_still_bubbles(self):
        menu = Mock(return_value="break")
        self.dialog.bind("<F10>", menu)
        text = "Fig. 2.3 xyz pqrstuvwxyz"
        for control in (self.source, ttk.Entry(self.dialog)):
            if control is not self.source:
                control.grid(row=6, column=0)
                bind_ime_text(control)
            self.root.update()
            control.focus_force()
            self.root.update()
            menu.reset_mock()
            for char in text:
                self.send(control.winfo_id(), 0x0109, ord(char), 1)  # WM_UNICHAR
            self.root.update()
            actual = control.get() if control is not self.source else self.editor.read_input()[0]
            self.assertEqual(actual, text)
            menu.assert_not_called()
            self.send(control.winfo_id(), 0x0100, 0x79, 1)  # WM_KEYDOWN, VK_F10
            self.send(control.winfo_id(), 0x0101, 0x79, 1)
            self.root.update()
            menu.assert_called_once()
            self.assertEqual(menu.call_args.args[0].char, "")
