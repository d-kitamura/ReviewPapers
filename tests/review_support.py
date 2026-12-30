"""Shared test setup for Tk widget traversal and synchronous save decisions."""

import gc
from io import BytesIO
import time
import tkinter as tk
from unittest.mock import Mock

from PIL import Image

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.session import EditSession


class ReviewWindowMixin:
    """Drive real Tk events, including callbacks raised during modal dialogs."""

    def start_window(self):
        # Release any previous Tcl interpreter on the UI thread before a
        # background worker has an opportunity to trigger cyclic GC.
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.errors = []
        self.addCleanup(self._destroy_window)
        self.root.attributes("-alpha", 0)
        self.root.report_callback_exception = lambda _, error, tb: self.errors.append(error)
        self.app = ReviewApp(self.root)

    def wait(self, ready, timeout=8):
        deadline = time.monotonic() + timeout
        while True:
            self.root.update()
            if self.errors:
                raise self.errors.pop(0)
            if ready():
                return
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for Tk")
            time.sleep(.01)

    def _destroy_window(self):
        app = getattr(self, "app", None)
        try:
            if app is not None:
                if app.home.winfo_exists():
                    app.home.destroy()  # let the drop target unregister first
                app._cancel_resize()
                app.backups.close()
                if app.doc is not None and not app.doc.is_closed:
                    app.doc.close()
            for timer in self.root.tk.call("after", "info"):
                # Stop the event only. Its owning widget (often a child)
                # unregisters its own Python command during destroy().
                self.root.tk.call("after", "cancel", timer)
        finally:
            self.root.destroy()
            self.app = self.root = None
        if self.errors:
            raise self.errors[0]


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def marker_pixels(canvas, item):
    """Read the actual Tk sprite without depending on internal image IDs."""
    image = canvas.itemcget(item, "image")
    data = canvas.tk.call(image, "data", "-format", "png")
    return Image.open(BytesIO(data)).convert("RGBA")


def canvas_session(record):
    # Canvas tests supply the open document separately. No file I/O is needed.
    return EditSession(Project(b"", record))


def review_window(project, work_path=None):
    """Exercise production decisions and real dirty state without a Tk event loop."""
    app = ReviewApp.__new__(ReviewApp)
    app.root = Mock()
    app.editor = Mock()
    app.editor.resume_if_open.return_value = False
    app.session = EditSession(project, unsaved=True)
    app.history.mark_saved = Mock(wraps=app.history.mark_saved)
    app.busy = False
    app.status = Mock()
    app.work_path = work_path
    app._current_view = Mock(return_value=None)
    app._checkpoint = Mock()
    app._refresh = Mock()
    app._run = lambda _, operation, done, **options: done(operation())
    return app
