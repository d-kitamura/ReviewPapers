"""Exercise the hover delay, rich text rendering and cancellation in Tk."""

import sys
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fitz
from PIL import Image

from packages.review import preview, texrender
from packages.review.editor import CommentEditor
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin


def inline_render(operation, *args):
    # Keep the fake images and the instrumented compiler local in tests of
    # Tk delivery. Real cross-process calls are exercised in test_pdfworker.
    return operation(*args)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.root = root
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0)
        self.errors = []
        root.report_callback_exception = lambda _, error, trace: self.errors.append(error)
        self.app = app = ReviewApp(root)
        with fitz.open() as doc:
            doc.new_page(width=600, height=800)
            pdf = doc.tobytes()
        self.first = new_comment_pin(0, 80, 90, "変更する", TextSelection(
            "対象", [(80, 100, 180, 115), (80, 130, 120, 145)]))
        self.second = new_comment_pin(0, 250, 190, "別のコメント", color="pink")
        record = ReviewRecord("paper", "paper", "paper.pdf", comments=[self.first, self.second])
        app._start(Project(pdf, record))
        self.addCleanup(app.doc.close)
        app.editor.open = Mock()
        self.preview = app._preview
        self.addCleanup(self.preview.hide)
        self.wait_for(lambda: bool(app.page_layout))
        self.assertEqual(preview.HOVER_MS, 250)
        delay = patch.object(preview, "HOVER_MS", 10)
        delay.start()
        self.addCleanup(delay.stop)

    def wait_for(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if condition():
                return
            time.sleep(.01)
        self.fail("Tk did not reach the expected state")

    def event(self, x, y):
        app = self.app
        return SimpleNamespace(x=round(x * app.zoom + app.page_layout[0]["x0"]),
                               y=round(y * app.zoom))

    def body(self):
        return next(w for w in self.preview._box.winfo_children() if isinstance(w, tk.Text))

    def test_range_and_pin_preview_do_not_consume_click_or_change_document(self):
        app = self.app
        for event in (self.event(100, 138), self.event(*app._pin_layout.centers[self.first.id])):
            app._on_hover(event)
            self.assertIsNone(self.preview._box)
            self.wait_for(lambda: self.preview._box is not None)
            self.assertEqual(self.body().get("1.0", "end-1c"), self.first.text)
            self.assertIsNone(app.root.grab_current())
            box = self.preview._box
            self.assertTrue(box.winfo_ismapped())
            self.assertGreater(box.winfo_y(), event.y)
            app._on_canvas_button_press(event)
            self.assertIsNone(self.preview._box)
            app._on_canvas_button_release(event)
            self.assertIs(app.editor.open.call_args.args[1], self.first)
        self.assertFalse(app.dirty)
        self.assertEqual(len(app.record.comments), 2)

    def test_leave_drag_and_scroll_cancel_pending_or_visible_preview(self):
        app = self.app
        event = self.event(100, 106)
        app._on_hover(event)
        app._on_leave(None)
        self.assertIsNone(self.preview._timer)
        app._on_hover(event)
        self.wait_for(lambda: self.preview._box is not None)
        app.canvas.yview_scroll(30, "units")
        self.wait_for(lambda: self.preview._box is None)
        app._on_canvas_button_press(event)
        app._on_hover(event)
        self.assertIsNone(self.preview.pin)
        self.assertIsNone(self.preview._timer)

    def test_long_comment_stays_inside_lower_right_edge(self):
        canvas = self.app.canvas
        w, h = canvas.winfo_width(), canvas.winfo_height()
        self.first.text = "長い説明をここに入力します。" * 100
        self.preview.hover(self.first, w - 2, h - 2)
        self.wait_for(lambda: self.preview._box is not None)
        box = self.preview._box
        self.assertGreaterEqual(box.winfo_x(), 0)
        self.assertLessEqual(box.winfo_x() + box.winfo_width(), w)
        self.assertGreaterEqual(box.winfo_y(), 0)
        self.assertLess(box.winfo_y() + box.winfo_height(), h - 2)
        self.assertIn("続き", box.winfo_children()[1].cget("text"))
        self.app._on_leave(None)
        self.assertIsNone(self.preview._box)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_inline_display_and_unrenderable_source(self, render):
        render.side_effect = [Image.new("RGB", (45, 20)), Image.new("RGB", (600, 80)),
                              ValueError("formula")]
        self.first.text = r"ここで $\bm{x}_i$ とする。\begin{align*}a &= b\end{align*}$z$"
        self.preview.hover(self.first, 20, 50)
        self.wait_for(lambda: bool(self.preview._photos))
        self.assertEqual(len(self.body().image_names()), 2)
        first, display, last = render.call_args_list
        pixels = self.body().winfo_fpixels("11p")
        self.assertAlmostEqual(first.kwargs["scale"] * 9.96264, pixels, places=3)
        self.assertEqual(display.kwargs["scale"], 2.0 * self.preview.scale)
        self.assertEqual(last.kwargs["scale"], first.kwargs["scale"])
        self.assertIn("$z$", self.body().get("1.0", "end-1c"))
        self.assertLess(self.preview._photos[1].width(), self.body().winfo_width())
        self.preview.hide()
        self.first.text = "途中の数式 $x"
        self.preview.hover(self.first, 20, 50)
        self.wait_for(lambda: self.preview._box is not None)
        self.assertEqual(self.body().get("1.0", "end-1c"), self.first.text)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_late_math_cannot_replace_another_comment(self, render):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(*args, **kwargs):
            started.set()
            release.wait(2)
            return Image.new("RGB", (50, 20))

        render.side_effect = slow
        self.first.text = "$x$ と $y$"
        self.preview.hover(self.first, 10, 20)
        self.wait_for(started.is_set)
        self.preview.hover(self.second, 30, 60)
        self.wait_for(lambda: self.preview._box is not None)
        release.set()
        self.wait_for(lambda: not self.preview.previews.thread.is_alive())
        self.assertEqual(self.body().get("1.0", "end-1c"), self.second.text)
        self.assertEqual(render.call_count, 1)

    def open_editor(self):
        editor = CommentEditor(self.root, 1)
        editor.open(0, None, None, "yellow", Mock(), Mock())
        dialog = editor._active
        dialog.attributes("-alpha", 0)
        self.root.update()

        def all_children(parent):
            for child in parent.winfo_children():
                yield child
                yield from all_children(child)

        contents = list(all_children(dialog))
        source, output = [w for w in contents if isinstance(w, tk.Text)]
        actions = {w["text"]: w for w in contents if w.winfo_class() == "TButton"}
        self.addCleanup(lambda: actions["キャンセル"].invoke() if editor._active else None)
        return editor, source, output, actions

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_editor_keeps_rendered_images_during_ime_commits_until_replacement(self, render):
        editor, source, output, buttons = self.open_editor()
        render.side_effect = lambda *args, **kw: Image.new("RGB", (40, 18))
        source.insert("1.0", r"式 $x_1$ と \begin{align}x &= y\end{align}")
        buttons["再表示"].invoke()
        self.wait_for(lambda: len(output.image_names()) == 2)
        first, display = render.call_args_list
        self.assertAlmostEqual(first.kwargs["scale"] * 9.96264, output.winfo_fpixels("11p"), places=3)
        self.assertEqual(display.kwargs["scale"], 2.5 * editor.UI_SCALE)
        shown = output.get("1.0", "end-1c")
        images = output.image_names()
        for phrase in ("ここで", "変数を", "定義する。"):
            source.insert("end", phrase)
            self.root.update()
            self.assertEqual(output.get("1.0", "end-1c"), shown)
            self.assertEqual(output.image_names(), images)
            for name in images:
                self.assertEqual(output.tk.call("image", "width", name), 40)
        self.wait_for(lambda: "ここで変数を定義する。" in output.get("1.0", "end-1c"))
        self.assertEqual(len(output.image_names()), 2)
        source.insert("end", "$x")
        buttons["再表示"].invoke()
        self.wait_for(lambda: "TeXエラー" in output.get("1.0", "end-1c"))
        self.assertFalse(output.image_names())
        source.delete("1.0", "end")
        buttons["再表示"].invoke()
        self.wait_for(lambda: "コメントを入力すると" in output.get("1.0", "end-1c"))

    def test_edits_invalidate_before_debounce_and_only_latest_can_run(self):
        editor, source, output, buttons = self.open_editor()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        original = preview.render_parts

        def delayed(text, scale):
            seen.append(text)
            result = original(text, scale)
            if text == "OLD":
                started.set()
                release.wait(4)  # Deliberately ignore cancellation.
            return result

        def enter(text, refresh=True):
            source.delete("1.0", "end")
            source.insert("1.0", text)
            self.root.update()
            if refresh:
                buttons["再表示"].invoke()
                self.root.update()

        with patch.object(preview, "render_parts", side_effect=delayed):
            enter("FIRST")
            self.wait_for(lambda: output.get("1.0", "end-1c") == "FIRST")
            enter("OLD")
            self.wait_for(started.is_set)
            worker = editor.previews.thread
            for text in ("SKIP1", "SKIP2", "SKIP3"):
                enter(text)
                self.assertIs(editor.previews.thread, worker)
            enter("NEW", refresh=False)
            self.assertEqual(output.get("1.0", "end-1c"), "FIRST")
            release.set()
            self.wait_for(lambda: not worker.is_alive())
            self.assertNotIn("OLD", output.get("1.0", "end-1c"))
            self.wait_for(lambda: output.get("1.0", "end-1c") == "NEW")
            self.assertEqual(seen, ["FIRST", "OLD", "NEW"])

    @patch("packages.review.preview.pdfworker.run", inline_render)
    def test_closing_editor_reaps_compiler_and_cancels_pending_update(self):
        editor, source, output, buttons = self.open_editor()
        command = [sys.executable, "-I", "-c", "import time; time.sleep(20)"]
        started = threading.Event()
        processes = []
        popen = texrender.subprocess.Popen

        def launch(*args, **kwargs):
            child = popen(*args, **kwargs)
            processes.append(child)
            started.set()
            return child

        with TemporaryDirectory() as tmp, patch.object(texrender, "default_cache_dir", return_value=tmp), \
                patch.object(texrender, "_compiler", return_value=(command, None)), \
                patch.object(texrender.subprocess, "Popen", side_effect=launch):
            source.insert("1.0", "OLD $x$ and $y$")
            buttons["再表示"].invoke()
            self.wait_for(started.is_set)
            worker = editor.previews.thread
            source.insert("end", " NEW")
            self.root.update()
            buttons["キャンセル"].invoke()
            self.wait_for(lambda: not worker.is_alive())
            self.assertFalse(output.winfo_exists())
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].poll())
            self.assertIsNone(editor.previews._timer)
            self.assertIsNone(editor.previews._owner)
