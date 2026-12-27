"""Receive one local file from Explorer while the welcome screen is visible."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import sys
from tkinter import ttk


if sys.platform == "win32":
    import ctypes as ct
    from ctypes import wintypes as wt

    WM_DROPFILES = 0x0233
    WM_NCDESTROY = 0x0082
    _SUBCLASS_ID = 1
    _Proc = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                           ct.c_size_t, ct.c_size_t)

    def _api(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
        return fn

    _ancestor = _api(ct.windll.user32, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    _shell = ct.windll.shell32
    _accept = _api(_shell, "DragAcceptFiles", None, wt.HWND, wt.BOOL)
    _query = _api(_shell, "DragQueryFileW", wt.UINT, wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)
    _finish = _api(_shell, "DragFinish", None, wt.HANDLE)
    _controls = ct.windll.comctl32
    _install = _api(_controls, "SetWindowSubclass", wt.BOOL, wt.HWND, _Proc, ct.c_size_t, ct.c_size_t)
    _remove = _api(_controls, "RemoveWindowSubclass", wt.BOOL, wt.HWND, _Proc, ct.c_size_t)
    _next = _api(_controls, "DefSubclassProc", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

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

    @_Proc
    def _window_proc(hwnd, message, wparam, lparam, subclass_id, _data):
        if message == WM_DROPFILES:
            try:
                target = _targets.get(hwnd)
                if target is not None and target.pending is None:
                    target.pending = _read_path(wparam)
            finally:
                _finish(wparam)
            return 0
        if message == WM_NCDESTROY:
            _targets.pop(hwnd, None)
            _remove(hwnd, _window_proc, subclass_id)
        return _next(hwnd, message, wparam, lparam)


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
        if not hwnd or hwnd in _targets or not _install(hwnd, _window_proc, _SUBCLASS_ID, 0):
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
            _remove(self.hwnd, _window_proc, _SUBCLASS_ID)
            del _targets[self.hwnd]
        self.hwnd = None
