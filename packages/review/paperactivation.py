"""Activate the Windows manuscript without turning the same click into a note."""

import sys
import tkinter as tk

if sys.platform == "win32":
    import ctypes as ct
    from ctypes import wintypes as wt

    from packages.review import winsubclass as win

    _WM_MOUSEACTIVATE = 0x0021
    _HTCLIENT = 1
    _WM_LBUTTONDOWN = 0x0201
    _WM_LBUTTONDBLCLK = 0x0203
    _MA_ACTIVATE = 1
    _MA_ACTIVATEANDEAT = 2

    _user = ct.WinDLL("user32", use_last_error=True)
    # All ReviewPapers windows share one Tk thread. A non-null active HWND
    # includes the comment list and editor as well as the main window.
    _active_window = win.api(_user, "GetActiveWindow", wt.HWND)

    @win.SubclassProc
    def _canvas_proc(hwnd, message, wparam, lparam, subclass_id, _data):
        if message == win.WM_NCDESTROY:
            win.remove(hwnd, _canvas_proc, subclass_id)
        if (message == _WM_MOUSEACTIVATE and (lparam & 0xFFFF) == _HTCLIENT
                and (lparam >> 16) in (_WM_LBUTTONDOWN, _WM_LBUTTONDBLCLK)
                and not _active_window()):
            # Windows can also send WM_MOUSEACTIVATE to an already active
            # canvas. Only consume a press that activates the application.
            # A release alone starts no gesture. Respect the parent's veto.
            result = win.forward(hwnd, message, wparam, lparam)
            return _MA_ACTIVATEANDEAT if result == _MA_ACTIVATE else result
        return win.forward(hwnd, message, wparam, lparam)


def guard_activation_click(canvas: tk.Canvas) -> None:
    """Scope the hook to the paper, leaving scrollbars and toolbars alone."""
    if sys.platform == "win32":
        # Reinstalling the same procedure and ID on remap is idempotent.
        canvas.bind("<Map>", lambda _: win.install(canvas.winfo_id(), _canvas_proc, 1, 0), add="+")
