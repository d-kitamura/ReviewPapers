"""Crash recovery uses only synthetic documents and private temporary profiles."""

from dataclasses import replace
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import fitz

from review_support import descendants as children
from packages.review import recovery
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.viewstate import ViewState
from packages.review.revisions import SaveConflict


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

    def test_restore_requires_fresh_path_then_resumes_ordinary_conflict_checks(self):
        work = self.folder.parent / "original.rps"
        copy = self.folder.parent / "new.rps"
        self.project.save(work)
        self.pin.text = "recover me"
        session = self.backup(self.draft)
        self.assertNotIn(str(work), session.state.read_text(encoding="utf-8"))
        self.pin.text = "external update"
        self.project.save(work)
        before = work.read_bytes()
        restored = session.read()
        self.assertEqual(restored.draft, self.draft)
        with self.assertRaisesRegex(SaveConflict, "未使用"):
            restored.project.save(work)
        self.assertEqual(before, work.read_bytes())
        self.assertTrue(restored.project.recovered)
        restored.project.save(copy)
        self.assertFalse(restored.project.recovered)
        self.assertEqual(Project.load(copy).record.comments[0].text, "recover me")
        restored.project.save(copy)
        copy.write_bytes(before)
        with self.assertRaises(SaveConflict):
            restored.project.save(copy)
        self.assertEqual(copy.read_bytes(), before)

    def test_original_mixup_stops_even_with_a_newer_legacy_draft(self):
        session = self.backup(self.draft)
        before = session.state.read_bytes()
        old = json.loads(before)
        old.pop("pdf_sha256")
        old["version"] = 1
        pending = session.path / "rp_pending_12345678.json"
        pending.write_text(json.dumps(old), encoding="utf-8")
        with fitz.open() as other:
            other.new_page().insert_text((55, 100), "Unrelated paper")
            swapped = other.tobytes()
        session.original.write_bytes(swapped)
        with self.assertRaisesRegex(ValueError, "取り違え"):
            session.read()
        self.assertEqual(session.original.read_bytes(), swapped)
        self.assertEqual(session.state.read_bytes(), before)
        self.assertTrue(pending.exists())
        session.original.write_bytes(self.project.pdf)
        self.assertEqual(session.read().draft, self.draft)

    def test_legacy_draft_upgrades_only_on_new_checkpoint(self):
        session = self.backup(self.draft)
        data = json.loads(session.state.read_bytes())
        data.pop("pdf_sha256")
        session.state.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "対応を確認"):
            session.read()
        data["version"] = 1
        session.state.write_text(json.dumps(data), encoding="utf-8")
        snapshot = session.read()
        self.assertEqual(snapshot.draft, self.draft)
        self.assertEqual(json.loads(session.state.read_bytes()), data)
        session.write(snapshot)
        self.assertIn("pdf_sha256", json.loads(session.state.read_bytes()))
        self.assertEqual(session.read().draft, self.draft)

    def test_other_windows_cannot_recover_or_clear_active_session(self):
        session = self.backup(self.draft)
        other = recovery.Session(recovery.candidates(self.folder)[0])
        with self.assertRaises(recovery.SessionBusy):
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


class RecoveryGuiTests(RecoveryFixture):
    def setUp(self):
        super().setUp()
        # Each case owns a different Tcl interpreter. Collect cycles from the
        # previous window here on Tk's thread, before starting a new worker.
        gc.collect()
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
        if app.backups.writer:
            app.backups.writer.close()
        if app.doc is not None and not app.doc.is_closed:
            app.doc.close()
        try:
            for timer in self.root.tk.call("after", "info"):
                self.root.after_cancel(timer)
            self.root.destroy()
        except tk.TclError:
            pass
        self.app = self.root = None

    def wait(self):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            self.root.update()
            if not self.app.busy and self.app.backups.poll is None:
                return
            time.sleep(.01)
        self.fail("timed out waiting for save or recovery")

    def respond(self, name, button, *, select=None):
        """Drive the real modal from a Tk callback, including its inner event loop."""
        seen = []

        def act():
            windows = [w for w in self.root.winfo_children()
                       if isinstance(w, tk.Toplevel) and w.title() == name]
            if not windows:
                if self.app.busy:
                    self.root.after(15, act)
                return
            dialog = windows[0]
            try:
                if select is not None:
                    rows = next(w for w in children(dialog) if isinstance(w, ttk.Treeview))
                    rows.selection_set(str(select))
                    seen.extend(rows.item(i, "values")[0] for i in rows.get_children())
                target = next(w for w in children(dialog)
                              if isinstance(w, ttk.Button) and w["text"] == button)
                seen.append(target["text"])
                target.invoke()
            finally:
                if dialog.winfo_exists():
                    dialog.destroy()

        self.root.after(15, act)
        return seen

    def test_conflict_then_copy_keeps_external_file_and_unsaved_backup(self):
        path = self.folder.parent / "共同.rps"
        self.project.save(path)
        app = self.app
        app._start(Project.load(path), path)
        self.wait()
        self.project.record.comments[0].text = "別の画面"
        self.project.save(path)
        original = path.read_bytes()
        app._edit_pin(self.pin.id)
        self.source().insert("end", "自分の変更")
        self.button("変更を反映").invoke()
        self.wait()
        seen = self.respond("作業ファイルの保存", "キャンセル")
        app._save(close_after=True)
        self.wait()
        self.assertEqual(seen, ["キャンセル"])
        self.assertTrue(app.dirty)
        self.assertEqual(app.backups.writer.session.read().project.record, app.record)
        copy = self.folder.parent / "別名.rps"
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(copy)):
            seen = self.respond("作業ファイルの保存", "別名で保存")
            app._save()
            self.wait()
        self.assertEqual(seen, ["別名で保存"])
        self.assertFalse(app.dirty)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(Project.load(copy).record.comments[0].text, "確定自分の変更")

    def test_real_math_dialog_edit_selected_row_cancel_and_approve(self):
        app = self.app
        self.pin.text = "A $x"
        pin = new_comment_pin(0, 180, 220, r"B \begin{align*}")
        self.project.record.comments.insert(0, pin)
        app._start(self.project)
        self.wait()
        out = self.folder.parent / "学生用.pdf"
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(out)):
            seen = self.respond("発行前の数式確認", "修正する", select=1)
            app._publish()
            self.wait()
            self.assertEqual(seen, ["p. 1   ①", "p. 1   ②", "修正する"])
            self.assertEqual(app.editor.read_input()[0], pin.text)
            self.source().delete("1.0", "end")
            self.source().insert("1.0", "Corrected")
            self.button("変更を反映").invoke()
            self.wait()
            self.assertFalse(out.exists())
            seen = self.respond("発行前の数式確認", "キャンセル")
            app._publish()
            self.wait()
            self.assertEqual(seen, ["キャンセル"])
            self.assertFalse(out.exists())
            seen = self.respond("発行前の数式確認", "原文のまま発行")
            app._publish()
            self.wait()
        self.assertEqual(seen, ["原文のまま発行"])
        with fitz.open(out) as pdf:
            self.assertIn("Corrected", pdf[0].get_text())
            self.assertNotIn("エラー", pdf[0].get_text())
        self.assertTrue(app.dirty)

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
        self.assertIsNone(app.backups.writer.session.read().draft)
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

    @patch("packages.review.backupui.messagebox.showwarning")
    def test_interval_menu_reschedules_even_when_save_fails(self, warning):
        self.app._start(self.project)
        self.wait()
        setting, = [w for w in children(self.root) if isinstance(w, ttk.Menubutton)
                    and w["text"].startswith("自動バックアップ")]
        menu = setting.nametowidget(setting["menu"])
        menu.invoke(2)
        warning.assert_not_called()
        self.assertEqual(recovery.minutes(self.folder), 5)
        timer = self.app.backups.timer
        with patch("os.replace", side_effect=PermissionError("read only")):
            menu.invoke(4)
        warning.assert_called_once()
        self.assertNotEqual(self.app.backups.timer, timer)
        self.assertEqual(self.app.backups.interval.get(), 15)
        self.assertIn("15分", setting["text"])
        self.assertEqual(recovery.minutes(self.folder), 5)

    def test_new_draft_periodic_timer_cancel_then_confirm_and_discard_on_exit(self):
        app = self.app
        self.assertEqual(app.actions, [app.open_button, app.resume_button])
        self.assertFalse(any(isinstance(w, ttk.Menubutton) for w in children(app.home)))
        app._start(self.project)
        setting, = [w for w in children(self.root) if isinstance(w, ttk.Menubutton)
                    and w["text"].startswith("自動バックアップ")]
        timer = app.backups.timer
        setting.nametowidget(setting["menu"]).invoke(2)
        self.assertEqual(recovery.minutes(self.folder), 5)
        self.assertNotEqual(app.backups.timer, timer)
        app._open_comment_dialog(0, 55, 100, selection=self.pin.selection)
        self.source().insert("1.0", "未確定")
        self.root.after_cancel(app.backups.timer)
        app.backups.tick()
        self.wait()
        snap = app.backups.writer.session.read()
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
        self.assertEqual(len(app.backups.writer.session.read().project.record.comments), 2)
        app._move_history(False)
        self.wait()
        self.assertFalse(app.dirty)
        self.assertFalse(recovery.candidates(self.folder))
        app._move_history(True)
        self.wait()
        with patch("packages.review.app.messagebox.askyesnocancel", return_value=False):
            app._close()
        self.assertFalse(recovery.candidates(self.folder))

    def test_busy_session_is_quiet_but_denied_lock_can_retry_or_postpone(self):
        session = self.backup(self.draft)
        with patch("tkinter.messagebox.askretrycancel") as retry, \
                patch("tkinter.messagebox.askyesnocancel", return_value=True) as offer:
            self.assertIsNone(self.app.backups.choose())
            retry.assert_not_called()
            offer.assert_not_called()
            session.release()
            original = recovery._lock_session
            attempts = [PermissionError("PRIVATE"), PermissionError("PRIVATE")]

            def lock(handle):
                if attempts:
                    raise attempts.pop()
                original(handle)

            retry.side_effect = [False, True]
            with patch.object(recovery, "_lock_session", side_effect=lock):
                self.assertIsNone(self.app.backups.choose())
                self.assertTrue(session.state.exists())
                choice = self.app.backups.choose()
            self.assertEqual(retry.call_count, 2)
            self.assertIn("アクセス", retry.call_args.args[1])
            self.assertNotIn("PRIVATE", retry.call_args.args[1])
            offer.assert_called_once()
            self.addCleanup(choice.release)
            self.assertEqual(choice.read().draft, self.draft)

    def test_mismatch_releases_lock_without_creating_an_edit_session(self):
        session = self.backup(self.draft)
        session.release()
        session.original.write_bytes(self.project.pdf + b"\n% changed")
        with patch("tkinter.messagebox.askyesnocancel", return_value=True), \
                patch("tkinter.messagebox.showerror") as error:
            self.app.offer_recovery()
            self.wait()
        self.assertIn("復元", error.call_args.args[0])
        self.assertIn("取り違え", error.call_args.args[1])
        self.assertIsNone(self.app.project)
        session.acquire()
        self.assertTrue(session.state.exists())

    def test_read_failure_reports_work_file_without_diagnostics(self):
        with patch.object(Project, "load", side_effect=MemoryError("PRIVATE")), \
                patch("tkinter.messagebox.showerror") as error:
            self.app._read_work(self.folder / "bad.rps")
            self.wait()
        title, message = error.call_args.args
        self.assertIn("作業ファイルを開けません", title)
        self.assertIn("メモリ", message)
        self.assertNotIn("PRIVATE", message)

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
        self.assertIsNone(app.backups.writer.session.read().draft)
        self.assertEqual(app.record.comments, [self.pin])

    @patch("packages.review.app.messagebox.askyesnocancel", return_value=True)
    def test_recovered_point_is_numbered_but_not_saved_until_confirmed(self, ask):
        self.backup(new_comment_pin(0, 22, 33, "途中", color="orange")).release()
        app = self.app
        app.offer_recovery()
        self.wait()
        app._rebuild_page_layout()
        self.assertEqual(app.editor.read_input(), ("途中", "orange"))
        self.assertEqual(app._edit_preview.color, "orange")
        self.assertEqual(app._marks.layout.number_for(app.session.pending.base), 1)
        self.assertEqual(len(app.canvas.find_withtag("pin")), 2)
        self.assertEqual(app.record.comments, [self.pin])
        self.button("キャンセル").invoke()
        self.wait()
        self.assertEqual(len(app.canvas.find_withtag("pin")), 1)
        self.assertEqual(app._marks.layout.number_for(app.record.comments[0]), 1)
        self.assertIsNone(app.backups.writer.session.read().draft)

    def test_write_failure_warns_without_losing_edits_and_retries(self):
        app = self.app
        app._start(self.project)
        self.wait()
        app.session.change(self.pin, replace(self.pin, text="未保存の変更"))
        with patch.object(app.backups.writer.session, "write", side_effect=OSError("disk full")):
            app._checkpoint()
            self.wait()
        self.assertIn("バックアップ失敗", app.backup_warning["text"])
        self.assertIn("途中保存", app.backup_warning["text"])
        self.assertTrue(app.backup_warning.winfo_ismapped())
        self.assertTrue(app.dirty)
        app._checkpoint()
        self.wait()
        self.assertFalse(app.backups.failed)
        self.assertFalse(app.backup_warning.winfo_ismapped())
        self.assertEqual(app.backups.writer.session.read().project.record, app.record)

    def test_backup_warning_fits_minimum_width_even_with_scaled_fonts(self):
        app = self.app
        app._start(self.project)
        self.wait()
        self.root.wm_state("normal")
        self.root.minsize(720, 460)
        self.root.geometry("720x460")
        app.backups.failed = True
        app._save_indicator()
        for size in (10, 20):
            app.backup_warning.configure(font=("Yu Gothic UI", size))
            self.root.update()
            label = app.backup_warning
            self.assertTrue(label.winfo_ismapped())
            self.assertLessEqual(label.winfo_reqwidth(), label.winfo_width())
            self.assertLessEqual(label.winfo_reqheight(), label.winfo_height())
            self.assertLessEqual(label.winfo_rootx() + label.winfo_width(),
                                 self.root.winfo_rootx() + self.root.winfo_width())
            self.assertIn("途中保存", label["text"])
        app.backups.cleanup_failed = True
        app._save_indicator()
        self.assertIn("削除", label["text"])

    @patch("packages.review.app.messagebox.askyesnocancel", return_value=True)
    @patch("packages.review.app.messagebox.showwarning")
    def test_partial_update_falls_back_with_notice(self, warning, ask):
        session = self.backup(None)
        (session.path / "rp_pending_12345678.json").write_bytes(b"{")
        session.release()
        self.app.offer_recovery()
        self.wait()
        self.assertIn("中断", ask.call_args.args[1])
        self.assertIn("前回分", warning.call_args.args[0])
        self.assertTrue(self.app.dirty)
        self.assertEqual(self.app.record.comments, [self.pin])
        self.assertTrue(session.state.exists())
