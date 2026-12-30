"""Interrupted checkpoints and deliberately malformed synthetic work files."""

from dataclasses import asdict, replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import fitz

from packages.review import recovery
from packages.review.errors import UserError
from packages.review.history import CommentHistory
from packages.review.project import Project
from packages.review.record import TextSelection, decode_record, new_comment_pin

# Use an actual child so neither finally blocks nor Python's normal shutdown
# run. The child works only in the synthetic session passed by the test.
_STOP_DURING_IO = """
import os, sys
from pathlib import Path
from packages.review import recovery
from packages.review.project import Project
from packages.review.record import new_comment_pin

base, when = Path(sys.argv[1]), sys.argv[2]
session = recovery.Session(base / 'recovery' / ('a' * 32))
project = Project.from_pdf(base / 'test.pdf')
draft = new_comment_pin(0, 21, 34, 'unsaved draft')
if when == 'delete':
    session.acquire()
    unlink = Path.unlink
    def stop(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if path == session.state:
            os._exit(73)
    Path.unlink = stop
    session.discard()
else:
    real = os.replace
    def stop(src, dst):
        if Path(dst).name == when:
            os._exit(73)
        real(src, dst)
    os.replace = stop
    session.write(recovery.Snapshot.capture(project, None, draft))
"""


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.folder = self.base / "recovery"
        self.session = recovery.Session(self.folder / ("a" * 32))
        self.addCleanup(self.session.release)
        src = self.base / "test.pdf"
        with fitz.open() as doc:
            doc.new_page()
            doc.save(src)
        self.project = Project.from_pdf(src)
        self.pin = new_comment_pin(0, 21, 34, "first", TextSelection("A", [(21, 34, 33, 46)]))
        self.project.record.comments.append(self.pin)

    def stop(self, when):
        process = subprocess.run([sys.executable, "-B", "-c", _STOP_DURING_IO, str(self.base), when],
                                 cwd=Path(__file__).resolve().parents[1], timeout=20)
        self.assertEqual(process.returncode, 73)

    def test_stop_before_initial_commit_reopens_draft_and_preserves_unknown_files(self):
        self.stop("review.json")
        session = self.session
        self.assertFalse(session.state.exists())
        self.assertEqual(recovery.candidates(self.folder), [session.path])
        session.acquire()
        self.assertEqual(session.title(), "test.pdf")
        self.assertEqual(session.read().draft.text, "unsaved draft")
        unknown = session.path / "other.json"
        unknown.write_bytes(b"keep")
        session.discard()
        self.assertEqual(list(session.path.iterdir()), [unknown])
        self.assertEqual(recovery.candidates(self.folder), [])

    def test_stop_before_update_keeps_old_commit_and_supports_legacy_staging(self):
        session = self.session
        session.write(recovery.Snapshot.capture(self.project, None, None))
        old = session.state.read_bytes()
        session.release()
        self.stop("review.json")
        session.acquire()
        stage = session.latest().rename(session.path / "tmp12345678.json")
        self.assertEqual(session.read().draft.text, "unsaved draft")
        self.assertEqual(session.state.read_bytes(), old)
        data = json.loads(stage.read_bytes())
        data["draft"]["page"] = 9
        stage.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(session.read().project.record, self.project.record)
        self.assertTrue(session.fell_back)
        stage.write_bytes(b"{")
        self.assertEqual(session.read().project.record, self.project.record)
        self.assertTrue(session.fell_back)
        session.discard()
        self.assertTrue(stage.exists())  # Unidentified legacy file retained.
        self.assertEqual(recovery.candidates(self.folder), [])

    def test_stop_during_pdf_write_and_cleanup_only_sweeps_unlocked_sessions(self):
        session = self.session
        self.stop("original.pdf")
        session.acquire()
        self.assertEqual(recovery.candidates(self.folder), [])
        self.assertTrue(session.path.is_dir())
        session.release()
        self.assertEqual(recovery.candidates(self.folder), [])
        self.assertFalse(session.path.exists())
        session.write(recovery.Snapshot.capture(self.project, None, None))
        session.release()
        self.stop("delete")
        self.assertTrue(session.original.exists())
        self.assertEqual(recovery.candidates(self.folder), [])
        self.assertFalse(session.path.exists())

    def test_replay_and_snapshot_do_not_share_rectangles(self):
        history = CommentHistory()
        pins = self.project.record.comments
        history.change(pins, self.pin, replace(self.pin, text="second"))
        history.mark_saved()
        snapshot = recovery.Snapshot.capture(self.project, None, self.pin)
        pins[0].selection.rects.clear()
        self.assertTrue(snapshot.project.record.comments[0].selection.rects)
        self.assertTrue(snapshot.draft.selection.rects)
        history.move(pins, redo=False)
        self.assertTrue(pins[0].selection.rects)
        history.move(pins, redo=True)
        self.assertTrue(pins[0].selection.rects)
        self.assertFalse(history.dirty)
        history.move(pins, redo=False)
        history.change(pins, self.pin, replace(self.pin, text="branch"))
        self.assertTrue(history.dirty)
        self.assertFalse(history.available(True))

    def test_damaged_comment_types_and_ranges_are_not_downgraded(self):
        raw = asdict(self.project.record)
        pin = raw["comments"][0]
        for value in ({}, None, "abc", [0], [pin, pin]):
            with self.subTest(value=value), self.assertRaises(UserError):
                decode_record(dict(raw, comments=value))
        del raw["comments"]
        with self.assertRaises(UserError):
            decode_record(raw)
        for key, bad in (("selection", [{}, False, {"text": "A", "rects": []},
                                         {"text": "A", "rects": [[0, 1, True, 3]]},
                                         {"text": "A", "rects": [[0, 1, 2]]}]),
                         ("page", [True, 0.0]), ("text", [None]), ("id", [1]),
                         ("color", [[], "invalid"]), ("pdf_x", [True, float("inf"), "0"])):
            for value in bad:
                with self.subTest(key=key, value=value), self.assertRaises(UserError):
                    decode_record(dict(raw, comments=[dict(pin, **{key: value})]))
        pin.pop("selection")
        pin.pop("color")
        self.assertIsNone(decode_record(dict(raw, comments=[pin])).comments[0].selection)
        self.assertEqual(decode_record(dict(raw, comments=[])).comments, [])

    def test_contradictory_ranges_cannot_be_resaved_or_published(self):
        work = self.base / "bad.rps"
        target = self.base / "copy.pdf"
        for bad in (TextSelection("A\nB", [(10, 10, 30, 40)]),
                    TextSelection("A", [(10, 20, 24, 40), (10, 50, 24, 70)]),
                    TextSelection("A", [(-500, 10, 1, 25)]),
                    TextSelection("A", [(18, 840, 24, 999)])):
            self.pin.selection = bad
            with ZipFile(work, "w") as z:
                z.writestr("original.pdf", self.project.pdf)
                z.writestr("review.json", json.dumps({"version": 1, "record": asdict(self.project.record)}))
            original = work.read_bytes()
            with self.subTest(bad=bad):
                with self.assertRaises(UserError):
                    Project.load(work).save(work)
                with self.assertRaises(UserError):
                    Project.load(work).publish(target)
                self.assertEqual(work.read_bytes(), original)
                self.assertFalse(target.exists())

    def test_legacy_edge_and_duplicate_layers_do_not_require_unique_text(self):
        work = self.base / "edge.rps"
        rect = (-1.5, 10, 30, 25)
        self.pin.selection = TextSelection("A\nA", [rect, rect])
        self.project.save(work)
        loaded = Project.load(work)
        with loaded.open_document():
            self.assertFalse(loaded.repaired)
            self.assertEqual(loaded.record.comments[0].selection, self.pin.selection)
        loaded.save(work)
        self.assertEqual(Project.load(work).record, self.project.record)

    def test_duplicate_members_json_keys_and_boolean_version_rejected_without_writing(self):
        raw = json.dumps({"version": 1, "record": asdict(self.project.record)})
        duplicate = raw.replace('"comments":', '"comments": [], "comments":')
        path = self.base / "damaged.rps"
        for data, extra in [(duplicate, None), (raw.replace('"version": 1', '"version": true'), None),
                            (raw, "original.pdf"), (raw, "review.json")]:
            with ZipFile(path, "w") as archive:
                archive.writestr("review.json", data)
                archive.writestr("original.pdf", self.project.pdf)
                if extra:
                    with self.assertWarns(UserWarning):
                        archive.writestr(extra, b"")
            before = path.read_bytes()
            with self.assertRaises(UserError):
                Project.load(path)
            self.assertEqual(path.read_bytes(), before)
