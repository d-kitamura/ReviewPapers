"""Text styles have no TeX execution path and preserve exact user input."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz

from packages.review import pdfcompose, pdftext, preview, recovery, texrender, textstyle
from packages.review.errors import UserError
from packages.review.record import ReviewRecord, new_comment_pin
from packages.review.reportpdf import generate_comment_pdf
from packages.review.project import Project
from packages.review.session import EditSession


COMMANDS = "textrm textsf texttt textbf textmd textit textsl textsc textup textnormal emph".split()
EXAMPLE = r"ここは\textbf{重要}、\texttt{paper_data-v1.csv} と \textsc{ReviewPapers}"


def visible(source):
    return "".join(part.face.visible(part.source) for part in textstyle.parse(source))


class StyleTests(unittest.TestCase):
    def test_all_text_commands_without_invoking_tectonic(self):
        with patch.object(texrender, "render_formula", side_effect=AssertionError):
            for cmd in COMMANDS:
                text = "\\" + cmd + "{Ab漢}"
                parts = preview.render_parts(text, 2)
                self.assertTrue(all(not p.image and not p.error for p in parts))
                self.assertEqual(visible(text), "AB漢" if cmd == "textsc" else "Ab漢")
                blocks, errors = pdfcompose.build_comment_blocks(text, 350)
                self.assertEqual([b["kind"] for b in blocks], ["line"])
                self.assertFalse(errors)

    def test_japanese_font_choices_are_independent_of_latin_fallbacks(self):
        for cmd, family, shape in [("textrm", "mincho", "up"), ("textsf", "gothic", "up"),
                                   ("texttt", "fixed", "up"), ("textit", "body", "sl"),
                                   ("textsl", "body", "sl"), ("textsc", "body", "up")]:
            part = textstyle.parse("\\" + cmd + "{漢字Abc}")[0]
            self.assertEqual((part.face.family, part.face.shape), (family, shape))

    def test_relative_emphasis_and_independent_resets(self):
        text = (r"\textrm{\textbf{A\textmd{B}\textit{C\textup{D}}"
                r"\textnormal{E}F}}G")
        parts = textstyle.parse(text)
        self.assertEqual([(p.face.family, p.face.bold, p.face.shape) for p in parts], [
            ("rm", True, "up"), ("rm", False, "up"), ("rm", True, "it"),
            ("rm", True, "up"), ("body", False, "up"), ("rm", True, "up"),
            ("body", False, "up")])
        a, b, c = textstyle.parse(r"\emph{重要Note\emph{戻すBack}}")
        self.assertTrue(a.face.bold)
        self.assertEqual(b.face.shape, "it")
        self.assertEqual(c.face, textstyle.BODY)
        self.assertEqual(c.source, "戻すBack")

    def test_examples_and_incomplete_input_remain_readable(self):
        for s in [r"\textbf{unfinished", r"\textbf{}", r"\textsf{ }", r"\textfoo{X}",
                  r"\textbfmore{ABC}", r"C:\text\foo", r"\texttt{foo", r"\input{example}"]:
            self.assertEqual(visible(s), s)
        self.assertEqual(visible(r"\\textbf{A \emph{B}}"), r"\textbf{A \emph{B}}")
        self.assertEqual(visible(r"\textit{a{1}b}c"), "a{1}bc")
        self.assertEqual(visible("\\textbf{a\nb}"), "a\nb")
        self.assertEqual(visible(r"\textbf{" * 2600 + "ok" + "}" * 2600), "ok")

    def test_math_is_opaque_and_only_real_math_is_listed(self):
        formula = r"$\textbf{S}_{i}+\bm{x}$"
        self.assertFalse(textstyle.has_markup(formula))
        raw = r"前\textbf{英 \textit{ABC}" + formula + "後}"
        left, mid, formula_part, right = textstyle.parse(raw)[1:]
        self.assertTrue(left.face.bold and mid.face.bold and right.face.bold)
        self.assertEqual(formula_part.source, formula)
        self.assertEqual(formula_part.start, raw.index("$"))
        with patch.object(texrender, "render_formula", return_value=texrender.FormulaArtifact(
                formula, "formula.pdf", 38, 14)) as render:
            blocks, errors = pdfcompose.build_comment_blocks(raw, 350)
        self.assertFalse(errors)
        render.assert_called_once_with(formula, counter=texrender.EquationCounter(0))
        self.assertEqual(blocks[-1]["lines"], [formula])
        with self.assertRaises(texrender.TeXSyntaxError):
            textstyle.parse(r"\textbf{$\input{secret}$}")

    def test_measured_wrap_with_narrow_lines_and_multiline_fonts(self):
        src = (r"\textrm{漢字Light}\texttt{paper_01}\textsl{123}\textsc{Paper}" * 26)
        blocks, errors = pdfcompose.build_comment_blocks(src, 85)
        self.assertGreater(len(blocks), 20)
        self.assertFalse(errors)
        for line in blocks:
            self.assertLessEqual(sum(r["width"] for r in line["runs"]), 85.001)
        self.assertEqual("".join(r["value"] for b in blocks for r in b["runs"]),
                         "漢字Lightpaper_01123Paper" * 26)


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.folder = Path(tmp.name)
        self.addCleanup(tmp.cleanup)
        self.pin = new_comment_pin(0, 100, 125, EXAMPLE)
        with fitz.open() as doc:
            doc.new_page().insert_text((120, 120), "paper")
            self.project = Project(doc.tobytes(), ReviewRecord(
                "review", "paper", "paper.pdf", comments=[self.pin]))
        self.path = self.folder / "work.rps"

    def test_v1_compatibility_and_legacy_literal_examples(self):
        self.project.save(self.path)
        self.assertEqual(Project.load(self.path).record, self.project.record)
        with ZipFile(self.path) as archive:
            data = json.loads(archive.read("review.json"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(data.pop("comment_styles"), {self.pin.id: True})
        self.assertNotIn("formatted", data["record"]["comments"][0])
        for meta in ({}, {"comment_styles": {self.pin.id: "true"}}, {"comment_styles": []}):
            with ZipFile(self.path, "w") as archive:
                archive.writestr("review.json", json.dumps(dict(data, **meta)))
                archive.writestr("original.pdf", self.project.pdf)
            p = Project.load(self.path)
            legacy, = p.record.comments
            self.assertFalse(legacy.formatted)
            self.assertEqual(legacy.text, EXAMPLE)
            literal = pdfcompose.prepare_comments(p.record).blocks[legacy.id]
            self.assertEqual(literal[0]["runs"][0]["value"], EXAMPLE)
            new = new_comment_pin(0, 110, 140, EXAMPLE)
            p.record.comments.append(new)
            p.save(self.path)
            self.assertEqual(Project.load(self.path).record, p.record)

    def test_switch_draft_recovery_undo_and_stale_export(self):
        self.pin.formatted = False
        session = EditSession(self.project)
        edit = session.begin(0, 100, 125, self.pin, None)
        draft = session.draft(lambda: (self.pin.text, self.pin.color), formatted=True)
        backup = recovery.Session(self.folder / ("a" * 32))
        self.addCleanup(backup.release)
        backup.write(recovery.Snapshot.capture(self.project, None, draft))
        recovered = backup.read()
        self.assertEqual(recovered.draft, draft)
        self.assertFalse(recovered.project.record.comments[0].formatted)
        prepared = pdfcompose.prepare_comments(self.project.record)
        self.assertTrue(session.commit(edit, self.pin.text, self.pin.color, formatted=True))
        with self.assertRaises(UserError):
            pdfcompose.verify_comments(self.project.record, prepared.state)
        session.replay(redo=False)
        self.assertFalse(self.pin.formatted)
        session.replay(redo=True)
        self.assertTrue(self.pin.formatted)
        self.assertEqual(self.pin.text, EXAMPLE)

    def test_pdf_styles_unicode_copy_and_links(self):
        self.pin.text = EXAMPLE + "\n" + r"\textrm{明朝 ABC} \textit{Italic} \textsf{Sans} \textsl{Slant}"
        for two_up in (False, True):
            dest = self.folder / f"{two_up}.pdf"
            generate_comment_pdf(self.project.record, self.project.pdf, str(dest), "Test", two_up=two_up)
            with fitz.open(dest) as doc:
                page = doc[0 if two_up else 1]
                text = page.get_text()
                self.assertIn("重要", text)
                self.assertIn("paper_data-v1.csv", text)
                self.assertIn("ReviewPapers", text)
                self.assertIn("明朝", text)
                self.assertNotIn("TeXソース", text)
                self.assertNotIn(r"\text", text)
                fonts = [f[3] for f in page.get_fonts()]
                self.assertIn("Times-Roman", fonts)
                self.assertIn("Times-Italic", fonts)
                self.assertIn("Courier", fonts)
                if pdftext.MINCHO_FILE:
                    self.assertIn("RPMincho", [f[4] for f in page.get_fonts()])
                self.assertEqual(len(list(page.widgets())), 1)
                self.assertTrue(page.annot_xrefs())
                self.assertEqual(len(page.get_links()), 0 if two_up else 1)
                self.assertGreater(page.get_pixmap().width, 0)
