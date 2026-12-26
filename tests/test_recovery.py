"""Crash recovery uses only synthetic documents and private temporary profiles."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import fitz

from packages.review import recovery
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.viewstate import ViewState


class RecoveryFixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "recovery"
        with fitz.open() as doc:
            doc.new_page()
            pdf = doc.tobytes()
        selection = TextSelection("契約", [(55, 100, 85, 119)])
        self.pin = new_comment_pin(0, 55, 100, "確定", selection, "blue")
        self.project = Project(pdf, ReviewRecord("id", "名前", "原稿.pdf", comments=[self.pin]))
        self.view = ViewState(0, 200, 100, 150)
        self.draft = replace(self.pin, text=" 入力中\n$\\bm{x}$\n", color="green")

    def backup(self, draft):
        session = recovery.Session(self.folder / ("a" * 32))
        self.addCleanup(session.release)
        session.write(recovery.Snapshot.capture(self.project, self.view, draft))
        return session


class RecoveryTests(RecoveryFixture):
    def test_preferences_survive_restart_and_bad_values_use_default(self):
        self.assertEqual(recovery.minutes(self.folder), 3)
        for value in recovery.INTERVALS:
            recovery.set_minutes(self.folder, value)
            self.assertEqual(recovery.minutes(self.folder), value)
        with self.assertRaises(ValueError):
            recovery.set_minutes(self.folder, 0)
        (self.folder / "interval.txt").write_bytes(b"broken")
        self.assertEqual(recovery.minutes(self.folder), 3)

    def test_snapshot_independent_of_editing_and_pdf_written_only_once(self):
        snapshot = recovery.Snapshot.capture(self.project, self.view, self.draft)
        session = self.backup(None)
        self.pin.text = "次の編集"
        with patch.object(Path, "write_bytes", side_effect=AssertionError("rewrote original")):
            session.write(snapshot)
        restored = session.read()
        self.assertEqual(restored.project.pdf, self.project.pdf)
        self.assertEqual(restored.project.view, self.view)
        self.assertEqual(restored.project.record.comments[0].text, "確定")
        self.assertEqual(restored.draft, self.draft)
        self.assertEqual(session.title(), "原稿.pdf")

    def test_other_windows_cannot_recover_or_clear_active_session(self):
        session = self.backup(self.draft)
        other = recovery.Session(recovery.candidates(self.folder)[0])
        with self.assertRaises(OSError):
            other.acquire()
        other.discard()
        self.assertTrue(session.state.exists())
        session.release()
        other.acquire()
        self.addCleanup(other.release)
        self.assertEqual(other.read().draft, self.draft)
        other.discard()
        self.assertFalse(session.path.exists())

    def test_failed_update_preserves_previous_state_and_invalid_draft_is_rejected(self):
        session = self.backup(self.draft)
        with patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            session.write(recovery.Snapshot.capture(self.project, self.view, None))
        self.assertEqual(session.read().draft, self.draft)
        session.write(recovery.Snapshot.capture(self.project, None, replace(self.draft, page=88)))
        with self.assertRaises(ValueError):
            session.read()
        self.assertTrue(session.state.exists())

    def test_pending_write_cannot_recreate_backup_after_save_or_close(self):
        backup = recovery.BackupWriter(self.folder)
        self.addCleanup(backup.close)
        snapshot = recovery.Snapshot.capture(self.project, self.view, None)
        for _ in range(20):
            backup.submit(snapshot)
        backup.submit(None)
        backup.pending.result(timeout=5)
        self.assertFalse(backup.session.path.exists())
        backup.submit(snapshot)
        backup.close()
        self.assertEqual(recovery.candidates(self.folder), [])

    def test_saving_immediately_after_restore_clears_prior_backup(self):
        session = self.backup(None)
        writer = recovery.BackupWriter(self.folder, session)
        self.addCleanup(writer.close)
        self.assertTrue(writer.submit(None))
        writer.pending.result(timeout=5)
        self.assertFalse(session.path.exists())


def children(widget):
    for child in widget.winfo_children():
        yield child
        yield from children(child)


class RecoveryGuiTests(RecoveryFixture):
    def setUp(self):
        super().setUp()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.root.attributes("-alpha", 0)
        self.app = ReviewApp(self.root, recovery_folder=self.folder)
        self.root.update_idletasks()
        self.addCleanup(self.finish)

    def finish(self):
        app = self.app
        if app.backup:
            app.backup.close()
        if app.doc is not None and not app.doc.is_closed:
            app.doc.close()
        try:
            for timer in self.root.tk.call("after", "info"):
                self.root.after_cancel(timer)
            self.root.destroy()
        except tk.TclError:
            pass

    def wait(self):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            self.root.update()
            if not self.app.busy and self.app._backup_poll is None:
                return
            time.sleep(.01)
        self.fail("timed out waiting for save or recovery")

    def button(self, label):
        return next(w for w in children(self.app.editor._active)
                    if isinstance(w, ttk.Button) and w["text"] == label)

    def source(self):
        return next(w for w in children(self.app.editor._active)
                    if isinstance(w, tk.Text) and w["state"] == "normal")

    @patch("packages.review.app.messagebox.askyesnocancel", return_value=True)
    def test_resume_edit_then_commit_undo_redo_and_save_as(self, ask):
        session = self.backup(self.draft)
        session.release()
        app = self.app
        app.offer_recovery()
        self.wait()
        ask.assert_called_once()
        self.assertIsNone(app.work_path)
        self.assertTrue(app.dirty)
        self.assertEqual(app.zoom_percent, 150)
        self.assertEqual(app.record.comments, [self.pin])
        self.assertEqual(app.editor.read_input(), (self.draft.text, "green"))
        self.assertEqual(app.editor._active.title(), "コメント編集")
        source = self.source()
        source.insert("end", "追記")
        source.edit_undo()
        self.assertEqual(app.editor.read_input()[0], self.draft.text)
        source.edit_redo()
        self.button("変更を反映").invoke()
        self.wait()
        self.assertIsNone(app.backup.session.read().draft)
        self.assertEqual(len(app.record.comments), 1)
        self.assertEqual(app.record.comments[0], replace(
            self.draft, text=(self.draft.text + "追記").strip()))
        app._show_comment_window()
        app._move_history(False)
        self.assertEqual(app.record.comments, [self.pin])
        app._move_history(True)
        self.assertEqual(app.record.comments[0].color, "green")
        out = self.folder.parent / "再開.rps"
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(out)):
            app._save()
            self.wait()
        self.assertEqual(Project.load(out).record, app.record)
        self.assertFalse(app.dirty)
        self.assertFalse(session.path.exists())
        saved = out.read_bytes()
        app._move_history(False)
        self.wait()
        self.assertTrue(app.dirty)
        self.assertEqual(saved, out.read_bytes())
        self.assertTrue(recovery.candidates(self.folder))
        app._move_history(True)
        self.wait()
        self.assertFalse(app.dirty)
        self.assertFalse(recovery.candidates(self.folder))

    def test_new_draft_periodic_timer_cancel_then_confirm_and_discard_on_exit(self):
        app = self.app
        self.assertEqual(app.actions, [app.open_button, app.resume_button])
        self.assertFalse(any(isinstance(w, ttk.Menubutton) for w in children(app.home)))
        app._start(self.project)
        setting, = [w for w in children(self.root) if isinstance(w, ttk.Menubutton)
                    and w["text"].startswith("自動バックアップ")]
        timer = app._backup_timer
        setting.nametowidget(setting["menu"]).invoke(2)
        self.assertEqual(recovery.minutes(self.folder), 5)
        self.assertNotEqual(app._backup_timer, timer)
        app._open_comment_dialog(0, 55, 100, selection=self.pin.selection)
        self.source().insert("1.0", "未確定")
        self.root.after_cancel(app._backup_timer)
        app._periodic_backup()
        self.wait()
        snap = app.backup.session.read()
        self.assertEqual(snap.draft.text, "未確定")
        self.assertEqual(snap.draft.selection, self.pin.selection)
        self.assertEqual(snap.project.record.comments, [self.pin])
        self.assertFalse(app.dirty)
        self.button("キャンセル").invoke()
        self.wait()
        self.assertFalse(recovery.candidates(self.folder))
        app._open_comment_dialog(0, 10, 30)
        self.source().insert("1.0", "追加")
        self.button("追加").invoke()
        self.wait()
        self.assertTrue(app.dirty)
        self.assertEqual(len(app.backup.session.read().project.record.comments), 2)
        app._move_history(False)
        self.wait()
        self.assertFalse(app.dirty)
        self.assertFalse(recovery.candidates(self.folder))
        app._move_history(True)
        self.wait()
        with patch("packages.review.app.messagebox.askyesnocancel", return_value=False):
            app._close()
        self.assertFalse(recovery.candidates(self.folder))

    def test_postpone_failed_restore_and_confirmed_discard(self):
        session = self.backup(None)
        session.release()
        with patch("packages.review.app.messagebox.askyesnocancel", return_value=None):
            self.app.offer_recovery()
        self.assertTrue(session.state.exists())
        session.state.write_bytes(b"broken")
        with patch("packages.review.app.messagebox.askyesnocancel", return_value=True), \
                patch("packages.review.app.messagebox.showerror") as error:
            self.app.offer_recovery()
            self.wait()
            error.assert_called_once()
        self.assertTrue(session.state.exists())
        with patch("packages.review.app.messagebox.askyesnocancel", return_value=False), \
                patch("packages.review.app.messagebox.askyesno", return_value=True):
            self.app.offer_recovery()
        self.assertFalse(session.path.exists())

    @patch("packages.review.app.messagebox.askyesnocancel", return_value=True)
    def test_new_draft_reopens_as_new_and_does_not_commit_on_cancel(self, ask):
        draft = new_comment_pin(0, 22, 33, "追記", self.pin.selection, "pink")
        session = self.backup(draft)
        session.release()
        app = self.app
        app.offer_recovery()
        self.wait()
        self.assertEqual(app.editor._active.title(), "コメントを追加")
        self.assertEqual(app.editor.read_input(), ("追記", "pink"))
        self.button("キャンセル").invoke()
        self.wait()
        self.assertIsNone(app.backup.session.read().draft)
        self.assertEqual(app.record.comments, [self.pin])

    def test_write_failure_warns_without_losing_edits_and_retries(self):
        app = self.app
        app._start(self.project, imported=True)
        self.wait()
        with patch.object(app.backup.session, "write", side_effect=OSError("disk full")):
            app._checkpoint()
            self.wait()
        self.assertIn("バックアップ失敗", app.save_status["text"])
        self.assertTrue(app.dirty)
        app._checkpoint()
        self.wait()
        self.assertFalse(app.backup_failed)
        self.assertEqual(app.backup.session.read().project.record, app.record)
