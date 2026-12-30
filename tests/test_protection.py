"""Regression tests for the v1.0.1 save and publication boundaries."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import ctypes
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import fitz

from packages.review import decisions, recovery
from review_support import review_window
from packages.review.project import Project
from packages.review.record import TextSelection, new_comment_pin
from packages.review.revisions import SaveConflict, save_guard
from packages.review.selection import PageText


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / "学生の課題 Long Folder"
        self.base.mkdir()
        env = patch.dict(os.environ, LOCALAPPDATA=tmp.name, XDG_CACHE_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.paper = self.base / "原稿.PDF"
        self.work = self.base / "one.rps"
        self.out = self.base / "result.pdf"
        self.project = self.manuscript()
        with fitz.open() as other:
            other.new_page().insert_text((30, 40), "Other paper")
            self.other = other.tobytes()

    def manuscript(self, *, crop=None, rotation=0, unit=None, layer=None, note=False):
        with fitz.open() as doc:
            page = doc.new_page(width=595, height=842)
            page.insert_text((100, 150), "PAPER A Section 1", fontsize=12)
            if crop:
                page.set_cropbox(crop)
            page.set_rotation(rotation)
            if unit:
                doc.xref_set_key(page.xref, "UserUnit", str(unit))
            if layer is not None:
                group = doc.add_ocg("Answer", on=layer)
                page.insert_text((30, 60), "Solution", oc=group)
            if note:
                page.add_text_annot((20, 50), "example")
            self.paper.write_bytes(doc.tobytes())
        p = Project.from_pdf(self.paper)
        p.record.comments.append(new_comment_pin(0, 20, 20, "first"))
        return p

    def window(self):
        return review_window(self.project)

    def test_clipped_range_reopens_with_editable_ends_and_draft(self):
        for angle in (0, 90, 180, 270):
            project = self.manuscript(crop=(102, 50, 188, 440), rotation=angle)
            with project.open_document() as doc:
                text = PageText(doc[0])
                last = (0, len(text.lines[0].chars) - 1)
                selected = text.select(last, (0, 0))
                self.assertTrue(doc[0].rect.contains(fitz.Rect(selected.rects[0])))
                self.assertEqual(text.endpoints(selected), ((0, 0), last))
            pin = new_comment_pin(0, 0, 10, "change", selected)
            project.record.comments.append(pin)
            project.save(self.work)
            p = Project.load(self.work)
            with p.open_document() as doc:
                self.assertEqual(PageText(doc[0]).endpoints(p.record.comments[1].selection),
                                 ((0, 0), last))
            session = recovery.Session(self.base / str(angle))
            self.addCleanup(session.release)
            draft = replace(pin, text="draft")
            session.write(recovery.Snapshot.capture(p, None, draft))
            self.assertEqual(session.read().draft, draft)

    def test_recover_only_identifiable_old_range_into_copy(self):
        project = self.manuscript(crop=(102, 50, 188, 440))
        old = TextSelection("PAPER A Sectio", [(-2, 87.1, 86.704, 103.588)])
        project.record.comments.append(new_comment_pin(0, 0, 80, "old", old))
        for matches in (True, False):
            if not matches:
                old.text = "Wrong"
            data = {"version": 1, "record": asdict(project.record)}
            with ZipFile(self.work, "w") as z:
                z.writestr("original.pdf", project.pdf)
                z.writestr("review.json", json.dumps(data))
            original = self.work.read_bytes()
            p = Project.load(self.work)
            if not matches:
                with self.assertRaises(ValueError):
                    p.open_document()
                continue
            with p.open_document() as doc:
                sel = p.record.comments[-1].selection
                self.assertIsNotNone(PageText(doc[0]).endpoints(sel))
                self.assertEqual(sel.rects[0][0::2], (0, 86))
            with self.assertRaises(SaveConflict):
                p.save(self.work)
            session = recovery.Session(self.base / "snapshot")
            try:
                session.write(recovery.Snapshot.capture(p, None, None))
                restored = session.read().project
                self.assertTrue(restored.repaired)
                with self.assertRaises(SaveConflict):
                    restored.save(self.work)
            finally:
                session.release()
            copy = self.base / "copy.rps"
            p.save(copy)
            self.assertEqual(self.work.read_bytes(), original)
            with Project.load(copy).open_document():
                pass

    def test_new_file_created_during_validation_survives(self):
        other = self.manuscript()
        other.record.comments[0].text = "other"
        original_open = self.project.open_document

        def open_while_saving():
            other.save(self.work)
            return original_open()

        with patch.object(self.project, "open_document", side_effect=open_while_saving):
            with self.assertRaises(SaveConflict):
                self.project.save(self.work)
        self.assertEqual(Project.load(self.work).record.comments[0].text, "other")

    def test_invalid_save_preserves_previous_version(self):
        self.project.save(self.work)
        original = self.work.read_bytes()
        pin = self.project.record.comments[0]
        pin.selection = TextSelection("bad", [(0, 0, 9999, 9999)])
        with self.assertRaises(ValueError):
            self.project.save(self.work)
        self.assertEqual(original, self.work.read_bytes())
        pin.selection = None
        self.project.save(self.work)

    def test_disallow_non_pdf_names_and_original_as_work(self):
        for name in ("renamed.data", "renamed.rps"):
            target = self.base / name
            target.write_bytes(self.project.pdf)
            with self.assertRaises(ValueError):
                Project.from_pdf(target)
        os.link(self.paper, self.work)
        with self.assertRaises(ValueError):
            self.project.save(self.work)
        self.assertEqual(self.paper.read_bytes(), self.work.read_bytes())

    def test_raw_math_consent_is_not_a_new_baseline(self):
        self.project.record.comments[0].text = "bad $"
        for mode in (True, False):
            for change in ("create", "replace", "delete"):
                with self.subTest(mode=mode, change=change):
                    self.out.unlink(missing_ok=True)
                    if change != "create":
                        self.out.write_bytes(self.other)
                    plan = self.project.publish(self.out, two_up=mode)
                    self.assertTrue(plan.issues)
                    if change == "delete":
                        self.out.unlink()
                    else:
                        self.out.write_bytes(self.other + b"\n")
                    with self.assertRaises(SaveConflict):
                        self.project.publish(self.out, two_up=mode, approved=plan)
                    if change != "delete":
                        self.assertEqual(self.out.read_bytes(), self.other + b"\n")
                    else:
                        self.assertFalse(self.out.exists())

    def test_retry_on_new_path_cannot_overwrite_competing_writer(self):
        for pdf in (False, True):
            app = self.window()
            path = self.base / ("missing-pdf" if pdf else "missing-rps") / (
                "out.pdf" if pdf else "out.rps")
            other = self.other if pdf else b"other review"

            def decide(ask, notice):
                if ask is decisions.save_problem and not path.exists():
                    path.parent.mkdir()
                    path.write_bytes(other)
                    return "retry"
                return False

            app._decision = decide
            with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(path)):
                (app._publish if pdf else app._save)()
            self.assertEqual(path.read_bytes(), other)
            self.assertTrue(app.dirty)
            app.history.mark_saved.assert_not_called()

    def test_conflict_cannot_be_approved_by_picking_same_pdf_again(self):
        app = self.window()
        copy = self.base / "separate.pdf"
        app.record.comments[0].text = "bad $"
        self.out.write_bytes(self.other)
        updated = self.other + b"\n"
        choices = []

        def decide(ask, detail):
            choices.append(ask)
            if ask is decisions.check_math:
                self.out.write_bytes(updated)
                return "publish", None
            self.assertIs(ask, decisions.publish_copy)
            return True

        app._decision = decide
        with patch("packages.review.app.filedialog.asksaveasfilename",
                   side_effect=[str(self.out), str(self.out), str(copy)]):
            app._publish(two_up=False)
        self.assertEqual(choices, [decisions.check_math, decisions.publish_copy, decisions.publish_copy])
        self.assertEqual(self.out.read_bytes(), updated)
        with fitz.open(copy) as doc:
            self.assertEqual(len(doc), 2)

    def test_check_approval_is_not_reused_after_failed_write(self):
        app = self.window()
        self.project.publish(self.out)
        with fitz.open(self.out) as doc:
            page = doc[0]
            widget = next(page.widgets())
            widget.field_value = True
            widget.update()
            checked = doc.tobytes()
        self.out.write_bytes(checked)
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.out)), \
                patch.object(decisions, "checked_pdf", side_effect=["overwrite", "cancel"]) as ask, \
                patch.object(decisions, "save_problem", return_value="retry"), \
                patch("os.replace", side_effect=PermissionError("busy")):
            app._publish()
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(self.out.read_bytes(), checked)

    def test_failed_new_save_can_retry_if_unchanged(self):
        app = self.window()
        original = os.rename if os.name == "nt" else os.link
        attempts = []

        def once(src, dst):
            attempts.append(dst)
            if len(attempts) == 1:
                raise PermissionError("busy")
            original(src, dst)

        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.work)), \
                patch.object(decisions, "save_problem", return_value="retry"), \
                patch("os.rename" if os.name == "nt" else "os.link", side_effect=once):
            app._save()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(Project.load(self.work).record, self.project.record)
        self.assertFalse(app.dirty)

    def test_failed_validation_does_not_mark_saved_or_discard_backup(self):
        self.project.save(self.work)
        before = self.work.read_bytes()
        app = self.window()
        app.work_path = self.work
        app.record.comments[0].page = 20
        app._current_view = Mock(return_value=None)
        app._checkpoint = Mock()
        with patch("packages.review.app.messagebox.showerror") as error:
            app._save(close_after=True)
        error.assert_called_once()
        app._checkpoint.assert_not_called()
        app.history.mark_saved.assert_not_called()
        app.root.destroy.assert_not_called()
        self.assertTrue(app.dirty)
        self.assertEqual(before, self.work.read_bytes())

    def test_top_right_crop_without_origin_shift_is_safe(self):
        p = self.manuscript(crop=(0, 33, 500, 842), rotation=90)
        p.publish(self.out, two_up=False)
        with fitz.open(self.out) as doc:
            self.assertIn((20, 20), doc[0].get_links()[0]["from"])

    def test_multiline_selection_at_top_and_bottom(self):
        with fitz.open() as doc:
            page = doc.new_page()
            for y in (150, 175):
                page.insert_text((100, y), "PAPER", fontsize=12)
            page.set_cropbox((40, 140, 200, 177))
            text = PageText(page)
            sel = text.select((0, 0), (1, 4))
            self.assertEqual(sel.text, "PAPER\nPAPER")
            self.assertTrue(all(page.rect.contains(fitz.Rect(r)) for r in sel.rects))
            self.assertEqual(text.endpoints(sel), ((0, 0), (1, 4)))
            self.assertEqual(text.endpoints(text.select((0, 1), (1, 3))), ((0, 1), (1, 3)))

    def test_alias_does_not_reset_conflict(self):
        self.project.save(self.work)
        other = Project.load(self.work)
        other.record.comments[0].text = "other"
        other.save(self.work)
        alias = self.base / "alias.rps"
        os.link(self.work, alias)
        before = alias.read_bytes()
        with self.assertRaises(SaveConflict):
            self.project.save(alias)
        self.assertEqual(alias.read_bytes(), before)

    @unittest.skipUnless(sys.platform == "win32", "Windows path aliases")
    def test_extended_path_and_short_names_both_ways(self):
        self.project.save(self.work)
        names = [Path("\\\\?\\" + str(self.work)), self.work.with_name("ONE.RPS")]
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetShortPathNameW(str(self.base), buf, len(buf)):
            short = Path(buf.value) / self.work.name
            if short != self.work:
                names.append(short)
        for name in names:
            for src, dst in ((self.work, name), (name, self.work)):
                self.assertTrue(src.samefile(dst))
                a, b = Project.load(src), Project.load(dst)
                b.record.comments[0].text += "!"
                b.save(dst)
                original = dst.read_bytes()
                with self.assertRaises(SaveConflict):
                    a.save(dst)
                self.assertEqual(dst.read_bytes(), original)
                with save_guard(src), self.assertRaises(SaveConflict):
                    with save_guard(dst):
                        self.fail("different lock names")

    @unittest.skipUnless(sys.platform == "win32", "8.3 leaf names")
    def test_short_leaf_stays_bound_after_save_and_reassignment(self):
        def short(path):
            buf = ctypes.create_unicode_buffer(32768)
            self.assertTrue(ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf)))
            if Path(buf.value).name == path.name:
                self.skipTest("Short names disabled on this volume")
            return Path(buf.value)

        work = self.base / "SAMPLE_001.rps"
        self.project.save(work)
        alias = short(work)
        project = Project.load(alias)
        self.assertEqual(project.work_path, work)
        for target in (alias, work, alias):
            project.record.comments[0].text += "!"
            project.save(target)
            self.assertEqual(list(self.base.glob("*.rps")), [work])
            self.assertEqual(Project.load(work).record, project.record)
        other = Project.load(work)
        other.record.comments[0].text = "external"
        other.save(work)
        before = work.read_bytes()
        with self.assertRaises(SaveConflict):
            project.save(alias)
        self.assertEqual(work.read_bytes(), before)
        work.rename(self.work)
        replacement = self.base / "SAMPLE_002.rps"
        other.save(replacement)
        if short(replacement) == alias:
            before = replacement.read_bytes()
            with self.assertRaises(SaveConflict):
                project.save(alias)
            self.assertEqual(replacement.read_bytes(), before)
        with self.assertRaises(SaveConflict):
            project.save(project.work_path)
        self.assertFalse(work.exists())

    def test_picker_to_worker_gap_preserves_competing_save_and_export(self):
        for dest in (self.work, self.out):
            for existing in (False, True):
                dest.unlink(missing_ok=True)
                if existing:
                    dest.write_bytes(self.other)
                app = self.window()
                ready, resume = Event(), Event()

                def run(message, operation, done, **options):
                    def worker():
                        ready.set()
                        if not resume.wait(5):
                            raise TimeoutError()
                        return operation()

                    with ThreadPoolExecutor(max_workers=1) as executor:
                        task = executor.submit(worker)
                        self.assertTrue(ready.wait(5))
                        dest.write_bytes(b"competing document")
                        resume.set()
                        result = task.result(timeout=10)
                    self.assertIsInstance(result, SaveConflict)
                    done(result)

                app._run = run
                app._decision = Mock(return_value=False)
                with patch("packages.review.saveflow.filedialog.asksaveasfilename", return_value=str(dest)):
                    (app._save if dest == self.work else app._publish)()
                self.assertEqual(dest.read_bytes(), b"competing document")
                self.assertTrue(app.dirty)
                app.history.mark_saved.assert_not_called()

    def test_file_created_after_last_check_survives_commit(self):
        operation = "rename" if os.name == "nt" else "link"
        move = getattr(os, operation)
        for dest in (self.work, self.out):
            def compete(src, dst):
                if dst == dest:
                    dest.write_bytes(b"newcomer")
                move(src, dst)

            with patch.object(os, operation, side_effect=compete), self.assertRaises(SaveConflict):
                (self.project.save if dest == self.work else self.project.publish)(dest)
            self.assertEqual(dest.read_bytes(), b"newcomer")
            self.assertFalse(list(self.base.glob(".~rp-*.tmp")))

    def test_invalid_units_never_replace_output(self):
        self.out.write_bytes(self.other)
        p = self.manuscript(unit=-1, rotation=90)
        with self.assertRaisesRegex(ValueError, "座標単位"):
            p.open_document()
        for mode in (True, False):
            with self.assertRaisesRegex(ValueError, "座標単位"):
                p.publish(self.out, two_up=mode)
            self.assertEqual(self.out.read_bytes(), self.other)
