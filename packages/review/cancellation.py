"""Cooperative cancellation scoped to a single PDF export worker."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import threading


class ExportCancelled(Exception):
    """Stop without presenting a TeX warning or a save error."""


class ExportControl:
    def __init__(self):
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._committing = False

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def request(self) -> bool:
        # The GUI must never wait for a filesystem operation under this lock.
        with self._lock:
            if self._committing:
                return False
            self._cancelled.set()
            return True

    def begin_commit(self) -> None:
        # Exactly one side wins the race between Cancel and os.replace.
        with self._lock:
            if self.cancelled:
                raise ExportCancelled
            self._committing = True

    @contextmanager
    def active(self):
        # Nested renderers share this export, never a preview or another window.
        token = current_export.set(self)
        try:
            checkpoint()
            yield
        finally:
            current_export.reset(token)


current_export: ContextVar[ExportControl | None] = ContextVar("current_export", default=None)


def checkpoint() -> None:
    control = current_export.get()
    if control is not None and control.cancelled:
        raise ExportCancelled
