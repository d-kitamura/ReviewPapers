"""Native caption buttons and modal restore for the comment editor."""

import sys
import tkinter as tk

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


def modal_editor(dialog: tk.Toplevel, source: tk.Text, root: tk.Tk) -> None:
    """Keep one taskbar entry and one draft, including during Show Desktop."""
    if sys.platform != "win32":
        modal_while_visible(dialog, source)
        return

    # On Windows a Tk grab blocks SC_MINIMIZE. Disable just the owner while
    # the editor is visible. Release it before minimizing or closing so that
    # the taskbar can restore the owner even when the editor is hidden.
    zoomed = False
    restore_zoom = False

    def show(event: tk.Event) -> None:
        nonlocal zoomed, restore_zoom
        if event.widget is not dialog:
            return
        _add_buttons(dialog)
        root.attributes("-disabled", True)
        if restore_zoom:
            restore_zoom = False
            dialog.state("zoomed")
        zoomed = dialog.state() == "zoomed"
        source.focus_set()

    def hide(event: tk.Event) -> None:
        nonlocal restore_zoom
        if event.widget is not dialog:
            return
        root.attributes("-disabled", False)
        if event.type == tk.EventType.Unmap:
            restore_zoom = zoomed
            # A transient has no separate taskbar button. The owner's own
            # minimize (Win+D) instead produces a "withdrawn" child.
            if dialog.state() == "iconic" and root.state() != "iconic":
                root.iconify()

    dialog.bind("<Map>", show, add="+")
    dialog.bind("<Unmap>", hide, add="+")
    dialog.bind("<Destroy>", hide, add="+")
