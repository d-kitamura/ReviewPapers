"""Real Tk windows, shell drops, and the cancellation/replace boundary."""

from dataclasses import replace
import gc
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import fitz

from review_support import marker_pixels
from packages.review.markerimage import marker_image
from packages.review import filedrop, pdfworker, texrender
from packages.review.app import ReviewApp
from packages.review.cancellation import ExportCancelled, ExportControl, checkpoint
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.selection import pin_positions
from packages.review.revisions import WorkRevision


class ReviewCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.pdf = self.folder / "日本語 {稿} & spaces.PDF"
        self.work = self.folder / "途中 №1.RPS"
        self.out = self.folder / "結果.pdf"
        with fitz.open() as doc:
            for i in range(3):
                doc.new_page().insert_text((30, 50), f"Page {i}")
            doc.save(self.pdf)
        self.project = Project.from_pdf(self.pdf)
        self.project.record.comments = [new_comment_pin(0, 30, 50, "差し替え")]
        self.project.save(self.work)


class CancellationTests(ReviewCase):
    def test_each_stage_leaves_existing_pdf_and_work_unchanged(self):
        self.project.publish(self.out)
        original = {path: path.read_bytes() for path in (self.out, self.pdf, self.work)}
        for layout in (True, False):
            for label in ("コメント・数式", "保存先のチェック", "原稿を読み込み", "原稿ページ", "リンク", "PDFを保存"):
                with self.subTest(layout=layout, label=label):
                    control = ExportControl()

                    def stop(event):
                        if event.label.startswith(label):
                            control.request()

                    with self.assertRaises(ExportCancelled), control.active():
                        self.project.publish(self.out, two_up=layout, progress=stop)
                    self.assertEqual(set(self.folder.iterdir()), set(original))
                    for path, data in original.items():
                        self.assertEqual(path.read_bytes(), data)
        checkpoint()  # Once outside the export, no cancellation leaks into a new job.

    def test_cancel_during_final_revision_check_removes_temporary_pdf(self):
        control = ExportControl()
        verify = WorkRevision.verify

        def stop(revision, path):
            verify(revision, path)
            self.assertTrue(control.request())

        with patch.object(WorkRevision, "verify", stop), self.assertRaises(ExportCancelled), control.active():
            self.project.publish(self.out)
        self.assertEqual(set(self.folder.iterdir()), {self.pdf, self.work})

    def test_committed_export_cannot_be_reported_as_cancelled(self):
        control = ExportControl()
        with control.active():
            self.project.publish(self.out)
            self.assertFalse(control.request())
        self.assertTrue(self.out.is_file())
        self.assertFalse(control.cancelled)

    def test_cancel_compiler_does_not_prompt_for_raw_math(self):
        control = ExportControl()
        self.project.record.comments[0].text = "$x$"
        # Simulate a slow standalone compiler, independent of the installed TeX.
        command = [sys.executable, "-I", "-c", "import time; time.sleep(10)"]
        launched = threading.Event()
        start = texrender.subprocess.Popen
        processes = []

        def launch(*args, **kwargs):
            child = start(*args, **kwargs)
            processes.append(child)
            launched.set()
            return child

        def stop():
            if launched.wait(3):
                control.request()

        cancel = threading.Thread(target=stop)
        cancel.start()
        with patch.object(texrender, "default_cache_dir", return_value=str(self.folder / "cache")), \
                patch.object(texrender, "_compiler", return_value=(command, None)), \
                patch.object(texrender.subprocess, "Popen", side_effect=launch), \
                self.assertRaises(ExportCancelled), control.active():
            self.project.publish(self.out)
        cancel.join()
        self.assertIsNotNone(processes[0].poll())
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.folder.rglob("cache/**/*.pdf")))


class WindowTests(ReviewCase):
    def setUp(self):
        super().setUp()
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.attributes("-alpha", 0)
        self.errors = []
        self.root.report_callback_exception = lambda _, value, tb: self.errors.append(value)
        self.app = ReviewApp(self.root)
        self.addCleanup(self.close)
        self.root.update()

    def close(self):
        if self.app.doc is not None:
            self.app.doc.close()
        # The home frame owns the file-drop poller. Let its Destroy
        # binding cancel it before cleaning up the root's remaining timers.
        if self.app.home.winfo_exists():
            self.app.home.destroy()
        for timer in self.root.tk.call("after", "info"):
            self.root.after_cancel(timer)
        self.root.destroy()
        if self.errors:
            raise self.errors[0]

    def wait(self, ready):
        until = time.monotonic() + 6
        while not ready():
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if time.monotonic() > until:
                self.fail("Timed out waiting for Tk")
            time.sleep(.01)
        self.root.update()

    def test_button_and_escape_cancel_during_save_then_reissue(self):
        self.app._start(self.project)
        pin = self.app.record.comments[0]
        self.app.session.change(pin, replace(pin, text="変更後"))
        self.assertTrue(self.app.dirty)
        self.root.update()
        view = self.app.export_status
        generate = pdfworker.run

        def delayed(*args, **options):
            generate(*args, **options)
            saved.set()
            resume.wait(5)

        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch("packages.review.app.messagebox.showerror") as error:
            for layout in (True, False):
                saved, resume = threading.Event(), threading.Event()
                with patch.object(pdfworker, "run", side_effect=delayed):
                    self.app._publish(two_up=layout)
                    try:
                        self.wait(saved.is_set)
                        self.assertTrue(view.cancel.winfo_ismapped())
                        self.assertFalse(view.cancel.instate(["disabled"]))
                        if layout:
                            view.cancel.invoke()
                        else:
                            self.app.canvas.focus_force()
                            self.root.update()
                            self.app.canvas.event_generate("<Escape>")
                        self.assertTrue(view.cancel.instate(["disabled"]))
                        self.assertTrue(self.app.busy)
                        self.assertIn("キャンセル中", view.message["text"])
                    finally:
                        resume.set()
                    self.wait(lambda: not self.app.busy)
                    self.assertIn("キャンセルしました", self.app.status["text"])
                    self.assertTrue(self.app.dirty)
                    self.assertIsNone(view.pdf)
                    self.assertFalse(self.out.exists())
            self.app._publish()
            self.wait(lambda: not self.app.busy)
            error.assert_not_called()
            self.assertEqual(view.pdf, self.out)
            self.assertFalse(view.cancel.winfo_ismapped())
            self.assertTrue(self.out.is_file())

    def test_pending_search_resize_and_scroll_wait_for_cancel_then_reissue(self):
        app = self.app
        app._start(self.project)
        self.wait(lambda: app.page_layout and app._resize_after_id is None)
        old = self.pdf.read_bytes() + b"\n% previous issue"
        self.out.write_bytes(old)
        generate = pdfworker.run
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch("packages.review.app.messagebox.showerror") as error:
            for settled in (False, True):
                app._open_search()
                app.search.query.set("Page 2")
                app.search.step(1)
                self.wait(lambda: app.search.active)
                if settled:
                    self.wait(lambda: app._resize_after_id is None)
                else:
                    # Control the exact pending layout even on slow CI hosts.
                    app._on_canvas_configure(None)
                ready, resume = threading.Event(), threading.Event()

                def delayed(*args, **options):
                    generate(*args, **options)
                    ready.set()
                    resume.wait(5)

                with patch.object(app, "_rebuild_page_layout", wraps=app._rebuild_page_layout) as layout, \
                        patch.object(pdfworker, "run", side_effect=delayed):
                    app._publish()
                    try:
                        self.wait(ready.is_set)
                        self.assertIsNone(app._resize_after_id)
                        self.root.geometry("840x590" if settled else "900x630")
                        app.canvas.yview_moveto(0)
                        app.canvas.yview_moveto(.4)
                        self.root.update()
                        self.assertTrue(app._deferred_layout)
                        self.assertIsNone(app._resize_after_id)
                        layout.assert_not_called()
                        app.export_status.cancel.invoke()
                        self.assertTrue(app._export.cancelled)
                    finally:
                        resume.set()
                    self.wait(lambda: not app.busy and app._resize_after_id is None)
                    self.assertEqual(layout.call_count, 1)
                    self.assertEqual(app._layout_width, app.canvas.winfo_width())
                    self.assertEqual(self.out.read_bytes(), old)
                    self.assertTrue(app.canvas.find_withtag("search"))
                app.search.hide()
                self.wait(lambda: app._resize_after_id is None)
            app._publish()
            self.wait(lambda: not app.busy)
            error.assert_not_called()
            self.assertNotEqual(self.out.read_bytes(), old)
            with fitz.open(self.out) as doc:
                self.assertEqual(len(doc), 3)

    def test_long_review_reuses_placement_and_tracks_global_numbering(self):
        app = self.app
        with fitz.open() as doc:
            for i in range(100):
                doc.new_page().insert_text((40, 70), "Text")
            pdf = doc.tobytes()
        pins = [new_comment_pin(i, 40, 70, "Message", TextSelection("Text", [(40, 58, 64, 74)]))
                for i in range(100)]
        project = Project(pdf, ReviewRecord("paper", "paper", "paper.pdf", comments=pins))
        with patch("packages.review.app.pin_positions", wraps=pin_positions) as place:
            app._start(project)
            self.wait(lambda: app.page_layout and app._resize_after_id is None)
            self.assertLessEqual(len(app._highlight_photos), 3)
            self.assertEqual(place.call_count, len(app._photos))
            self.assertLessEqual(len(app._comment_items), 9)
            before = app.canvas.find_withtag("highlight")
            place.reset_mock()
            first = pins[0]
            app.history.change(pins, first, replace(first, text="New text"))
            app._changed()
            app._move_history(False)
            app._move_history(True)
            place.assert_not_called()
            self.assertEqual(app.canvas.find_withtag("highlight"), before)
            app.history.change(pins, first, replace(first, color="pink"))
            app._changed()
            self.assertNotEqual(app.canvas.find_withtag("highlight"), before)
            place.assert_not_called()
            app._go_to_page(83)
            self.root.update()
            self.assertIn(83, app._pin_items)
            self.assertNotIn(0, app._pin_items)
            self.assertFalse(set(before) & app._comment_items.keys())
            self.assertTrue(app._highlight_photos.keys() <= app._photos.keys())

            def assert_displayed(number):
                item, = [i for i in app._pin_items[83] if "pin" in app.canvas.gettags(i)]
                self.assertEqual(marker_pixels(app.canvas, item).tobytes(),
                                 marker_image(number, "yellow", app._pin_radius(number)).tobytes())

            place.reset_mock()
            assert_displayed(84)
            app.history.change(pins, first, None)
            app._changed()
            assert_displayed(83)
            app._move_history(False)
            assert_displayed(84)
            place.assert_not_called()
            self.assertNotIn(first.id, app._pin_layout.centers)
            app._go_to_page(0)
            self.root.update()
            self.assertEqual(place.call_count, 1)
            self.assertIsNot(first, pins[0])
            self.assertIs(app._comment_items[app._pin_items[0][0]], pins[0])
            app._zoom_center(400)
            self.root.update()
            self.assertLessEqual(len(app._highlight_photos), 3)
            self.assertEqual(place.call_count, 1)
            app._go_to_page(83)
            self.root.update()
            assert_displayed(84)
            self.assertLessEqual(len(app._comment_items), 9)

    def test_resume_offers_only_work_files_and_accepts_uppercase_extension(self):
        with patch("packages.review.app.filedialog.askopenfilename", return_value=str(self.work)) as choose:
            self.app.resume_button.invoke()
            self.wait(lambda: self.app.project is not None)
        choose.assert_called_once()
        self.assertEqual([pattern for _, pattern in choose.call_args.kwargs["filetypes"]], ["*.rps"])
        self.assertEqual(self.app.work_path, self.work)
        self.assertEqual(self.app.record, self.project.record)
        self.assertFalse(self.app.dirty)

    def test_cancel_or_manually_entered_non_work_file_leaves_home_open(self):
        for name in ("", str(self.folder / "notes.json"), str(self.pdf)):
            with self.subTest(name=name), \
                    patch("packages.review.app.filedialog.askopenfilename", return_value=name) as choose, \
                    patch("packages.review.app.messagebox.showwarning") as warning, \
                    patch.object(self.app, "_run") as run:
                self.app.resume_button.invoke()
                choose.assert_called_once()
                run.assert_not_called()
                self.assertEqual(warning.call_count, int(bool(name)))
                self.assertIsNone(self.app.project)
                self.assertTrue(self.app.resume_button.winfo_exists())

    def test_invalid_drops_do_not_replace_manuscript(self):
        folder = self.folder / "folder.pdf"
        folder.mkdir()
        with patch("packages.review.app.messagebox.showwarning") as warning:
            for bad in (folder, self.folder / "notes.json", None):
                self.app._drop(bad)
            self.assertEqual(warning.call_count, 3)
        self.assertIsNone(self.app.project)
        self.app._start(self.project)
        self.app._drop(self.pdf)
        self.assertIs(self.app.project, self.project)
        self.assertFalse(self.app.busy)

    def send_drop(self, *paths):
        # Build the same Unicode DROPFILES payload as Explorer. Send only to
        # this test's own top-level window. DragFinish takes ownership.
        import ctypes as ct
        from ctypes import wintypes as wt
        kernel = ct.WinDLL("kernel32")
        user = ct.WinDLL("user32")
        kernel.GlobalAlloc.argtypes = [wt.UINT, ct.c_size_t]
        kernel.GlobalAlloc.restype = wt.HANDLE
        kernel.GlobalLock.argtypes = [wt.HANDLE]
        kernel.GlobalLock.restype = ct.c_void_p
        kernel.GlobalUnlock.argtypes = [wt.HANDLE]
        user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user.SendMessageW.restype = ct.c_ssize_t
        user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
        hwnd = self.app.drop.hwnd
        self.assertTrue(hwnd)
        self.assertTrue(user.GetWindowLongW(hwnd, -20) & 0x10)  # WS_EX_ACCEPTFILES
        names = "\0".join(map(str, paths)) + "\0\0"
        data = struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le")
        handle = kernel.GlobalAlloc(0x42, len(data))
        self.assertTrue(handle)
        ptr = kernel.GlobalLock(handle)
        self.assertTrue(ptr)
        ct.memmove(ptr, data, len(data))
        kernel.GlobalUnlock(handle)
        user.SendMessageW(hwnd, filedrop.WM_DROPFILES, handle, 0)
        self.assertIsNotNone(self.app.drop.pending)

    @unittest.skipUnless(sys.platform == "win32", "Windows shell drop")
    def test_windows_multiple_then_pdf_unregisters_drop_target(self):
        with patch("packages.review.app.messagebox.showwarning") as warning:
            self.send_drop(self.pdf, self.work)
            self.wait(lambda: warning.called)
            self.assertIsNone(self.app.project)
        hwnd = self.app.drop.hwnd
        self.send_drop(self.pdf)
        self.wait(lambda: self.app.project is not None)
        self.assertIsNone(self.app.work_path)
        self.assertEqual(self.app.project.pdf, self.pdf.read_bytes())
        self.assertNotIn(hwnd, filedrop._targets)
        self.assertIsNone(self.app.drop.timer)

    @unittest.skipUnless(sys.platform == "win32", "Windows shell drop")
    def test_windows_broken_work_then_resume(self):
        broken = self.folder / "broken.rps"
        broken.write_bytes(b"invalid")
        with patch("packages.review.app.messagebox.showerror") as error:
            self.send_drop(broken)
            self.wait(lambda: error.called)
        self.assertIsNone(self.app.project)
        self.send_drop(self.work)
        self.wait(lambda: self.app.project is not None)
        self.assertEqual(self.app.work_path, self.work)
        self.assertEqual(self.app.record, self.project.record)
        self.assertFalse(self.app.dirty)
