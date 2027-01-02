"""Work-file commit, sync contention and Windows attributes."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz

from packages.review import messages, workoutput, recovery
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.revisions import SaveConflict, save_guard


def busy(code=32):
    error = PermissionError(errno.EACCES, "PRIVATE")
    error.winerror = code
    return error


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "設定"
        self.interval = self.folder / "interval.txt"
        recovery.set_minutes(self.folder, 5)

    def test_retry_only_rename_and_reuse_complete_setting(self):
        replace = os.replace
        attempts = []

        def move(src, dst):
            attempts.append(src)
            self.assertEqual(src.parent, self.folder)
            self.assertEqual(src.read_bytes(), b"15")
            self.assertEqual(self.interval.read_bytes(), b"5")
            if len(attempts) <= 3:
                raise busy((5, 32, 33)[len(attempts) - 1])
            replace(src, dst)

        with patch("os.replace", move), patch.object(workoutput.time, "sleep") as pause:
            recovery.set_minutes(self.folder, 15)
        self.assertEqual(pause.call_count, 3)
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual(recovery.minutes(self.folder), 15)
        self.assertEqual(list(self.folder.iterdir()), [self.interval])

    def test_permanent_failure_preserves_old_setting_and_bounds_wait(self):
        for error, waits in [(busy(5), 4), (busy(19), 0), (OSError(errno.ENOSPC, "full"), 0)]:
            with self.subTest(error=error), patch("os.replace", side_effect=error) as move, \
                    patch.object(workoutput.time, "sleep") as pause, self.assertRaises(OSError) as raised:
                recovery.set_minutes(self.folder, 10)
            self.assertIs(raised.exception, error)
            self.assertEqual(move.call_count, waits + 1)
            self.assertEqual(pause.call_count, waits)
            self.assertLessEqual(sum(c.args[0] for c in pause.call_args_list), .1)
            self.assertEqual(recovery.minutes(self.folder), 5)
            self.assertEqual(list(self.folder.iterdir()), [self.interval])

    def test_replaced_stage_is_neither_committed_nor_removed(self):
        def substitute(_):
            stage = move.call_args.args[0]
            stage.rename(self.folder / "held")
            stage.write_bytes(b"other")

        with patch("os.replace", side_effect=busy()) as move, \
                patch.object(workoutput.time, "sleep", substitute), self.assertRaises(OSError):
            recovery.set_minutes(self.folder, 1)
        self.assertEqual(move.call_count, 1)
        self.assertEqual(move.call_args.args[0].read_bytes(), b"other")
        self.assertEqual(recovery.minutes(self.folder), 5)

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_short_windows_lock_on_interval_and_theme(self):
        recovery.set_dark_mode(self.folder, False)
        for name, save, value, expected in (
                ("interval.txt", recovery.set_minutes, 10, b"10"),
                ("appearance.txt", recovery.set_dark_mode, True, b"dark")):
            path = self.folder / name
            with self.subTest(name=name), path.open("rb") as reader, \
                    patch.object(workoutput.time, "sleep", side_effect=lambda _: reader.close()) as pause:
                save(self.folder, value)
                self.assertTrue(pause.called)
                self.assertEqual(path.read_bytes(), expected)


class WorkOutputTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "手動 保存"
        self.folder.mkdir()
        self.work = self.folder / "添削.rps"
        src = self.base / "元原稿.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((50, 100), "abc")
            doc.save(src)
        self.p = Project.from_pdf(src)
        self.p.record.comments = [new_comment_pin(0, 20, 30, "first")]
        self.p.save(self.work)
        self.before = self.work.read_bytes()
        self.p.record.comments[0].text = "second"

    def assert_committed(self, path):
        self.assertEqual(Project.load(path).record, self.p.record)
        with ZipFile(path) as z:
            self.assertEqual(set(z.namelist()), {"review.json", "original.pdf"})
            self.assertIsNone(z.testzip())
        if os.name == "nt":
            self.assertFalse(path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
        self.assertFalse(list(self.folder.glob(".~rp-*.tmp")))

    def test_retry_same_zip_and_yield_guard_during_wait(self):
        attempts = []
        replace = os.replace

        def save(src, dst):
            attempts.append(src)
            self.assertEqual(len(list(self.folder.glob("*.rps"))), 1)
            if len(attempts) < 4:
                raise busy((5, 32, 33)[len(attempts) - 1])
            replace(src, dst)

        def delay(seconds):
            with save_guard(self.work):
                self.assertEqual(self.work.read_bytes(), self.before)
            self.assertEqual(list(self.folder.glob(".~rp-*.tmp")), [attempts[0]])
            self.assertEqual(Project.load(attempts[0]).record, self.p.record)

        with patch("os.replace", save), patch.object(workoutput.time, "sleep", delay):
            self.p.save(self.work)
        self.assertEqual(len(attempts), 4)
        self.assertEqual(len(set(attempts)), 1)
        self.assert_committed(self.work)

    def test_edit_create_or_remove_during_delay_stops_the_save(self):
        for action in ("edit", "create", "remove"):
            with self.subTest(action=action):
                dst = self.folder / (action + ".rps")
                if action != "create":
                    dst.write_bytes(self.before)

                def change(_):
                    if action == "remove":
                        dst.unlink()
                    else:
                        dst.write_bytes(b"other")

                operation = ("os.rename" if os.name == "nt" else "os.link") if action == "create" else "os.replace"
                with patch(operation, side_effect=busy()) as move, \
                        patch.object(workoutput.time, "sleep", change), self.assertRaises(SaveConflict):
                    self.p.save(dst)
                self.assertEqual(move.call_count, 1)
                self.assertFalse(list(self.folder.glob(".~rp-*.tmp")))
                if action == "remove":
                    self.assertFalse(dst.exists())
                else:
                    self.assertEqual(dst.read_bytes(), b"other")

    def test_tampered_temporary_cannot_be_published_or_deleted(self):
        def tamper(_):
            stage, = self.folder.glob(".~rp-*.tmp")
            info = stage.stat()
            with stage.open("r+b") as stream:
                stream.write(b"changed")
            os.utime(stage, ns=(info.st_atime_ns, info.st_mtime_ns))

        with patch("os.replace", side_effect=busy()) as move, \
                patch.object(workoutput.time, "sleep", tamper), self.assertRaises(SaveConflict):
            self.p.save(self.work)
        self.assertEqual(move.call_count, 1)
        self.assertTrue(move.call_args.args[0].read_bytes().startswith(b"changed"))
        self.assertEqual(self.work.read_bytes(), self.before)

    def test_bounded_failure_then_manual_retry_keeps_revision(self):
        with patch("os.replace", side_effect=busy(5)), \
                patch.object(workoutput.time, "sleep") as delay, self.assertRaises(PermissionError):
            self.p.save(self.work)
        self.assertEqual(delay.call_count, len(workoutput._REPLACE_DELAYS))
        self.assertEqual(set(self.folder.iterdir()), {self.work})
        self.assertEqual(self.before, self.work.read_bytes())
        self.p.save(self.work)
        self.assert_committed(self.work)

    def test_busy_cleanup_preserves_original_error_and_skips_other_files(self):
        legacy = self.folder / "tmp12345678.rps"
        legacy.write_bytes(b"keep")
        stranger = self.folder / ".~rp-12345678.tmp"
        stranger.write_bytes(b"other")
        failed = OSError(errno.ENOSPC, "disk full")
        with patch("os.replace", side_effect=failed) as move, \
                patch.object(Path, "unlink", side_effect=busy()), \
                patch.object(workoutput.time, "sleep") as delay, self.assertRaises(OSError) as raised:
            self.p.save(self.work)
        self.assertIs(raised.exception, failed)
        self.assertEqual(move.call_count, 1)
        self.assertEqual(delay.call_count, len(workoutput._CLEANUP_DELAYS))
        self.assertEqual(self.work.read_bytes(), self.before)
        pending = move.call_args.args[0]
        self.assertTrue(pending.exists())
        self.p.save(self.work)
        self.assertFalse(pending.exists())
        self.assertEqual(legacy.read_bytes(), b"keep")
        self.assertEqual(stranger.read_bytes(), b"other")

    def test_never_sweep_modified_leftovers(self):
        with patch("os.replace", side_effect=OSError("stop")) as move, \
                patch.object(Path, "unlink", side_effect=busy()), \
                patch.object(workoutput.time, "sleep"), self.assertRaises(OSError):
            self.p.save(self.work)
        left = move.call_args.args[0]
        info = left.stat()
        changed = b"x" * info.st_size
        with left.open("r+b") as stream:
            stream.write(changed)
        os.utime(left, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.p.save(self.work)
        self.assertEqual(left.read_bytes(), changed)

    def test_conflict_is_preserved_even_when_cleanup_is_locked(self):
        self.work.write_bytes(b"someone else")
        with patch.object(Path, "unlink", side_effect=busy()), \
                patch.object(workoutput.time, "sleep"), self.assertRaises(SaveConflict):
            self.p.save(self.work)
        self.assertEqual(self.work.read_bytes(), b"someone else")
        self.p.save(self.folder / "copy.rps")
        self.assert_committed(self.folder / "copy.rps")

    def test_cleanup_waits_for_short_lock_and_removes_partial_zip(self):
        original = Path.unlink
        attempts = []

        def remove(path, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                raise busy()
            return original(path, **kwargs)

        with patch.object(ZipFile, "writestr", side_effect=OSError("write")), \
                patch.object(Path, "unlink", remove), patch.object(workoutput.time, "sleep"), \
                self.assertRaisesRegex(OSError, "write"):
            self.p.save(self.work)
        self.assertEqual(attempts, [attempts[0]] * 2)
        self.assertEqual(set(self.folder.iterdir()), {self.work})
        self.assertEqual(self.work.read_bytes(), self.before)

    def test_error_guidance_uses_no_paths(self):
        for code in (5, 32, 33):
            e = busy(code)
            for text in (messages.save_notice(e, pdf=False).message, messages.unreadable_target(e)):
                self.assertIn("同期", text)
                self.assertIn("Windows エラー " + str(code), text)
                self.assertNotIn("PRIVATE", text)
        self.assertIn("空き容量", messages.save_notice(busy(112), pdf=False).message)

    def test_one_recovery_state_per_session_and_no_backup_in_work_folder(self):
        session = recovery.Session(self.base / ("a" * 32))
        self.addCleanup(session.release)
        for i in range(6):
            self.p.record.comments[0].text = str(i)
            session.write(recovery.Snapshot.capture(self.p, None, None))
        self.assertEqual({p.name for p in session.path.iterdir()},
                         {"review.json", "original.pdf", "active.lock"})
        self.assertEqual(session.read().project.record.comments[0].text, "5")
        self.assertEqual(list(self.folder.iterdir()), [self.work])
        self.assertEqual(self.work.read_bytes(), self.before)

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_actual_windows_lock_on_stage_and_destination(self):
        for name in ("new.rps", self.work.name):
            with self.subTest(name=name):
                dst = self.folder / name
                readers = []
                replace = os.replace if dst == self.work else os.rename

                def guarded(src, path):
                    if not readers:
                        readers.append((src if dst != self.work else dst).open("rb"))
                    replace(src, path)

                def release(_):
                    readers[0].close()
                    stage, = self.folder.glob(".~rp-*.tmp")
                    self.assertTrue(stage.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)

                try:
                    with patch.object(os, replace.__name__, guarded), patch.object(workoutput.time, "sleep", release):
                        self.p.save(dst)
                    self.assertTrue(readers[0].closed)
                    self.assert_committed(dst)
                finally:
                    for reader in readers:
                        reader.close()

    @unittest.skipUnless(os.name == "nt", "Windows hidden files")
    def test_write_hidden_do_not_commit_if_unhide_fails(self):
        hide = workoutput._hidden

        def deny_clear(path, value):
            if not value:
                self.assertTrue(path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN)
                raise busy()
            hide(path, value)

        with patch.object(workoutput, "_hidden", deny_clear), \
                patch.object(workoutput.time, "sleep"), self.assertRaises(PermissionError):
            self.p.save(self.work)
        self.assertEqual(self.work.read_bytes(), self.before)
        self.assertFalse(list(self.folder.glob(".~rp-*.tmp")))
