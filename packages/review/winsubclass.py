"""Shared Windows subclass signatures for Tk widget message handlers."""

import ctypes as ct
from ctypes import wintypes as wt


def api(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


WM_NCDESTROY = 0x0082
# Keep each decorated callback alive at module scope until its last HWND
# is destroyed. Do not enter Tk from inside the native window procedure.
SubclassProc = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                              ct.c_size_t, ct.c_size_t)
_controls = ct.WinDLL("comctl32", use_last_error=True)
install = api(_controls, "SetWindowSubclass", wt.BOOL, wt.HWND, SubclassProc,
              ct.c_size_t, ct.c_size_t)
remove = api(_controls, "RemoveWindowSubclass", wt.BOOL, wt.HWND, SubclassProc, ct.c_size_t)
forward = api(_controls, "DefSubclassProc", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
