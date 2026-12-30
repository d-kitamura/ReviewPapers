"""Manuscript destinations must survive both layouts, independently of comment links."""

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import fitz

from packages.review.errors import UserError
from packages.review.project import Project
from packages.review.record import ReviewRecord, new_comment_pin


def add_links(doc, page_number, destinations):
    page = doc[page_number]
    refs = []
    for i, dest in enumerate(destinations):
        ref = doc.get_new_xref()
        # Exercise both direct /Dest and /A /GoTo actions.
        action = f"/Dest {dest}" if i % 2 == 0 else f"/A <</S /GoTo /D {dest}>>"
        y = 670 - 28 * i
        doc.update_object(ref, f"<</Subtype/Link /Rect[40 {y} 140 {y+16}] {action}>>")
        refs.append(f"{ref} 0 R")
    doc.xref_set_key(page.xref, "Annots", "[" + " ".join(refs) + "]")


def original_links(doc, index):
    """Read actual destination arrays. get_links() loses Fit modes and nulls."""
    result = []
    for ref, kind, _ in doc[index].annot_xrefs():
        if kind != fitz.PDF_ANNOT_LINK:
            continue
        if doc.xref_get_key(ref, "A/S")[1] != "/GoTo":
            continue
        # The test's original links are confined to this strip. None of the
        # added number pins, list cells or navigation arrows occupies it.
        x0 = float(doc.xref_get_key(ref, "Rect")[1].strip("[]").split()[0])
        if abs(x0 - 40) > .01:
            continue
        value = doc.xref_get_key(ref, "A/D")[1]
        head, mode = value.strip("[]").split("/")
        result.append((int(head.split()[0]), mode.split()))
    return result


class PaperLinksTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "review.pdf"
        self.source = fitz.open()
        self.addCleanup(self.source.close)
        for i in range(2):
            self.source.new_page().insert_text((40, 52), f"Page {i}")
        self.record = ReviewRecord("draft", "draft", "draft.pdf")

    def test_modes_named_trees_nulls_and_repeated_click_areas(self):
        doc = self.source
        target = doc.page_xref(1)
        modes = ["Fit", "FitH 500", "FitV 120", "FitR 10 110 530 610", "XYZ 60 500 1.25",
                 "XYZ null 500 null", "FitB", "FitBH null", "FitBV 50"]
        doc.xref_set_key(doc.pdf_catalog(), "Dests", f"<</top [{target} 0 R /FitH 500]>>")
        names = doc.get_new_xref()
        doc.update_object(names, f"<</Names[(spot)<</D[{target} 0 R /XYZ 60 500 1.25]>>]>>")
        doc.xref_set_key(doc.pdf_catalog(), "Names", f"<</Dests {names} 0 R>>")
        add_links(doc, 0, [f"[{target} 0 R /{mode}]" for mode in modes] + ["(spot)", "/top"])
        doc[0].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(170, 140, 230, 162),
                            "uri": "https://example.org/notes"})
        self.record.comments = [
            new_comment_pin(0, 260, 100 + n * 80, "\n".join(["Line"] * 30)) for n in range(3)]
        self.record.comments.append(new_comment_pin(1, 250, 240, "Last page"))
        p = Project(doc.tobytes(), self.record)
        for two in (True, False):
            with self.subTest(two_up=two):
                self.assertIsNone(p.publish(self.out, two_up=two))
                with fitz.open(self.out) as result:
                    dest = result.page_xref(3 if two else 4)
                    expected = [(dest, s.split()) for s in modes + [modes[4], modes[1]]]
                    for i in range(3 if two else 1):
                        self.assertEqual(original_links(result, i), expected)
                        web = [l["uri"] for l in result[i].get_links() if l["kind"] == fitz.LINK_URI]
                        self.assertEqual(web, ["https://example.org/notes"])
                    if not two:
                        self.assertEqual(result[0].get_links()[-1]["page"], 3)

    def test_target_rotation_crop_and_user_unit_apply_to_coordinates_and_axes(self):
        doc = self.source
        page = doc[1]
        page.set_mediabox((0, 0, 500, 700))
        page.set_cropbox((50, 100, 450, 600))
        doc.xref_set_key(page.xref, "UserUnit", "2")
        modes = ["XYZ 150 500 2", "FitV 150", "FitH 500", "FitBH null",
                 "FitR 150 400 250 500", "XYZ null 500 0"]
        add_links(doc, 0, [f"[{page.xref} 0 R /{mode}]" for mode in modes])
        # 1000 x 800 displayed points fit the left half at .595, with 183pt
        # above / below. The origin of the PDF crop is (50,100).
        for rotation, x, y, rect in [(90, 476, 540, [357, 421, 476, 540]),
                                     (270, 119, 302, [119, 302, 238, 421])]:
            page.set_rotation(rotation)
            p = Project(doc.tobytes(), self.record)
            for two in (True, False):
                with self.subTest(angle=rotation, two_up=two):
                    p.publish(self.out, two_up=two)
                    with fitz.open(self.out) as result:
                        actual = original_links(result, 0)
                        expected = ([f"XYZ {x} {y} 2", f"FitH {y}", f"FitV {x}", "FitBV null",
                                     "FitR " + " ".join(map(str, rect)), f"XYZ {x} null 0"]
                                    if two else modes)
                        self.assertEqual(len(actual), len(expected))
                        for (ref, args), wanted in zip(actual, expected):
                            self.assertEqual(ref, result.page_xref(1))
                            self.assertEqual(len(args), len(wanted.split()))
                            for left, right in zip(args, wanted.split()):
                                if right.isalpha():
                                    self.assertEqual(left, right)
                                else:
                                    self.assertAlmostEqual(float(left), float(right), delta=.01)

    def test_unresolved_link_stops_before_replacing_either_layout(self):
        for value in ("(missing)", "[null /Fit]", "[4 0 R /FitR 0 0 10]", "[4 0 R /Unknown]"):
            add_links(self.source, 0, [value])
            p = Project(self.source.tobytes(), self.record)
            with fitz.open() as old:
                old.new_page()
                before = old.tobytes()
            self.out.write_bytes(before)
            for two in (True, False):
                with self.assertRaisesRegex(UserError, "1 ページ.*リンク"):
                    p.publish(self.out, two_up=two)
                self.assertEqual(self.out.read_bytes(), before)

    def test_only_unrenderable_part_of_heading_can_be_omitted(self):
        work = self.folder / "draft.rps"
        pin = new_comment_pin(0, 100, 220, "Keep my comment")
        pin.created_at = datetime.fromisoformat("2026-12-30T09:45:21+09:00")
        self.record.comments = [pin]
        for title in ("通常名", "葛\U000e0100城", "原\u200b稿", "A\u200dB", "版\ufe0f", "長" * 100 + "\u200b"):
            self.record.target_name = title
            self.record.pdf_relpath = title + ".pdf"
            before = asdict(self.record)
            Project(self.source.tobytes(), self.record).save(work)
            restored = Project.load(work)
            for two in (True, False):
                with self.subTest(title=title, two_up=two):
                    self.assertIsNone(restored.publish(self.out, two_up=two))
                    with fitz.open(self.out) as result:
                        page = result[0 if two else 1]
                        heading = page.get_text(clip=(595 if two else 0, 0, page.rect.width, 35)).strip()
                        if title == "通常名":
                            self.assertIn(title, heading)
                        elif title.startswith("長"):
                            self.assertIn("長長", heading)
                        else:
                            self.assertEqual(heading, "添削コメント")
                        self.assertIn("Keep my comment", " ".join(page.get_text().split()))
                    self.assertEqual(asdict(restored.record), before)
                    self.assertEqual(asdict(Project.load(work).record), before)

    def test_unprintable_comment_still_blocks_export(self):
        self.record.target_name = "A\u200bB"
        for char in ("\u200b", "\u200d", "\ufe0f", "\U000e0100"):
            self.record.comments = [new_comment_pin(0, 80, 100, "comment" + char)]
            p = Project(self.source.tobytes(), self.record)
            for two in (True, False):
                with self.assertRaisesRegex(UserError, "表示できません"):
                    p.publish(self.out, two_up=two)
                self.assertFalse(self.out.exists())
