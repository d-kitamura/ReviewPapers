"""Scope a PDF worker and the compilers it starts to one Windows job."""

from __future__ import annotations

from contextlib import contextmanager
import sys

if sys.platform == "win32":
    import ctypes as ct
    from ctypes import wintypes as wt

    # Preserve the native alignment on both 32- and 64-bit Python.
    # https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information
    class _BasicLimits(ct.Structure):
        _fields_ = [
            ("process_time", ct.c_int64), ("job_time", ct.c_int64),
            ("flags", wt.DWORD), ("min_working_set", ct.c_size_t),
            ("max_working_set", ct.c_size_t), ("process_limit", wt.DWORD),
            ("affinity", ct.c_size_t), ("priority", wt.DWORD), ("scheduling", wt.DWORD),
        ]

    class _ExtendedLimits(ct.Structure):
        _fields_ = [
            ("basic", _BasicLimits), ("io_counters", ct.c_uint64 * 6),
            ("memory_limits_and_peaks", ct.c_size_t * 4),
        ]

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateJobObjectW
    _create.argtypes = [ct.c_void_p, wt.LPCWSTR]
    _create.restype = wt.HANDLE
    _configure = _kernel.SetInformationJobObject
    _configure.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD]
    _configure.restype = wt.BOOL
    _assign = _kernel.AssignProcessToJobObject
    _assign.argtypes = [wt.HANDLE, wt.HANDLE]
    _assign.restype = wt.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = [wt.HANDLE]
    _close.restype = wt.BOOL
    _EXTENDED_LIMIT_INFORMATION = 9
    _KILL_ON_JOB_CLOSE = 0x2000


@contextmanager
def process_tree(process):
    """Only the parent holds the job handle. Never target a process by name."""
    if sys.platform != "win32":
        yield
        return

    job = _create(None, None)
    try:
        if job:
            limits = _ExtendedLimits()
            limits.basic.flags = _KILL_ON_JOB_CLOSE
            if _configure(job, _EXTENDED_LIMIT_INFORMATION, ct.byref(limits), ct.sizeof(limits)):
                # On Windows the multiprocessing sentinel is a process handle.
                # Hosts forbidding nested jobs retain cooperative cancellation
                # and direct worker cleanup. Do not break out of their job.
                _assign(job, process.sentinel)
        yield
    finally:
        if job:
            _close(job)
