"""Shared keyboard input and Windows modal restoration for Tk dialogs."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


def bind_ime_text(widget: tk.Text | ttk.Entry) -> None:
    if widget.tk.call("tk", "windowingsystem") == "win32":
        widget.bind("<KeyPress>", _insert_ime_text)


def _insert_ime_text(event: tk.Event) -> str | None:
    """Prevent a committed Windows IME symbol from invoking an editing key."""
    # Tk 8.6.13 (win/tkWinX.c, HandleIMEComposition) passes the Unicode
    # character as the keycode. U+0021..U+002F overlap VK_PRIOR..VK_HELP,
    # including '.' / VK_DELETE. Real navigation keys carry no such text.
    # The same path maps committed p..z to F1..F11. In particular, y
    # otherwise reaches Tk's global F10 menu binding after insertion.
    # A real function key has no character and keeps its normal behavior.
    overlaps_key = 0x21 <= event.keycode <= 0x2F or 0x70 <= event.keycode <= 0x7A
    if overlaps_key and event.char == chr(event.keycode):
        # Reuse the native insertion binding for each widget so selection
        # replacement, cursor visibility and undo separators stay intact.
        insert = "ttk::entry::Insert" if isinstance(event.widget, ttk.Entry) else "tk::TextInsert"
        event.widget.tk.call(insert, event.widget, event.char)
        return "break"
    return None


def modal_while_visible(dialog: tk.Toplevel, source: tk.Widget) -> None:
    """Keep the dialog modal without blocking Windows' restore command."""
    if dialog.tk.call("tk", "windowingsystem") != "win32":
        dialog.grab_set()
        source.focus_set()
        return

    # Tk 8.6.13 rejects SC_RESTORE for a parent outside the grab tree
    # (Tk ticket ed6c3a). Win+D unmaps the owned dialog before the parent.
    # The toplevel bind tag also sees events from every child widget.
    def on_hide(event: tk.Event) -> None:
        if event.widget is dialog and dialog.grab_current() is dialog:
            dialog.grab_release()

    def on_show(event: tk.Event) -> None:
        if event.widget is dialog and dialog.grab_current() is None:
            dialog.grab_set()
            source.focus_set()

    dialog.bind("<Unmap>", on_hide, add="+")
    dialog.bind("<Map>", on_show, add="+")
