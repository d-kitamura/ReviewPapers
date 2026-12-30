"""Exercise real spawned processes, including the portable Windows executable."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import multiprocessing as mp
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import fitz

from packages.review import pdfworker, preview, recovery
from packages.review.cancellation import ExportCancelled, ExportControl
from packages.review.project import CheckedOutput, Project
from packages.review.record import new_comment_pin
from packages.review.revisions import SaveConflict


class ProcessTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "試験 原稿.pdf"
        self.output = self.folder / "発行先.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((90, 90), "Original")
            doc.save(self.source)
        self.project = Project.from_pdf(self.source)
        self.pin = new_comment_pin(0, 95, 90, "要確認")
        self.project.record.comments.append(self.pin)
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(self.pool.shutdown)

    def background(self, operation, *args, **kwargs):
        return self.pool.submit(operation, *args, **kwargs).result(timeout=35)

    def tearDown(self):
        self.assertFalse([p for p in mp.active_children() if p.name == "ReviewPapers-PDF"])

    def test_viewer_and_simultaneous_jobs_use_separate_main_threads(self):
        # A callable from the standard library also works in a frozen child
        # where the tests themselves are intentionally not bundled.
        self.assertNotEqual(os.getpid(), self.background(pdfworker.run, os.getpid))
        observed = []
        receive = pdfworker._receive

        def trace(child, *args):
            observed.append((child.pid, threading.get_ident()))
            return receive(child, *args)

        with self.project.open_document() as viewer, patch.object(pdfworker, "_receive", trace):
            issued = self.pool.submit(self.project.publish, self.output)
            parts = self.pool.submit(pdfworker.run, preview.render_parts, "$α$", 2.)
            self.assertIn(r"\alpha", parts.result(timeout=35)[0].error)
            self.assertIn("Original", viewer[0].get_text())
            self.assertIsNone(issued.result(timeout=35))
        self.assertEqual(len(observed), 2)
        self.assertTrue(all(pid != os.getpid() and tid != threading.get_ident()
                            for pid, tid in observed))
        with fitz.open(self.output) as doc:
            self.assertIn("要確認", doc[0].get_text())

    def test_save_race_while_validation_is_in_another_process(self):
        work = self.folder / "競合.rps"
        entered, release = threading.Event(), threading.Event()
        receive = pdfworker._receive

        def pause(*args):
            entered.set()
            self.assertTrue(release.wait(10))
            return receive(*args)

        with patch.object(pdfworker, "_receive", pause):
            pending = self.pool.submit(self.project.save, work)
            try:
                self.assertTrue(entered.wait(10))
                other = Project.from_pdf(self.source)
                other.record.comments.append(replace(self.pin, text="先に保存"))
                other.save(work)
                before = work.read_bytes()
            finally:
                release.set()
            with self.assertRaises(SaveConflict):
                pending.result(15)
        self.assertEqual(work.read_bytes(), before)
        self.assertEqual(Project.load(work).record.comments[0].text, "先に保存")

    @unittest.skipUnless(os.name == "nt", "Windows process tree")
    def test_worker_crash_does_not_leave_its_compiler_running(self):
        import _winapi
        from _winapi import CloseHandle, OpenProcess, WaitForSingleObject

        marker = self.folder / "compiler.pid"
        script = ("import os,sys,time,pathlib; "
                  "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(15)")
        command = [sys.executable, "-I", "-c", script, str(marker)]
        receive = pdfworker._receive
        observed = []

        def crash(child, *args):
            deadline = time.monotonic() + 8
            while not marker.exists() or not marker.stat().st_size:
                if time.monotonic() >= deadline:
                    self.fail("Compiler did not start")
                time.sleep(.02)
            handle = OpenProcess(_winapi.SYNCHRONIZE, False, int(marker.read_text()))
            self.addCleanup(CloseHandle, handle)
            self.assertEqual(WaitForSingleObject(handle, 0), _winapi.WAIT_TIMEOUT)
            observed.append(handle)
            child.kill()
            child.join(5)
            return receive(child, *args)

        with patch.object(pdfworker, "_receive", crash), self.assertRaises(pdfworker.WorkerError):
            self.background(pdfworker.run, subprocess.call, command)
        self.assertEqual(WaitForSingleObject(observed[0], 3000), _winapi.WAIT_OBJECT_0)

    def test_cancellation_at_progress_and_clean_retry(self):
        self.project.publish(self.output)
        original = self.output.read_bytes()
        control = ExportControl()
        updates = []

        def stop(event):
            updates.append(event.label)
            control.request()

        def export():
            with control.active():
                self.project.publish(self.output, progress=stop)

        with self.assertRaises(ExportCancelled):
            self.background(export)
        self.assertTrue(updates)
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(set(self.folder.iterdir()), {self.output, self.source})
        self.assertIsNone(self.background(self.project.publish, self.output, two_up=False))
        with fitz.open(self.output) as doc:
            self.assertEqual(len(doc), 2)

    def test_crash_discards_staged_file_and_next_export_succeeds(self):
        self.project.publish(self.output)
        original = self.output.read_bytes()
        receive = pdfworker._receive

        def crash(child, *args):
            child.kill()
            child.join(5)
            return receive(child, *args)

        with patch.object(pdfworker, "_receive", crash), self.assertRaises(pdfworker.WorkerError):
            self.background(self.project.publish, self.output)
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(set(self.folder.iterdir()), {self.output, self.source})
        self.assertIsNone(self.background(self.project.publish, self.output))

    def test_recovery_failure_preserves_latest_draft_and_lock_can_be_reacquired(self):
        session = recovery.Session(self.folder / ("d" * 32))
        self.addCleanup(session.release)
        draft = replace(self.pin, text="書きかけ")
        session.write(recovery.Snapshot.capture(self.project, None, draft))
        staged = session.path / "rp_pending_12345678.json"
        staged.write_bytes(session.state.read_bytes())
        with patch.object(pdfworker._SPAWN.Process, "start", side_effect=OSError("private")) as start:
            with self.assertRaisesRegex(pdfworker.WorkerError, "起動できません"):
                self.background(session.read)
            self.assertEqual(start.call_count, 1)  # Never downgrade to an older draft on crash.
        session.release()
        retry = recovery.Session(session.path)
        self.addCleanup(retry.release)
        retry.acquire()
        self.assertEqual(self.background(retry.read).draft, draft)
        self.assertFalse(retry.fell_back)
        staged.write_text('{"version":1,"draft":{},"record":{}}', encoding="utf-8")
        result = self.background(retry.read)
        self.assertTrue(retry.fell_back)
        self.assertEqual(result.draft, draft)
        self.assertEqual(result.project.pdf, self.source.read_bytes())
        self.assertEqual(staged.read_text(), '{"version":1,"draft":{},"record":{}}')

    def test_revised_manuscript_after_resume_requires_its_own_approval(self):
        work = self.folder / "review.rps"
        self.project.save(work)
        resumed = Project.load(work)
        with self.assertRaisesRegex(ValueError, "原稿"):
            self.background(resumed.publish, self.source)
        with fitz.open() as doc:
            doc.new_page().insert_text((70, 75), "Revision")
            revised = doc.tobytes()
        self.source.write_bytes(revised)
        plan = self.background(resumed.publish, self.source)
        self.assertIsInstance(plan, CheckedOutput)
        self.assertTrue(plan.same_name)
        self.assertEqual(plan.count, 0)
        self.assertEqual(self.source.read_bytes(), revised)
        newer = revised + b"\n% second revision"
        self.source.write_bytes(newer)
        for path in (self.source, self.output):
            with self.assertRaises(SaveConflict):
                self.background(resumed.publish, path, approved=plan.prepared, overwrite=plan.revision)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.source.read_bytes(), newer)
        new_plan = self.background(resumed.publish, self.source)
        self.assertIsNone(self.background(resumed.publish, self.source, overwrite=new_plan.revision,
                                          approved=new_plan.prepared))
        with fitz.open(self.source) as doc:
            self.assertIn("Original", doc[0].get_text())
        self.assertEqual(Project.load(work).pdf, self.project.pdf)

    def test_edits_during_spawned_export_or_checked_overwrite_keep_existing_file(self):
        self.project.publish(self.output)
        with fitz.open(self.output) as doc:
            page = doc[0]
            box, = page.widgets()
            box.field_value = "Yes"
            box.update()
            doc.saveIncr()
        previous = self.output.read_bytes()
        plan = self.background(self.project.publish, self.output)
        self.assertIsInstance(plan, CheckedOutput)
        self.pin.text = "after confirmation"
        with self.assertRaisesRegex(ValueError, "変更"):
            self.background(self.project.publish, self.output, approved=plan.prepared,
                            overwrite=plan.revision)
        self.assertEqual(self.output.read_bytes(), previous)
        plan = self.background(self.project.publish, self.output)

        def edit(event):
            if event.label.startswith("原稿ページ"):
                self.pin.text = "changed in parent while worker was rendering"

        with self.assertRaisesRegex(ValueError, "変更"):
            self.background(self.project.publish, self.output, approved=plan.prepared,
                            overwrite=plan.revision, progress=edit)
        self.assertEqual(self.output.read_bytes(), previous)
        self.assertEqual(set(self.folder.iterdir()), {self.output, self.source})

    def test_formula_decision_checked_destination_and_last_moment_change(self):
        self.project.publish(self.output)
        with fitz.open(self.output) as doc:
            page = doc[0]
            widget, = page.widgets()
            widget.field_value = "Yes"
            widget.update()
            doc.saveIncr()
        previous = self.output.read_bytes()
        self.pin.text = "$α$"
        plan = self.background(self.project.publish, self.output)
        self.assertIn(r"\alpha", plan.issues[0].detail)
        checked = self.background(self.project.publish, self.output, approved=plan)
        self.assertIsInstance(checked, CheckedOutput)
        self.assertEqual(checked.count, 1)
        self.assertEqual(self.output.read_bytes(), previous)
        changed = previous + b"\n% newer version"

        def change(event):
            if event.label.startswith("原稿ページ"):
                self.output.write_bytes(changed)

        with self.assertRaises(SaveConflict):
            self.background(self.project.publish, self.output, approved=checked.prepared,
                            overwrite=checked.revision, progress=change)
        self.assertEqual(self.output.read_bytes(), changed)
        self.assertEqual(set(self.folder.iterdir()), {self.output, self.source})
