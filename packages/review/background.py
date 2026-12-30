"""One background operation per call. Only the event loop touches the UI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import queue
import threading

from packages.review.pdfcompose import ExportProgress


@dataclass(frozen=True)
class Outcome:
    # SaveFlow can *return* an exception for a retry decision. A raised
    # exception belongs to the task error path, never to that decision.
    value: object = None
    error: Exception | None = None


def run_in_background(after: Callable, operation: Callable[[], object],
                      finish: Callable[[Outcome], None], *,
                      progress: queue.SimpleQueue[ExportProgress] | None = None,
                      on_progress: Callable[[ExportProgress], None] | None = None) -> None:
    """Schedule one completion, including when the thread cannot start."""
    results = queue.SimpleQueue()

    def worker():
        try:
            outcome = Outcome(value=operation())
        except Exception as exc:
            outcome = Outcome(error=exc)
        results.put(outcome)

    def poll():
        # Fast pages may arrive between two frames. Draw the newest update,
        # and never delay completion to animate intermediate progress.
        if progress is not None and on_progress is not None:
            latest = None
            try:
                while True:
                    latest = progress.get_nowait()
            except queue.Empty:
                if latest is not None:
                    on_progress(latest)
        try:
            outcome = results.get_nowait()
        except queue.Empty:
            after(60, poll)
        else:
            # No pending timer when finish opens a modal or starts a retry.
            finish(outcome)

    try:
        threading.Thread(target=worker, daemon=True).start()
    except RuntimeError as exc:
        results.put(Outcome(error=exc))
    after(60, poll)
