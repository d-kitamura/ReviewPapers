"""Native caption buttons and modal restore for the comment editor."""

import sys
import tkinter as tk
from tkinter import ttk

from packages.review.tkinput import modal_while_visible

if sys.platform == "win32":
    import ctypes as ct
    from ctypes import wintypes as wt

    _user = ct.WinDLL("user32", use_last_error=True)
    _GWL_STYLE = -16
    _CAPTION_BUTTONS = 0x00030000  # WS_MINIMIZEBOX | WS_MAXIMIZEBOX

    def _api(name, result, *args):
        fn = getattr(_user, name)
        fn.argtypes, fn.restype = args, result
        return fn

    _ancestor = _api("GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    _get = _api("GetWindowLongW", wt.LONG, wt.HWND, ct.c_int)
    _set = _api("SetWindowLongW", wt.LONG, wt.HWND, ct.c_int, wt.LONG)
    _refresh = _api("SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ct.c_int, ct.c_int,
                    ct.c_int, ct.c_int, wt.UINT)

    def _add_buttons(dialog: tk.Toplevel) -> None:
        # Tk rebuilds the transient's native frame when the owner is restored.
        hwnd = _ancestor(dialog.winfo_id(), 2)  # GA_ROOT
        style = _get(hwnd, _GWL_STYLE)
        if style and style & _CAPTION_BUTTONS != _CAPTION_BUTTONS:
            _set(hwnd, _GWL_STYLE, style | _CAPTION_BUTTONS)
            # SWP_FRAMECHANGED without moving, resizing, raising or activating.
            _refresh(hwnd, None, 0, 0, 0, 0, 0x0037)


def _allow_paper_navigation(dialog: tk.Toplevel, source: tk.Text, root: tk.Tk,
                            paper: tk.Canvas | None, scrollbars: tuple[ttk.Scrollbar, ...]) -> None:
    """Keep the manuscript readable without starting a second edit.

    Windows skips a disabled owner when locating the wheel target. A Tk grab
    instead blocks SC_MINIMIZE. Filter the owner's input before its widget
    and class bindings, leaving the editor and its scrollable panes untouched.
    """
    tag = f"ReviewPaperGuard:{dialog}"
    guarded = []

    def protect(widget: tk.Misc) -> None:
        if isinstance(widget, tk.Toplevel):
            return
        guarded.append(widget)
        widget.bindtags((tag, *widget.bindtags()))
        for child in widget.winfo_children():
            protect(child)

    def filter_input(event: tk.Event) -> str | None:
        if event.widget is paper and event.type == tk.EventType.MouseWheel:
            return None  # Reuse the canvas's scroll and pointer-centred Ctrl+wheel zoom.
        if event.widget in scrollbars:
            # Keep the complete ttk press/drag/release sequence, including
            # stopping arrow auto-repeat. Return to typing only after release.
            if event.type == tk.EventType.ButtonRelease and dialog.winfo_viewable():
                source.focus_set()
            return None
        if event.type == tk.EventType.ButtonPress and dialog.winfo_viewable():
            source.focus_set()
        return "break"

    # Only the two manuscript bars may receive drag events. The horizontal
    # bar already exists when hidden, so it also works after the first zoom.
    sequences = ("<KeyPress>", "<KeyRelease>", "<Motion>")
    for sequence in sequences:
        root.bind_class(tag, sequence, "break")
    callbacks = {seq: root.bind_class(tag, seq, filter_input)
                 for seq in ("<ButtonPress>", "<ButtonRelease>", "<B1-Motion>",
                             "<B2-Motion>", "<Enter>", "<MouseWheel>")}
    protect(root)

    def release(event: tk.Event) -> None:
        if event.widget is not dialog:
            return
        for widget in guarded:
            if widget.winfo_exists():
                widget.bindtags(tuple(t for t in widget.bindtags() if t != tag))
        for sequence in (*sequences, *callbacks):
            root.unbind_class(tag, sequence)
        # bind_class registers Python callbacks on the root, not the dialog.
        for command in callbacks.values():
            root.deletecommand(command)

    # Keep the guard across minimize/restore, including the parent's first map.
    dialog.bind("<Destroy>", release, add="+")


def modal_editor(dialog: tk.Toplevel, source: tk.Text, root: tk.Tk,
                 paper: tk.Canvas | None, scrollbars: tuple[ttk.Scrollbar, ...]) -> None:
    """Keep one taskbar entry and one draft, including during Show Desktop."""
    if sys.platform != "win32":
        modal_while_visible(dialog, source)
        return

    _allow_paper_navigation(dialog, source, root, paper, scrollbars)
    zoomed = False
    restore_zoom = False

    def show(event: tk.Event) -> None:
        nonlocal zoomed, restore_zoom
        if event.widget is not dialog:
            return
        _add_buttons(dialog)
        if restore_zoom:
            restore_zoom = False
            dialog.state("zoomed")
        zoomed = dialog.state() == "zoomed"
        source.focus_set()

    def hide(event: tk.Event) -> None:
        nonlocal restore_zoom
        if event.widget is not dialog:
            return
        restore_zoom = zoomed
        # The editor has no separate taskbar button. Minimizing the owner
        # (Win+D) instead produces a "withdrawn" child.
        if dialog.state() == "iconic" and root.state() != "iconic":
            root.iconify()

    dialog.bind("<Map>", show, add="+")
    dialog.bind("<Unmap>", hide, add="+")
