"""Save and publication decisions must precede any change to the user's files."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import fitz

from review_support import review_window
from packages.review.project import Project
from packages.review.errors import UserError
from packages.review.record import TextSelection, new_comment_pin
from packages.review.revisions import SaveConflict, save_guard
from packages.review.texlines import source_lines
from packages.review import reportpdf, texrender


LONG = r"$\widehat{\bm{s}}_{ij} = \bm{W}_{i}^{\mathsf{H}} \bm{x}_{ij}, \quad \bm{W}_{i} \in \mathbb{C}^{M \times N}$"


class DocumentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        profile = patch.dict(os.environ, LOCALAPPDATA=temp.name, XDG_CACHE_HOME=temp.name)
        profile.start()
        self.addCleanup(profile.stop)
        self.work = self.folder / "原稿.rps"
        self.out = self.folder / "発行.pdf"
        pdf = self.folder / "原稿.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 72), "Page 1")
            doc.new_page().insert_text((72, 72), "Page 2")
            doc.save(pdf)
        self.project = Project.from_pdf(pdf)
        self.project.record.comments = [new_comment_pin(0, 40, 70, "base")]
        self.project.save(self.work)

    def window(self):
        return review_window(self.project, self.work)

    def change_elsewhere(self):
        other = Project.load(self.work)
        other.record.comments[0].text = "next"
        other.save(self.work)
        return self.work.read_bytes()

    def test_detect_same_size_and_time_change_then_save_copy(self):
        old = self.work.stat()
        self.project = Project.load(self.work)
        self.project.record.comments[0].text = "mine"
        current = self.change_elsewhere()
        os.utime(self.work, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(old.st_size, self.work.stat().st_size)
        for _ in range(2):
            with self.assertRaises(SaveConflict):
                self.project.save(self.work)
            self.assertEqual(current, self.work.read_bytes())
        copy = self.folder / "続き.rps"
        self.project.save(copy)
        self.project.save(copy)
        self.assertEqual(Project.load(copy).record, self.project.record)
        self.assertEqual(current, self.work.read_bytes())

    def test_moved_file_or_another_writer_never_silently_replaces_work(self):
        data = self.work.read_bytes()
        with save_guard(self.work), self.assertRaises(SaveConflict):
            self.project.save(self.work)
        self.assertEqual(data, self.work.read_bytes())
        self.work.unlink()
        with self.assertRaises(SaveConflict):
            self.project.save(self.work)
        self.assertFalse(self.work.exists())
        self.assertFalse(list(self.folder.glob("*.rps")))

    def test_failed_replace_does_not_advance_revision(self):
        self.project.record.comments[0].text = "revision"
        with patch("os.replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.project.save(self.work)
        self.project.save(self.work)
        self.assertEqual(Project.load(self.work).record, self.project.record)

    @patch("packages.review.app.filedialog.asksaveasfilename")
    @patch("packages.review.decisions.save_copy")
    def test_save_on_exit_cancel_same_path_and_save_as(self, decision, choose):
        app = self.window()
        current = self.change_elsewhere()
        app.project.record.comments[0].text = "mine"
        decision.side_effect = [False, True, False, True, True]
        copy = self.folder / "続き.rps"
        choose.side_effect = [str(self.work), "", str(copy)]
        for _ in range(3):
            app._save(close_after=True)
            app.root.destroy.assert_not_called()
            self.assertTrue(app.dirty)
            app.history.mark_saved.assert_not_called()
            self.assertEqual(self.work.read_bytes(), current)
        app._save()
        self.assertFalse(app.dirty)
        self.assertEqual(app.work_path, copy)
        self.assertEqual(Project.load(copy).record, self.project.record)
        self.assertEqual(self.work.read_bytes(), current)
        app.history.mark_saved.assert_called_once()

    def test_duplicate_ids_rejected_before_typesetting_even_without_viewer(self):
        with fitz.open() as doc:
            doc.new_page()
            previous = doc.tobytes()
        self.out.write_bytes(previous)
        with patch("packages.review.pdfcompose.build_comment_blocks") as build:
            for opened in (True, False):
                project = Project.from_pdf(self.folder / "原稿.pdf")
                if opened:
                    project.open_document().close()
                a = new_comment_pin(0, 30, 70, "First")
                b = new_comment_pin(1, 10, 55, "Second")
                b.id = a.id
                project.record.comments = [a, b]
                for mode in (True, False):
                    with self.assertRaisesRegex(UserError, "重複"):
                        project.publish(self.out, two_up=mode)
                    with self.assertRaisesRegex(UserError, "重複"):
                        reportpdf.generate_comment_pdf(project.record, project.pdf, str(self.out),
                                                       "Test", two_up=mode)
                    self.assertEqual(self.out.read_bytes(), previous)
                with self.assertRaisesRegex(UserError, "重複"):
                    project.save(self.folder / "new.rps")
            build.assert_not_called()
        self.assertFalse((self.folder / "new.rps").exists())

    def test_invalid_point_comments_cannot_bypass_validation_on_direct_export(self):
        for key, value in (("pdf_x", -1), ("pdf_y", float("nan")), ("color", "unknown"),
                           ("page", True), ("page", 2), ("id", "  ")):
            p = Project.from_pdf(self.folder / "原稿.pdf")
            pin = new_comment_pin(0, 10, 20, "Check")
            setattr(pin, key, value)
            p.record.comments.append(pin)
            with self.subTest(key=key), self.assertRaises(UserError):
                p.publish(self.out)
            self.assertFalse(self.out.exists())

    def test_changed_text_requires_fresh_decision_in_both_layouts(self):
        pin = self.project.record.comments[0]
        for mode in (True, False):
            pin.text = "OLD $"
            plan = self.project.publish(self.out, two_up=mode)
            self.assertTrue(plan.issues)
            pin.text = "NEW $"
            with self.assertRaisesRegex(UserError, "変更"):
                self.project.publish(self.out, two_up=mode, approved=plan)
            with self.assertRaisesRegex(UserError, "変更"):
                reportpdf.generate_comment_pdf(self.project.record, self.project.pdf, str(self.out),
                                               "Test", two_up=mode, prepared=plan)
            self.assertFalse(self.out.exists())
            fresh = self.project.publish(self.out, two_up=mode)
            self.assertTrue(fresh.issues)
            self.assertIsNone(self.project.publish(self.out, two_up=mode, approved=fresh))
            with fitz.open(self.out) as doc:
                body = "".join(p.get_text() for p in doc)
                self.assertIn("NEW", body)
                self.assertNotIn("OLD", body)
            self.out.unlink()

    def test_in_place_selection_edit_or_reordering_invalidates_approval(self):
        pins = self.project.record.comments
        pins[0].text = "OLD $"
        pins[0].selection = TextSelection("Page", [(35, 60, 76, 70)])
        pins.append(new_comment_pin(0, 40, 70, "Second"))
        plan = self.project.publish(self.out)
        pins[0].selection.rects[0] = (35, 60, 80, 70)
        with self.assertRaisesRegex(UserError, "変更"):
            self.project.publish(self.out, approved=plan)
        pins[0].selection.rects[0] = (35, 60, 76, 70)
        pins.reverse()
        with self.assertRaisesRegex(UserError, "変更"):
            self.project.publish(self.out, approved=plan)
        self.assertFalse(self.out.exists())

    def test_bad_formulas_collect_all_comments_before_writing(self):
        pins = self.project.record.comments
        pins.extend([new_comment_pin(1, 60, 80, "Incomplete $x"),
                     new_comment_pin(0, 60, 110, "Check $x$ and $y$")])
        for mode in (True, False):
            # Existing destinations must be readable to inspect student progress.
            with fitz.open() as previous:
                previous.new_page()
                original = previous.tobytes()
            self.out.write_bytes(original)
            with patch.object(texrender, "render_formula", side_effect=texrender.TeXRenderError("PRIVATE")) as render:
                plan = self.project.publish(self.out, two_up=mode)
                self.assertEqual([(i.number, i.page, i.pin_id) for i in plan.issues],
                                 [(2, 0, pins[2].id), (3, 1, pins[1].id)])
                self.assertIn("PRIVATE", plan.issues[0].detail)
                self.assertEqual(self.out.read_bytes(), original)
                self.project.publish(self.out, two_up=mode, approved=plan)
                self.assertEqual(render.call_count, 2)
            with fitz.open(self.out) as pdf:
                body = "".join("".join(p.get_text().split()) for p in pdf)
                self.assertNotIn("PRIVATE", body)
                self.assertNotIn("エラー", body)
                for formula in ("$x$", "$y$", "Incomplete$x"):
                    self.assertIn(formula, body)
                self.assertEqual(sum(len(list(p.widgets())) for p in pdf), 3)

    @patch("packages.review.app.filedialog.asksaveasfilename")
    @patch("packages.review.decisions.check_math")
    def test_approval_cancel_edit_and_publish_preserve_unsaved_state(self, ask, choose):
        app = self.window()
        pin = new_comment_pin(1, 120, 150, "Bad $")
        app.record.comments.append(pin)
        app._edit_pin = Mock()
        choose.return_value = str(self.out)
        ask.side_effect = [("cancel", None), ("edit", pin.id), ("publish", None)]
        app._publish()
        self.assertFalse(self.out.exists())
        app._publish()
        app._edit_pin.assert_called_once_with(pin.id)
        self.assertFalse(self.out.exists())
        app.status.configure.assert_not_called()
        app._publish(two_up=False)
        with fitz.open(self.out) as pdf:
            self.assertEqual(len(pdf), 4)
        self.assertTrue(app.dirty)
        app.history.mark_saved.assert_not_called()
        pin.text = "Corrected"
        app._publish()
        self.assertEqual(ask.call_count, 3)
        with fitz.open(self.out) as pdf:
            self.assertEqual(len(pdf), 2)

    def test_real_long_source_from_both_pdfs_compiles_with_line_breaks(self):
        self.project.record.comments[0].text = LONG
        with patch.object(texrender, "default_cache_dir", return_value=str(self.folder)):
            for two_up in (True, False):
                self.assertIsNone(self.project.publish(self.out, two_up=two_up))
                with fitz.open(self.out) as doc:
                    lines = [span["text"] for page in doc for b in page.get_text("dict")["blocks"]
                             for line in b.get("lines", []) for span in line["spans"]
                             if "cour" in span["font"].lower()]
                self.assertGreater(len(lines), 1)
                self.assertIn(r"\mathbb", "\n".join(lines))
                self.assertEqual("".join("".join(lines).split()), "".join(LONG.split()))
                texrender.render_formula("\n".join(lines))


class LineTests(unittest.TestCase):
    def test_control_symbols_and_words_across_each_boundary(self):
        for token in [r"\mathbb", r"\bm", r"\%", r"\\", r"\ ", r"\begin{align*}", r"\end{align}"]:
            for n in range(1, len(token)):
                text = "x" * (24 - n) + token + "123"
                lines = source_lines(text, 24)
                self.assertIn(token, "\n".join(lines))
                self.assertEqual("".join(lines), text)
                self.assertTrue(all(len(line) <= 24 for line in lines))

    def test_explicit_breaks_blank_lines_and_preferred_operator(self):
        text = "\\begin{align*}\nx_i&=a+b+c+d+\\mathbb{R}x\\\\\n\nz&=y\n\\end{align*}"
        self.assertEqual(source_lines(text, 18),
                         [r"\begin{align*}", "x_i&=a+b+c+d+", r"\mathbb{R}x\\",
                          "", "z&=y", r"\end{align*}"])
        self.assertEqual(source_lines("x" * 120, 50), ["x" * 50, "x" * 50, "x" * 20])
