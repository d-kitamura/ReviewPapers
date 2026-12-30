"""Page navigation, publication events and local file actions."""

import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import fitz

from packages.review import delivery
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.reportpdf import ExportProgress


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / "日本語 & spaces"
        self.base.mkdir()
        self.out = self.base / "添削 (1).pdf"
        self.original = self.base / "原稿.pdf"
        with fitz.open() as doc:
            for number in range(4):
                doc.new_page(width=600, height=800).insert_text((36, 120), f"Page {number + 1}")
            doc.new_page(width=360, height=88).insert_text((36, 48), "Last")
            doc.save(self.original)
        self.project = Project.from_pdf(self.original)
        self.project.record.comments = [
            new_comment_pin(0, 20, 120, "Long\n" * 70),
            new_comment_pin(2, 40, 120, "Third"),
        ]


class ProgressTests(ExportTests):
    def test_counts_original_pages_without_counting_extra_sheets(self):
        for layout in (True, False):
            events = []
            result = self.project.publish(self.out, two_up=layout, progress=events.append)
            self.assertIsNone(result)
            self.assertEqual([item.current for item in events if item.total == 2], [1, 2])
            self.assertEqual([item.current for item in events if item.total == 5], list(range(1, 6)))
            self.assertEqual(events[-1], ExportProgress("PDFを保存中…"))
            with fitz.open(self.out) as doc:
                self.assertGreater(len(doc), 5)

    def test_approved_retry_skips_comment_check_and_cancel_never_reports_saving(self):
        self.project.record.comments[1].text = "Unclosed $x"
        events = []
        plan = self.project.publish(self.out, progress=events.append)
        self.assertTrue(plan.issues)
        self.assertEqual([item.total for item in events], [2, 2])
        self.assertFalse(self.out.exists())
        events.clear()
        self.project.publish(self.out, approved=plan, progress=events.append)
        self.assertFalse(any(item.total == 2 for item in events))
        self.assertEqual(events[-1], ExportProgress("PDFを保存中…"))

    def test_no_comments_and_no_callback_still_work(self):
        self.project.record.comments.clear()
        events = []
        self.project.publish(self.out, progress=events.append)
        self.assertEqual([i.current for i in events if i.total], [1, 2, 3, 4, 5])
        self.project.publish(self.out, two_up=False)
        with fitz.open(self.out) as doc:
            self.assertEqual(len(doc), 5)

    def test_desktop_receives_exact_path_not_a_shell_command(self):
        with patch.object(delivery.sys, "platform", "win32"), \
                patch.object(delivery.os, "startfile", create=True) as start:
            delivery.open_output(self.original, folder=False)
            start.assert_called_once_with(str(self.original))
            delivery.open_output(self.out, folder=True)
            start.assert_called_with(str(self.base))
            with self.assertRaises(FileNotFoundError):
                delivery.open_output(self.out, folder=False)
            self.assertEqual(start.call_count, 2)
        with patch.object(delivery.sys, "platform", "linux"), \
                patch.object(delivery.subprocess, "Popen") as start:
            delivery.open_output(self.original, folder=False)
            start.assert_called_once_with(["xdg-open", str(self.original)])


class FooterTests(ExportTests):
    def setUp(self):
        super().setUp()
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.attributes("-alpha", 0)
        self.app = ReviewApp(self.root)
        self.addCleanup(self.cleanup)
        self.errors = []
        self.root.report_callback_exception = lambda _, value, tb: self.errors.append(value)
        self.root.geometry("870x630")
        self.app._start(self.project)
        self.root.update()
        self.wait(lambda: self.app.page_layout and not self.app._resize_after_id)
        self.root.update()
        self.app.canvas.focus_force()
        self.root.update()

    def cleanup(self):
        if self.app.doc and not self.app.doc.is_closed:
            self.app.doc.close()
        for timer in self.root.tk.call("after", "info"):
            self.root.after_cancel(timer)
        self.root.destroy()
        self.app = self.root = None
        if self.errors:
            raise self.errors[0]

    def wait(self, done):
        limit = time.monotonic() + 8
        while not done():
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if time.monotonic() >= limit:
                self.fail("Tk did not reach expected state")
            time.sleep(0.01)
        self.root.update()

    def enter(self, value, key="<Return>"):
        entry = self.app.picker.entry
        self.root.update()
        self.assertTrue(entry.winfo_ismapped())
        self.assertIs(self.root.focus_get(), entry)
        entry.delete(0, "end")
        entry.insert(0, value)
        entry.event_generate(key)
        self.root.update()

    def test_click_and_ctrl_g_preserve_zoom_and_handle_short_last_page(self):
        app = self.app
        app._zoom_center(150)
        self.root.update()
        self.wait(lambda: not app._resize_after_id)
        app.page_label.invoke()
        self.enter("３")
        self.assertEqual(app.page_index, 2)
        self.assertEqual(app.zoom_percent, 150)
        self.assertAlmostEqual(app.canvas.canvasy(0), app.page_layout[2]["y0"], delta=1)
        app.canvas.event_generate("<Control-g>")
        self.enter("5")
        self.assertEqual(app.page_label["text"], "5 / 5")
        self.assertFalse(app.picker.entry.winfo_ismapped())
        app._scroll_to_page(-1)
        self.root.update()
        self.assertEqual(app.page_index, 3)
        app._scroll_to_page(1)
        self.root.update()
        self.assertEqual(app.page_index, 4)
        app.canvas.yview_moveto(0)
        self.root.update()
        self.assertEqual(app.page_index, 0)
        self.assertFalse(app.dirty)

    def test_invalid_cancel_focus_loss_leave_position_unchanged(self):
        app = self.app
        initial = app._current_view()
        app.page_label.invoke()
        for text in ("0", "6", "", "x", "-1", "1.5", "9" * 5000):
            self.enter(text)
            self.assertTrue(app.picker.entry.instate(["invalid"]))
            self.assertEqual(app._current_view(), initial)
        self.enter("3", "<Escape>")
        self.assertFalse(app.picker.entry.winfo_ismapped())
        self.assertEqual(app._current_view(), initial)
        app.page_label.invoke()
        self.root.update()
        app.canvas.focus_set()
        self.root.update()
        self.assertFalse(app.picker.entry.winfo_ismapped())

    def test_buttons_only_for_success_and_latest_path(self):
        app = self.app
        view = app.export_status
        self.assertFalse(view.winfo_ismapped())
        after = self.base / "再発行.pdf"
        with patch("packages.review.app.filedialog.asksaveasfilename",
                   side_effect=[str(self.out), str(after), "", str(self.original)]), \
                patch("packages.review.delivery.open_output") as opened, \
                patch("packages.review.app.messagebox.showerror") as error:
            for layout, path in [(True, self.out), (False, after)]:
                app._publish(two_up=layout)
                self.wait(lambda: not app.busy)
                opened.assert_not_called()
                self.assertEqual(view.pdf, path)
                self.assertTrue(view.open_pdf.winfo_ismapped())
                self.assertTrue(view.open_folder.winfo_ismapped())
                self.assertFalse(view.bar.winfo_ismapped())
                self.assertLessEqual(view.open_folder.winfo_x() + view.open_folder.winfo_width(),
                                     view.winfo_width())
                view.open_pdf.invoke()
                opened.assert_called_once_with(path, folder=False)
                view.open_folder.invoke()
                opened.assert_called_with(path, folder=True)
                opened.reset_mock()
            app._publish()
            self.root.update()
            self.assertIsNone(view.pdf)
            self.assertFalse(view.winfo_ismapped())
            app._publish()
            self.wait(lambda: not app.busy)
            error.assert_called_once()
            self.assertFalse(view.winfo_ismapped())
            self.assertIsNone(view.pdf)
            self.assertFalse(app.dirty)

    def test_delayed_worker_shows_current_page_and_recovers_on_error(self):
        app = self.app
        view = app.export_status
        resume = threading.Event()
        main_thread = threading.get_ident()

        def slow(path, *, progress, **kwargs):
            self.assertNotEqual(threading.get_ident(), main_thread)
            progress(ExportProgress("原稿ページを作成中", 2, 5))
            resume.wait(5)
            raise OSError("disk full")

        with patch.object(app.project, "publish", side_effect=slow), \
                patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch("packages.review.decisions.save_problem", return_value="cancel") as error:
            app._publish()
            try:
                self.wait(lambda: "2 / 5" in view.message["text"])
                self.assertEqual(float(view.bar["value"]), 2)
                self.assertEqual(float(view.bar["maximum"]), 5)
                self.assertTrue(view.bar.winfo_ismapped())
                self.assertTrue(app.page_label.instate(["disabled"]))
                self.assertFalse(view.open_pdf.winfo_ismapped())
            finally:
                resume.set()
            self.wait(lambda: not app.busy)
            error.assert_called_once()
            self.assertIn("空き容量", error.call_args.args[1].message)
            self.assertFalse(view.winfo_ismapped())
            self.assertFalse(app.page_label.instate(["disabled"]))

    def test_long_filename_and_page_counts_stay_readable_in_small_window(self):
        app = self.app
        view = app.export_status
        self.root.geometry(f"{app.px(720)}x{app.px(500)}")
        self.root.update()
        app.busy = True
        view.progress(ExportProgress("コメント・数式を確認中", 168, 1200, "コメント"))
        view.grid()
        self.root.update()
        self.assertIn("168 / 1200", view.message["text"])
        self.assertTrue(view.bar.winfo_ismapped())
        view.finished(self.base / ("長い名前" * 26 + ".pdf"))
        app.busy = False
        app._hint()
        self.root.update()
        self.assertIn(view.message["text"], ("発行しました", "発行済み"))
        self.assertTrue(view.open_pdf.winfo_ismapped())
        self.assertLessEqual(view.open_folder.winfo_x() + view.open_folder.winfo_width(),
                             view.winfo_width())

    def test_cancelled_math_does_not_show_completion_approved_retry_does(self):
        self.project.record.comments[0].text = "missing $"
        app = self.app
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch("packages.review.decisions.check_math",
                      side_effect=[("cancel", None), ("publish", None)]):
            app._publish()
            self.wait(lambda: not app.busy)
            self.assertFalse(self.out.exists())
            self.assertFalse(app.export_status.winfo_ismapped())
            app._publish()
            self.wait(lambda: not app.busy)
        self.assertTrue(self.out.exists())
        self.assertTrue(app.export_status.open_folder.winfo_ismapped())
        self.assertEqual(app.export_status.pdf, self.out)

    def test_save_failure_and_gui_failure_after_real_save_are_distinct(self):
        work = self.base / "draft.rps"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(work)), \
                patch("tkinter.messagebox.showerror") as error:
            with patch.object(self.project, "save", side_effect=MemoryError("PRIVATE")):
                self.app._save()
                self.wait(lambda: not self.app.busy)
            title, message = error.call_args.args
            self.assertIn("保存できません", title)
            self.assertIn("メモリ", message)
            self.assertNotIn("PRIVATE", message)
            self.assertFalse(work.exists())
            with patch.object(self.app, "_saved", side_effect=RuntimeError("PRIVATE")):
                self.app._save()
                self.wait(lambda: not self.app.busy)
            self.assertEqual(error.call_count, 2)
            title, message = error.call_args.args
            self.assertIn("保存済み", title)
            self.assertNotIn("再試行", message)
            self.assertNotIn("PRIVATE", message)
            self.assertEqual(Project.load(work).record, self.project.record)

    def test_export_failure_and_gui_failure_after_real_export_are_distinct(self):
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch("tkinter.messagebox.showerror") as error:
            with patch.object(self.project, "publish", side_effect=MemoryError("PRIVATE")):
                self.app._publish()
                self.wait(lambda: not self.app.busy)
            self.assertFalse(self.out.exists())
            self.assertIn("発行できません", error.call_args.args[0])
            with patch.object(self.app, "_published", side_effect=RuntimeError("PRIVATE")):
                self.app._publish()
                self.wait(lambda: not self.app.busy)
            self.assertEqual(error.call_count, 2)
            self.assertIn("発行済み", error.call_args.args[0])
            self.assertNotIn("PRIVATE", error.call_args.args[1])
            with fitz.open(self.out) as doc:
                self.assertGreater(len(doc), 0)

    def test_missing_export_error_and_editing_hide_stale_actions(self):
        app = self.app
        view = app.export_status
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)):
            app._publish()
            self.wait(lambda: not app.busy)
        self.out.unlink()
        with patch("packages.review.delivery.messagebox.showerror") as error:
            view.open_pdf.invoke()
            error.assert_called_once()
        app._changed()
        self.root.update()
        self.assertIsNone(view.pdf)
        self.assertFalse(view.winfo_ismapped())
