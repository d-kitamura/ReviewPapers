"""Shared test setup for Tk widget traversal and synchronous save decisions."""

from io import BytesIO
from unittest.mock import Mock

from PIL import Image

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.session import EditSession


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
