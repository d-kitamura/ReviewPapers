"""Cooperative cancellation scoped to one PDF export or math preview worker."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import threading


class ExportCancelled(Exception):
    """Stop without presenting a TeX warning or a save error."""


class ExportControl:
    def __init__(self, stop=None):
        self._lock = threading.Lock()
        # A child observes the parent signal. Only the parent ever commits.
        self._cancelled = stop if stop is not None else threading.Event()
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
        # Give nested renderers one token, isolated from all other tasks.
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
