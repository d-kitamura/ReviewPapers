"""Receive one local file from Explorer while the welcome screen is visible."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sys
from tkinter import ttk


if sys.platform == "win32":
    import ctypes as ct
    from ctypes import wintypes as wt

    from packages.review import winsubclass as win

    WM_DROPFILES = 0x0233
    _SUBCLASS_ID = 1
    _ancestor = win.api(ct.windll.user32, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    _shell = ct.windll.shell32
    _accept = win.api(_shell, "DragAcceptFiles", None, wt.HWND, wt.BOOL)
    _query = win.api(_shell, "DragQueryFileW", wt.UINT, wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)
    _finish = win.api(_shell, "DragFinish", None, wt.HANDLE)

    # The callback must stay alive as long as Windows holds its address.
    # Never run a dialog, perform file I/O or call Tk inside a window procedure.
    _targets: dict[int, WelcomeDrop] = {}

    def _read_path(handle: int) -> str:
        if _query(handle, 0xFFFFFFFF, None, 0) != 1:
            return ""
        length = _query(handle, 0, None, 0)
        buffer = ct.create_unicode_buffer(length + 1)
        if length and _query(handle, 0, buffer, len(buffer)) == length:
            return buffer.value
        return ""

    @win.SubclassProc
    def _window_proc(hwnd, message, wparam, lparam, subclass_id, _data):
        if message == WM_DROPFILES:
            try:
                target = _targets.get(hwnd)
                if target is not None and target.pending is None:
                    target.pending = _read_path(wparam)
            finally:
                _finish(wparam)
            return 0
        if message == win.WM_NCDESTROY:
            _targets.pop(hwnd, None)
            win.remove(hwnd, _window_proc, subclass_id)
        return win.forward(hwnd, message, wparam, lparam)


class WelcomeDrop:
    """Tie the shell registration and the Tk timer to the welcome frame."""

    def __init__(self, home: ttk.Frame, receive: Callable[[Path | None], None]):
        self.home = home
        self.receive = receive
        self.pending: str | None = None
        self.hwnd = None
        self.hint = None
        self.timer = None
        if sys.platform == "win32":
            home.bind("<Map>", self._attach, add="+")
            home.bind("<Destroy>", self._detach, add="+")

    def _attach(self, _event):
        # Tk's widget is a child of the real top-level window (GA_ROOT).
        hwnd = _ancestor(self.home.winfo_id(), 2)
        if not hwnd or hwnd in _targets or not win.install(hwnd, _window_proc, _SUBCLASS_ID, 0):
            return
        self.hwnd = hwnd
        _targets[hwnd] = self
        _accept(hwnd, True)
        if self.hint is None:
            self.hint = ttk.Label(self.home, text="PDF または .rps をここにドロップ", style="Muted.TLabel")
            self.hint.pack(pady=6)
        self.timer = self.home.after(80, self._poll)

    def _poll(self):
        self.timer = self.home.after(80, self._poll)
        path, self.pending = self.pending, None
        if path is not None and self.home.grab_current() is None:
            self.receive(Path(path) if path else None)

    def _detach(self, _event):
        if self.timer:
            self.home.after_cancel(self.timer)
            self.timer = None
        if _targets.get(self.hwnd) is self:
            _accept(self.hwnd, False)
            win.remove(self.hwnd, _window_proc, _SUBCLASS_ID)
            del _targets[self.hwnd]
        self.hwnd = None
