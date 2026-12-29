"""Creation time belongs to a confirmed comment, never to its number or a file."""

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz

from packages.review import pdfcompose, pdftext, recovery, texrender
from packages.review.project import Project
from packages.review.record import (
    ReviewRecord, TextSelection, decode_record, encode_record, new_comment_pin,
)
from packages.review.reportpdf import generate_comment_pdf
from packages.review.session import EditSession


STAMP = datetime.fromisoformat("2026-12-31T23:59:41+09:00")
NEXT = datetime.fromisoformat("2027-01-01T00:01:02-04:00")


class TimeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.old = new_comment_pin(0, 140, 300, "Legacy")
        record = ReviewRecord("test", "Review", "paper.pdf", comments=[self.old],
                              updated_at="2024-06-14", issued_at="2024-06-15")
        with fitz.open() as doc:
            doc.new_page(width=595, height=842).insert_text((100, 120), "Manuscript")
            self.project = Project(doc.tobytes(), record)
        self.session = EditSession(self.project)
        self.pins = record.comments

    def add(self, time=STAMP, y=120, text="Short", selection=None):
        with patch("packages.review.session.datetime") as clock:
            edit = self.session.begin(0, 100, y, None, selection)
            draft = self.session.draft(lambda: (text, "blue"))
            self.assertIsNone(draft.created_at)
            clock.now.assert_not_called()
            clock.now.return_value.astimezone.return_value = time
            self.session.commit(edit, text, "blue")
            clock.now.assert_called_once()
        return self.pins[-1]

    def test_edit_move_recolor_delete_and_replay_keep_the_original_time(self):
        pin = self.add()
        self.assertEqual(pin.created_at.isoformat(), STAMP.isoformat())
        self.assertEqual(pin.creation_label(short=True), "12/31 23:59")
        with patch("packages.review.session.datetime") as clock:
            for p in (self.old, pin):
                edit = self.session.begin(p.page, p.pdf_x, p.pdf_y, p, p.selection)
                self.session.commit(edit, "Changed", "green")
                self.session.change(p, replace(p, pdf_y=p.pdf_y + 20))
            self.assertIsNone(self.old.created_at)
            self.session.change(pin, None)
            self.assertNotIn("comment_created_at", encode_record(self.project.record))
            for _ in range(6):
                self.assertTrue(self.session.replay(redo=False))
            self.assertEqual(self.pins, [self.old])
            for _ in range(5):
                self.assertTrue(self.session.replay(redo=True))
            self.assertEqual(self.pins[-1].created_at, STAMP)
            self.assertIsNone(self.old.created_at)
            clock.now.assert_not_called()

    def test_format_one_map_is_optional_and_keyed_by_stable_ids(self):
        path = self.folder / "edited.rps"
        first = self.add(selection=TextSelection("Manuscript", [(100, 109, 165, 124)]))
        second = self.add(NEXT, y=80)
        self.project.save(path)
        with ZipFile(path) as archive:
            raw = json.loads(archive.read("review.json"))
            self.assertEqual(archive.read("original.pdf"), self.project.pdf)
        self.assertEqual(raw["version"], 1)
        self.assertEqual(raw["comment_created_at"],
                         {first.id: STAMP.isoformat(), second.id: NEXT.isoformat()})
        for item in raw["record"]["comments"]:
            self.assertNotIn("created_at", item)
        reopened = Project.load(path)
        self.assertEqual(reopened.record, self.project.record)
        self.assertEqual(reopened.record.comments[-1].creation_label(), "2027/01/01 00:01")
        reopened.record.comments.reverse()
        reopened.save(path)
        self.assertEqual(Project.load(path).record, reopened.record)

    def test_invalid_metadata_and_unknown_ids_cannot_supply_visible_text(self):
        pin = self.add()
        data = encode_record(self.project.record)["record"]
        for bad in (None, [], 3, True, "2024-02-30T00:00:00+09:00",
                    "2024-02-28", "2024-02-28T00:00:00", "not a date"):
            with self.subTest(value=bad):
                record = decode_record(data, created_at={pin.id: bad, "extra": STAMP.isoformat()})
                self.assertEqual([p.creation_label() for p in record.comments], ["", ""])
                self.assertNotIn("comment_created_at", encode_record(record))

    def test_recovery_distinguishes_existing_and_new_drafts(self):
        pin = self.add()
        backup = recovery.Session(self.folder / ("a" * 32))
        self.addCleanup(backup.release)
        for draft in [replace(pin, text="Unconfirmed"), new_comment_pin(0, 88, 45, "New draft")]:
            backup.write(recovery.Snapshot.capture(self.project, None, draft))
            result = backup.read()
            self.assertEqual(result.draft, draft)
            self.assertEqual(result.project.record, self.project.record)
            data = json.loads(backup.state.read_text(encoding="utf-8"))
            self.assertNotIn("created_at", data["draft"])
            self.assertEqual(data["comment_created_at"], {pin.id: STAMP.isoformat()})

    def publish(self, two_up):
        path = self.folder / ("spread.pdf" if two_up else "list.pdf")
        generate_comment_pdf(self.project.record, self.project.pdf, str(path),
                             "Timestamps", two_up=two_up)
        result = fitz.open(path)
        self.addCleanup(result.close)
        return result

    def test_mixed_dates_right_alignment_fallback_and_checkbox_in_both_layouts(self):
        first = self.add()
        # Meiryo and the portable font have different advances. Exercise
        # exactly one line which leaves too little room for a date.
        columns = int(pdfcompose.LIST_WIDTH / pdftext.character_width("W")) - 1
        second = self.add(NEXT, y=200, text="W" * columns)
        for two_up in (True, False):
            out = self.publish(two_up)
            page = out[-1]
            boxes = [w.rect for w in page.widgets()]
            self.assertEqual(len(boxes), 3)
            a, = page.search_for(first.creation_label())
            b, = page.search_for(second.creation_label())
            self.assertAlmostEqual(a.x1, b.x1, delta=1)
            self.assertLess(a.x1, boxes[0].x0)
            self.assertAlmostEqual((a.y0 + a.y1) / 2, boxes[0].y0 + 9, delta=2)
            self.assertGreater(b.y0, boxes[1].y1)
            self.assertLess(b.y1, boxes[2].y0)
            self.assertLess(b.y0, boxes[1].y1 + 12)
            self.assertNotIn("2024", page.get_text())
            if not two_up:
                self.assertNotIn("2026", out[0].get_text())
                self.assertFalse(any(link["from"].intersects(b) for link in page.get_links()))

    def test_multisheet_comment_repeats_neither_date_nor_checkbox(self):
        self.pins.clear()
        pin = self.add(text="\n".join(["W" * 46] * 83))
        prepared = pdfcompose.prepare_comments(self.project.record)
        parts = list(pdfcompose.paginate([(1, pin)], prepared))
        self.assertGreater(len(parts), 1)
        self.assertEqual(sum(entry.date_below for sheet in parts for entry in sheet), 1)
        for sheet in parts:
            self.assertLessEqual(sheet[-1].bottom, pdfcompose.LIST_BOTTOM)
        for two_up in (True, False):
            out = self.publish(two_up)
            self.assertEqual(sum(len(p.search_for(pin.creation_label())) for p in out), 1)
            self.assertEqual(sum(len(list(p.widgets())) for p in out), 1)
            self.assertEqual(sum(p.get_text().count("W") for p in out), 83 * 46)

    def test_full_page_formula_leaves_room_for_date_without_a_blank_part(self):
        self.pins.clear()
        pin = self.add(text=r"\begin{align*}x&=y\end{align*}")
        artifact = texrender.FormulaArtifact(pin.text, "not-rendered.pdf", 20, 1800)
        with patch.object(texrender, "render_formula", return_value=artifact):
            prepared = pdfcompose.prepare_comments(self.project.record)
        first, continuation = list(pdfcompose.paginate([(1, pin)], prepared))
        self.assertEqual([block["kind"] for block in first[0].blocks], ["display"])
        self.assertAlmostEqual(first[0].bottom, pdfcompose.LIST_BOTTOM)
        self.assertTrue(first[0].date_below)
        self.assertFalse(continuation[0].date_below)
        self.assertEqual(continuation[0].blocks[0]["kind"], "source_label")

    def test_display_math_footer_clears_copy_area_and_unlinked_source(self):
        self.pins.clear()
        pin = self.add(text=r"\begin{align*} x_1 &= x_2 - 1 \end{align*}")
        out = self.publish(False)
        page = out[1]
        date, = page.search_for(pin.creation_label())
        gray, = [s["rect"] for s in page.get_drawings()
                 if s["fill"] and abs(s["fill"][0] - 0.95) < 0.001]
        self.assertGreater(date.y0, gray.y1)
        self.assertIn(r"\begin{align*}", page.get_text())
        back, = page.get_links()
        self.assertLessEqual(back["from"].y1, gray.y0)
