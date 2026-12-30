"""Portable reading positions and optional machine-local resume data."""

from dataclasses import asdict
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.viewstate import ViewState, cache_path, load_local, remember_local


class ViewStateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        env = patch.dict(os.environ, LOCALAPPDATA=str(folder), XDG_CACHE_HOME=str(folder))
        env.start()
        self.addCleanup(env.stop)
        pdf = folder / "原稿.pdf"
        self.path = folder / "draft.rps"
        with fitz.open() as doc:
            for width in (600, 500, 600, 560, 600):
                doc.new_page(width=width, height=800)
            doc.save(pdf)
        self.project = Project.from_pdf(pdf)
        self.project.record.comments.append(new_comment_pin(1, 70, 150, "未変更"))
        self.view = ViewState(2, 342.25, 123.75, 175)

    def test_v1_without_view_and_unknown_metadata(self):
        self.project.save(self.path)
        self.assertIsNone(Project.load(self.path).view)
        with ZipFile(self.path) as archive:
            old = json.loads(archive.read("review.json"))
        self.assertEqual(set(old), {"version", "record"})
        self.project.view = self.view
        self.project.save(self.path)
        with ZipFile(self.path) as archive:
            self.assertEqual(set(archive.namelist()), {"original.pdf", "review.json"})
            current = json.loads(archive.read("review.json"))
            self.assertEqual(current.pop("view"), asdict(self.view))
            self.assertEqual(current, old)
            self.assertEqual(archive.read("original.pdf"), self.project.pdf)
        self.assertEqual(Project.load(self.path).view, self.view)

    def test_invalid_view_never_blocks_a_valid_review(self):
        valid = asdict(self.view)
        for view in [[], None, "bad", {}, {"zoom": 250}, valid | {"x": float("inf")},
                     valid | {"x": None}, valid | {"y": float("nan")}, valid | {"page": -1},
                     valid | {"zoom": 174}, valid | {"zoom": "175"}, valid | {"page": True},
                     valid | {"y": 10**1000}]:
            data = {"version": 1, "record": asdict(self.project.record), "view": view}
            with ZipFile(self.path, "w") as archive:
                archive.writestr("review.json", json.dumps(data))
                archive.writestr("original.pdf", self.project.pdf)
            restored = Project.load(self.path)
            self.assertIsNone(restored.view)
            self.assertEqual(restored.record, self.project.record)

    def test_cache_handles_corruption_and_does_not_follow_a_replaced_work_file(self):
        self.project.save(self.path)
        cache = cache_path(self.path)
        remember_local(cache, self.view)
        self.assertEqual(load_local(cache), self.view)
        self.assertEqual(json.loads(cache.read_text()), asdict(self.view))
        cache.write_bytes(b"broken")
        self.assertIsNone(load_local(cache))
        self.project.record.comments.clear()
        self.project.save(self.path)
        self.assertNotEqual(cache, cache_path(self.path))
        remember_local(self.path / "invalid", self.view)
        self.assertIsNone(load_local(self.path / "invalid"))

    def open_app(self, width=960):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        root.attributes("-alpha", 0.0)
        app = ReviewApp(root)
        root.geometry(f"{width}x680")
        # Follow the real open path so a short TEMP alias and the long
        # destination after saving share the same local view cache.
        with patch.object(app, "_run", side_effect=lambda _, fn, done, **kw: done(fn())):
            app._read_work(self.path)

        def cleanup():
            if not app.doc.is_closed:
                # Test cases reuse the Tk event loop in one process.
                if app._resize_after_id is not None:
                    root.after_cancel(app._resize_after_id)
                app.doc.close()
                root.destroy()

        self.addCleanup(cleanup)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            root.update()
            if app.page_layout and not app._resize_after_id:
                break
            time.sleep(.01)
        self.assertTrue(app.page_layout)
        return app

    def assert_view(self, app, expected):
        actual = app._current_view()
        self.assertEqual((actual.page, actual.zoom), (expected.page, expected.zoom))
        self.assertAlmostEqual(actual.x, expected.x, delta=1)
        self.assertAlmostEqual(actual.y, expected.y, delta=1)
        self.assertFalse(app.dirty)

    def test_resume_after_scroll_without_saving_and_on_another_machine(self):
        self.project.view = self.view
        self.project.save(self.path)
        original = self.path.read_bytes()
        app = self.open_app()
        self.assert_view(app, self.view)
        app.canvas.xview_scroll(36, "units")
        app.canvas.yview_scroll(120, "units")
        app.root.update()
        later = app._current_view()
        self.assertNotEqual(later, self.view)
        app._close()
        self.assertEqual(self.path.read_bytes(), original)
        reopened = self.open_app(width=800)
        self.assert_view(reopened, later)
        reopened._close()
        with patch("packages.review.app.cache_path", return_value=None):
            self.assert_view(self.open_app(width=800), self.view)

    def test_real_wheel_timer_preserves_anchor_and_save_flushes_pending_zoom(self):
        self.project.save(self.path)
        app = self.open_app()
        x, y = 270, 240
        before = app._page_point(x, y, 0)
        with patch.object(app, "_rebuild_page_layout", wraps=app._rebuild_page_layout) as draw:
            for _ in range(3):
                app.canvas.event_generate("<MouseWheel>", x=x, y=y, state=4, delta=120)
            self.assertIsNotNone(app._zoom_after_id)
            deadline = time.monotonic() + 3
            while app._zoom_after_id and time.monotonic() < deadline:
                app.root.update()
                time.sleep(.005)
            self.assertIsNone(app._zoom_after_id)
            draw.assert_called_once_with((x, y))
        self.assertEqual(app.zoom_percent, 150)
        for old, new in zip(before, app._page_point(x, y, 0)):
            self.assertAlmostEqual(old, new, delta=1)
        app.canvas.event_generate("<MouseWheel>", x=x, y=y, state=4, delta=-120)
        with patch.object(app, "_run", side_effect=lambda _, fn, done, **kw: done(fn())):
            app._save()
        self.assertIsNone(app._zoom_after_id)
        self.assertEqual(Project.load(self.path).view.zoom, 125)
        app.canvas.event_generate("<MouseWheel>", x=x, y=y, state=4, delta=120)
        app._on_canvas_configure(None)
        app._close()
        self.assertIsNone(app._resize_after_id)
        self.assertIsNone(app._zoom_after_id)
        self.assertEqual(self.open_app().zoom_percent, 150)

    def test_save_uses_live_view_and_bad_page_uses_default(self):
        self.project.view = ViewState(200, 40, 30, 350)
        self.project.save(self.path)
        app = self.open_app()
        self.assertEqual(app.zoom_percent, 100)
        self.assertEqual(app._current_view().page, 0)
        app._zoom_center(200)
        # Wait for the scrollbar to settle, just as on initial load.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            app.root.update()
            if app._resize_after_id is None:
                break
            time.sleep(.01)
        self.assertIsNone(app._resize_after_id)
        app.canvas.yview_moveto(0.45)
        current = app._current_view()
        self.assertEqual(current.page, 2)
        with patch.object(app, "_run", side_effect=lambda _, fn, done, **kw: done(fn())):
            app._save()
        self.assertEqual(Project.load(self.path).view, current)
        self.assertFalse(app.dirty)
