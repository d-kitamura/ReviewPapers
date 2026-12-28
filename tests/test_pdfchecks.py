"""A saved student PDF owns its progress independently of the teacher's project."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

import fitz

from packages.review import pdfchecks
from packages.review.project import Project
from packages.review.record import new_comment_pin
from packages.review.reportpdf import A4_H, A4_W, MARGIN


class CompletionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.original = self.folder / "draft.pdf"
        with fitz.open() as doc:
            for i in range(3):
                doc.new_page().insert_text((65, 88), f"Original {i}")
            doc.save(self.original)
        self.project = Project.from_pdf(self.original)

    def publish(self, two_up):
        path = self.folder / ("spread.pdf" if two_up else "legacy.pdf")
        self.project.publish(path, two_up=two_up)
        return path

    def verify_fields(self, path, expected, checked=()):
        with fitz.open(path) as doc:
            self.assertEqual(len(doc), len(expected))
            widgets = []
            for page, numbers in zip(doc, expected):
                boxes = list(page.widgets())
                self.assertEqual([box.field_name for box in boxes],
                                 [f"RP_done_{n}" for n in numbers])
                for number, box in zip(numbers, boxes):
                    widgets.append(box.xref)
                    self.assertEqual(box.field_type, fitz.PDF_WIDGET_TYPE_CHECKBOX)
                    self.assertIn(str(number), box.field_label)
                    self.assertFalse(box.field_flags & fitz.PDF_FIELD_IS_READ_ONLY)
                    value = "Yes" if number in checked else "Off"
                    self.assertEqual(box.field_value, value)
                    for key in ("V", "AS"):
                        self.assertEqual(doc.xref_get_key(box.xref, key), ("name", "/" + value))
                    self.assertEqual(doc.xref_get_key(box.xref, "AA")[0], "null")
                    self.assertEqual(doc.xref_get_key(box.xref, "A")[0], "null")
                    self.assertTrue(page.rect.contains(box.rect))
                    self.assertGreater(box.rect.x0, page.rect.width - MARGIN)
                    for ref, kind, _ in page.annot_xrefs():
                        if kind == fitz.PDF_ANNOT_LINK:
                            coords = doc.xref_get_key(ref, "Rect")[1].strip("[]").split()
                            link = fitz.Rect(*map(float, coords)) * page.transformation_matrix
                            self.assertFalse(box.rect.intersects(link))
            # A visible widget alone does not imply a writable PDF form tree.
            fields = doc.xref_get_key(doc.pdf_catalog(), "AcroForm/Fields")[1]
            self.assertCountEqual(widgets, [int(n) for n in re.findall(r"(\d+) 0 R", fields)])
            self.assertEqual(len(widgets), len(set(widgets)))

    def test_progress_survives_reopen_change_clear_and_fresh_export(self):
        self.project.record.comments = [new_comment_pin(p, 90, y, "Same instruction")
                                        for p, y in [(2, 180), (0, 130), (0, 80)]]
        work = self.folder / "draft.rps"
        self.project.save(work)
        before = work.read_bytes()
        for two_up, order in [(True, [[1, 2], [], [3]]), (False, [[], [1, 2], [], [], [3]])]:
            with self.subTest(two_up=two_up):
                initial = self.publish(two_up)
                self.verify_fields(initial, order)
                source = initial
                for i, checked in enumerate([[1, 3], [2, 3], []]):
                    target = self.folder / f"student-{i}.pdf"
                    with fitz.open(source) as doc:
                        toc = doc.get_toc()
                        for page, numbers in zip(doc, order):
                            for number, box in zip(numbers, page.widgets()):
                                box.field_value = number in checked
                                box.update()
                        doc.save(target)
                    self.verify_fields(target, order, checked)
                    with fitz.open(target) as student:
                        self.assertEqual(student.get_toc(), toc)
                    source = target
                self.verify_fields(self.publish(two_up), order)
                self.assertEqual(work.read_bytes(), before)
                self.assertEqual(self.project.pdf, self.original.read_bytes())

    def test_only_first_part_gets_a_box_and_footer_clears_navigation(self):
        long = "\n".join(["A"] * 80)
        self.project.record.comments = [new_comment_pin(0, 90, 80, long),
                                        new_comment_pin(0, 90, 180, "Short")]
        for two_up in (True, False):
            output = self.publish(two_up)
            self.verify_fields(output, ([] if two_up else [[]]) + [[1], [], [2], [], []])
            with fitz.open(output) as doc:
                for i in range(3):
                    page = doc[i if two_up else i + 1]
                    footer, = page.search_for("別名で保存")
                    self.assertLess(footer.y1, A4_H)
                    self.assertTrue(all(link["from"].y1 < footer.y0 for link in page.get_links()))
                    if i:
                        self.assertTrue(page.search_for("続き"))
                self.assertFalse(doc[-1].search_for("別名で保存"))

    def test_checkbox_drawings_survive_without_dingbat_fonts(self):
        self.project.record.comments = [new_comment_pin(0, 90, 80, "Read")]
        with fitz.open(self.publish(True)) as doc:
            page = doc[0]
            box = page.first_widget
            appearances = []
            for state in ("Off", "Yes"):
                kind, ref = doc.xref_get_key(box.xref, "AP/N/" + state)
                self.assertEqual(kind, "xref")
                stream = doc.xref_stream(int(ref.split()[0]))
                self.assertTrue(stream)
                self.assertNotIn(b" Tj", stream)
                appearances.append(stream)
            self.assertNotEqual(*appearances)
            rect = box.rect
            self.assertEqual(rect.x0, 2 * A4_W - MARGIN + 5)
            before = page.get_pixmap(clip=rect).samples
            doc.xref_set_key(box.xref, "V", "/Yes")
            doc.xref_set_key(box.xref, "AS", "/Yes")
            with fitz.open(stream=doc.tobytes(), filetype="pdf") as saved:
                self.assertNotEqual(before, saved[0].get_pixmap(clip=rect).samples)

    def test_original_form_with_same_name_is_independent(self):
        with fitz.open(self.original) as source:
            page = source[1]
            field = fitz.Widget()
            field.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
            field.field_name = "RP_done_1"
            field.field_value = True
            field.rect = fitz.Rect(80, 100, 96, 116)
            page.add_widget(field)
            path = self.folder / "fillable.pdf"
            source.save(path)
        self.project = Project.from_pdf(path)
        self.project.record.comments = [new_comment_pin(0, 90, 130, "One")]
        with fitz.open(self.publish(False)) as doc:
            self.assertEqual(doc.is_form_pdf, 2)
            listing, paper = doc[1], doc[2]
            self.assertNotEqual(listing.first_widget.field_name, paper.first_widget.field_name)
            self.assertEqual(paper.first_widget.field_value, "Yes")
            self.assertEqual(listing.first_widget.field_value, "Off")
        self.assertEqual(pdfchecks.checked_count(self.publish(False)), 0)
        self.verify_fields(self.publish(True), [[1], [], []])

    def test_unmarked_paper_has_no_form_or_instructions(self):
        for two_up in (True, False):
            with fitz.open(self.publish(two_up)) as doc:
                self.assertFalse(doc.is_form_pdf)
                self.assertFalse(any(p.first_widget or p.search_for("修正済") for p in doc))
