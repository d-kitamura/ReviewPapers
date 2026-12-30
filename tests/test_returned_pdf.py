"""Regression coverage for returned PDFs, literal math and file error recovery."""

import errno
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import BadZipFile

import fitz

from packages.review import decisions, messages, pdfchecks, pdftext, preview, reportpdf, texrender
from review_support import review_window
from packages.review.errors import UserError
from packages.review.project import CheckedOutput, Project
from packages.review.record import new_comment_pin
from packages.review.revisions import SaveConflict


class ReturnTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.input = self.base / "draft.pdf"
        self.out = self.base / "学生の返答.pdf"
        self.other = self.base / "別名.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((30, 40), "Paper")
            doc.save(self.input)
        self.project = Project.from_pdf(self.input)
        self.pins = self.project.record.comments
        self.pins.extend(new_comment_pin(0, 90, y, "Note") for y in (80, 120, 190))

    def student_copy(self, two_up=True):
        self.assertIsNone(self.project.publish(self.other, two_up=two_up))
        with fitz.open(self.other) as doc:
            page = doc[0 if two_up else 1]
            for i, box in enumerate(page.widgets()):
                box.field_value = i != 1
                box.update()
            doc.save(self.out)
        self.other.unlink()
        return self.out.read_bytes()

    def app(self):
        return review_window(self.project)

    def test_comment_copy_preserves_punctuation_spaces_and_compatibility_characters(self):
        lines = ["paper_data-v1.csv x_i", "https://example.org/a_b-c?x=1&y=2#fig_3",
                 "a  b -5 dB", "ASCII ~ _ -"]
        if pdftext.FONT_FILE:
            # These include pairs sharing glyphs in Meiryo or Harano Aji.
            lines += ["-5 dB と −5 dB と －5 dB", "測定速度 髙﨑 崎 塚塚 神神",
                      "−－ ‐‑‒- –‒ _x ~∼"]
        self.pins[:] = [new_comment_pin(0, 80, 65, "\n".join(lines) + "\n" + r"$x_i-1$")]
        for mode in (True, False):
            with self.subTest(two_up=mode):
                self.assertIsNone(self.project.publish(self.out, two_up=mode))
                with fitz.open(self.out) as doc:
                    listing = doc[0 if mode else 1]
                    left = 595 if mode else 0
                    body = listing.get_text(clip=(left + 60, 95, left + 547, 440))
                    self.assertEqual(body.splitlines()[:len(lines)], lines)
                    self.assertIn("$x_i-1$", body)
                    self.assertEqual(len(doc), 1 if mode else 2)

    def test_repeated_manuscript_and_comment_fonts_are_independent(self):
        self.pins[:] = [new_comment_pin(0, 80, 65, "old_file-1.csv")]
        self.project.publish(self.other)
        p = Project.from_pdf(self.other)
        p.record.comments = [new_comment_pin(0, 60, 110, "new_file-2.csv\n" * 55)]
        for mode in (True, False):
            self.assertIsNone(p.publish(self.out, two_up=mode))
            with fitz.open(self.out) as doc:
                text = "".join(pg.get_text() for pg in doc)
                self.assertEqual(text.count("new_file-2.csv"), 55)
                self.assertEqual(text.count("old_file-1.csv"), len(doc) if mode else 1)
                self.assertGreater(len(doc), 1)

    def test_rechecking_preserves_source_checks_only_in_original_form(self):
        source = self.student_copy()
        p = Project.from_pdf(self.out)
        p.record.comments = [new_comment_pin(0, 55, 160, "New")]
        for mode in (True, False):
            with self.subTest(two_up=mode):
                self.assertIsNone(p.publish(self.other, two_up=mode))
                with fitz.open(self.other) as doc:
                    listing = doc[0 if mode else 1]
                    box, = list(listing.widgets())
                    for key in ("V", "AS"):
                        doc.xref_set_key(box.xref, key, "/Yes")
                    doc.saveIncr()
                plan = p.publish(self.other, two_up=mode)
                self.assertIsInstance(plan, CheckedOutput)
                self.assertEqual(plan.count, 1 if mode else 3)
                with patch.object(decisions, "file_choice", return_value="overwrite") as ask:
                    decisions.checked_pdf(None, plan.count, two_up=mode, same_name=False)
                    notice = ask.call_args.args[1]
                    self.assertIn(f"{plan.count}件検出", notice.message)
                    self.assertIn("固定" if mode else "操作できます", notice.message)
                    self.assertIn("未チェック", notice.message)
                    self.assertNotIn("失われます", notice.message)
                    self.assertTrue(ask.call_args.kwargs["prefer_copy"])
                self.assertIsNone(p.publish(self.other, two_up=mode, approved=plan.prepared,
                                            overwrite=plan.revision))
                self.assertEqual(pdfchecks.checked_count(self.other), 0 if mode else 2)
                with fitz.open(self.other) as result:
                    self.assertEqual(result.is_form_pdf, 1 if mode else 4)
                    self.assertEqual(result[0 if mode else 1].first_widget.field_value, "Off")
                self.assertEqual(self.out.read_bytes(), source)

    @patch("packages.review.decisions.file_choice")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_same_name_checked_revision_prefers_copy_and_preserves_original(self, choose, confirm):
        work = self.base / "review.rps"
        self.project.save(work)
        original = self.student_copy()
        target = self.base / "new" / "DRAFT.PDF"
        target.parent.mkdir()
        target.write_bytes(original)
        app = review_window(Project.load(work), work)
        choose.side_effect = [str(target), str(target), str(self.other)]
        confirm.side_effect = ["cancel", "copy"]
        app._publish()
        self.assertEqual(target.read_bytes(), original)
        app._publish(two_up=False)
        self.assertEqual(confirm.call_count, 2)
        self.assertEqual(target.read_bytes(), original)
        for call in confirm.call_args_list:
            notice = call.args[1]
            self.assertIn("原稿と同じ名前", notice.title)
            self.assertIn("改訂", notice.message)
            self.assertIn("2件検出", notice.message)
            self.assertTrue(call.kwargs["prefer_copy"])
        self.assertIn("_別名", choose.call_args.kwargs["initialfile"])
        with fitz.open(self.other) as result:
            self.assertEqual(len(result), 2)

    def test_same_name_retry_does_not_reuse_permission_or_skip_math(self):
        work = self.base / "review.rps"
        self.pins[0].text = "bad $"
        self.project.save(work)
        with fitz.open() as doc:
            doc.new_page().insert_text((80, 100), "Revised")
            revised = doc.tobytes()
        self.input.write_bytes(revised)
        app = review_window(Project.load(work), work)
        with patch("packages.review.app.filedialog.asksaveasfilename", return_value=str(self.input)), \
                patch.object(decisions, "check_math", return_value=("publish", None)) as math, \
                patch.object(decisions, "checked_pdf", side_effect=["overwrite", "cancel"]) as ask, \
                patch.object(decisions, "save_problem", return_value="retry"), \
                patch("os.replace", side_effect=PermissionError("busy")):
            app._publish()
        math.assert_called_once()
        self.assertEqual(ask.call_count, 2)
        for call in ask.call_args_list:
            self.assertEqual(call.args[1], 0)
            self.assertTrue(call.kwargs["same_name"])
        self.assertEqual(self.input.read_bytes(), revised)

    def test_warn_before_both_layouts_and_bind_approval_to_one_revision(self):
        for mode in (True, False):
            original = self.student_copy(mode)
            plan = self.project.publish(self.out, two_up=not mode)
            self.assertIsInstance(plan, CheckedOutput)
            self.assertEqual(plan.count, 2)
            self.assertEqual(self.out.read_bytes(), original)
            with self.assertRaises(SaveConflict):
                self.project.publish(self.other, overwrite=plan.revision)
            self.out.write_bytes(original + b"\n")
            with self.assertRaises(SaveConflict):
                self.project.publish(self.out, overwrite=plan.revision)
            self.assertEqual(self.out.read_bytes(), original + b"\n")
            plan = self.project.publish(self.out)
            self.assertIsNone(self.project.publish(self.out, approved=plan.prepared,
                                                    overwrite=plan.revision))
            self.assertEqual(pdfchecks.checked_count(self.out), 0)

    def test_concurrent_new_file_survives_first_export(self):
        generate = reportpdf.generate_comment_pdf

        def add_student_file(*args, **kwargs):
            generate(*args, **kwargs)
            self.out.write_bytes(b"another save")

        with patch.object(reportpdf, "generate_comment_pdf", side_effect=add_student_file):
            with self.assertRaises(SaveConflict):
                self.project.publish(self.out)
        self.assertEqual(self.out.read_bytes(), b"another save")
        self.assertEqual(set(self.base.iterdir()), {self.input, self.out})

    def test_protect_value_or_visible_appearance_and_renamed_fields(self):
        self.project.publish(self.other)
        with fitz.open(self.other) as doc:
            page = doc[0]
            a, b, c = list(page.widgets())
            doc.xref_set_key(a.xref, "V", "/Yes")
            doc.xref_set_key(b.xref, "AS", "/Yes")
            doc.xref_set_key(b.xref, "T", "(RP_done_2_)")
            doc.xref_set_key(c.xref, "AS", "/Yes")
            # Renaming a real ReviewPapers field must not bypass protection.
            doc.xref_set_key(c.xref, "T", "(unrelated)")
            doc.save(self.out)
        self.assertEqual(pdfchecks.checked_count(self.out), 3)


    @patch("packages.review.decisions.publish_copy", return_value=True)
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_altered_checked_fields_are_protected_or_saved_as_a_copy(self, choose, copy):
        for mode in (True, False):
            self.project.publish(self.other, two_up=mode)
            with fitz.open(self.other) as doc:
                page = doc[0 if mode else 1]
                a, b, c = list(page.widgets())
                doc.xref_set_key(a.xref, "V", "/Yes")
                doc.xref_set_key(a.xref, "TU", "(changed)")
                doc.xref_set_key(b.xref, "AS", "/Yes")
                doc.xref_set_key(b.xref, "T", "(changed)")
                doc.save(self.out)
                self.assertEqual(pdfchecks.checked_count(self.out), 2)
                c.field_value = True
                c.update()
                doc.xref_set_key(c.xref, "TU", "(changed)")
                doc.xref_set_key(c.xref, "T", "(changed again)")
                doc.save(self.out)
            before = self.out.read_bytes()
            with self.assertRaises(pdfchecks.AmbiguousChecks):
                self.project.publish(self.out)
            self.other.unlink()
            choose.side_effect = [str(self.out), str(self.other)]
            self.app()._publish(two_up=mode)
            self.assertEqual(self.out.read_bytes(), before)
            self.assertEqual(pdfchecks.checked_count(self.other), 0)
            self.other.unlink()
        self.assertEqual(copy.call_count, 2)

    @patch("packages.review.app.messagebox.showerror")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_wrong_extensions_identify_operation_and_do_not_leak_paths(self, choose, show):
        choose.return_value = str(self.base / "PRIVATE.bad")
        app = self.app()
        app.work_path = None
        for operation, expected in ((app._save, ".rps"), (app._publish, ".pdf")):
            operation()
            title, message = show.call_args.args
            self.assertIn(expected, message)
            self.assertNotIn("開け", title)
            self.assertTrue(app.dirty)
        self.assertFalse(Path(choose.return_value).exists())
        self.assertNotIn("PRIVATE", messages.read_notice(ValueError("PRIVATE。")).message)

    @patch("packages.review.decisions.check_math")
    @patch("packages.review.decisions.save_problem", return_value="cancel")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_math_io_is_not_a_request_to_publish_literal_source(self, choose, problem, check):
        choose.return_value = str(self.out)
        self.pins[0].text = "$x$"
        for error, word in [(OSError(errno.ENOSPC, "PRIVATE"), "空き容量"),
                            (PermissionError("PRIVATE"), "権限")]:
            with patch.object(texrender, "render_formula", side_effect=error):
                self.app()._publish()
            notice = problem.call_args.args[1]
            self.assertIn(word, notice.message)
            self.assertNotIn("PRIVATE", notice.message)
            self.assertFalse(self.out.exists())
        check.assert_not_called()

    def test_native_tex_io_errors_are_classified_before_shortening_logs(self):
        for line, expected in [("No space left on device (os error 112)", OSError),
                               ("Access is denied. (os error 5)", texrender.TeXEnvironmentError)]:
            failure = Mock(returncode=1, stdout="", stderr=line + "\n" + "detail\n" * 15)
            with patch.object(texrender, "_compile", return_value=failure), \
                    patch.object(texrender, "_compiler", return_value=(["test"], None)), \
                    self.assertRaises(expected) as caught:
                texrender.render_formula("$x$", str(self.base))
            if expected is OSError:
                self.assertTrue(messages.space_error(caught.exception))

    def test_missing_standard_folders_never_offer_to_print_literal_math(self):
        failure = Mock(returncode=1, stderr="Unable to find standard directories for platform\n"
                       + "PRIVATE\n" * 20, stdout="")
        self.pins[0].text = "$x$"
        with patch.object(texrender, "_compile", return_value=failure), \
                patch.object(texrender, "_compiler", return_value=(["test"], None)), \
                patch.object(texrender, "default_cache_dir", return_value=str(self.base)):
            parts = preview.render_parts("$x$", 1)
            self.assertIn("標準フォルダー", parts[0].error)
            self.assertNotIn("PRIVATE", parts[0].error)
            self.assertTrue(parts[0].environment_error)
            with self.assertRaisesRegex(UserError, "コメント1.*標準フォルダー") as failure_notice:
                reportpdf.prepare_comments(self.project.record)
            self.assertIsInstance(failure_notice.exception.__cause__, texrender.TeXEnvironmentError)
            failure.stderr = "formula.tex: Undefined control sequence. PRIVATE"
            plan = reportpdf.prepare_comments(self.project.record)
            self.assertEqual(len(plan.issues), 1)
            self.assertIn("未定義", plan.issues[0].detail)
            self.assertNotIn("PRIVATE", plan.issues[0].detail)

    def test_reject_bad_formula_before_commit_and_rebuild_old_cache(self):
        def result(pages):
            with fitz.open() as doc:
                for i in range(pages):
                    doc.new_page().insert_text((25, 40), "x")
                return doc.tobytes()

        good, bad = result(1), result(2)
        generated = [bad, bad, good, good, good]

        def compile_pdf(command, environment, tex, folder, timeout):
            (folder / "formula.pdf").write_bytes(generated.pop(0))

        cache = self.base / "cache"
        with patch.object(texrender, "_compiler", return_value=(["test"], None)), \
                patch.object(texrender, "_run_compiler", side_effect=compile_pdf) as compile_job:
            for attempt in (1, 2):
                with self.assertRaises(texrender.TeXEnvironmentError):
                    texrender.render_formula("$x$", str(cache))
                self.assertFalse(list(cache.rglob("*.pdf")))
                self.assertEqual(compile_job.call_count, attempt)
            artifact = texrender.render_formula("$x$", str(cache))
            saved = Path(artifact.pdf_path)
            for invalid in (bad, b"broken"):
                saved.write_bytes(invalid)
                self.assertEqual(texrender.render_formula("$x$", str(cache)), artifact)
                self.assertEqual(saved.read_bytes(), good)
            self.assertEqual(texrender.render_formula("$x$", str(cache)), artifact)
            self.assertEqual(compile_job.call_count, 5)

    def test_unreadable_destination_remains_untouched(self):
        self.out.write_bytes(b"%PDF-1.7 damaged")
        with self.assertRaises(pdfchecks.UnreadableOutput):
            self.project.publish(self.out)
        self.assertEqual(self.out.read_bytes(), b"%PDF-1.7 damaged")

    @patch("packages.review.decisions.checked_pdf")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_cancel_copy_then_replace_only_with_explicit_consent(self, choose, confirm):
        app = self.app()
        original = self.student_copy()
        choose.side_effect = list(map(str, [self.out, self.out, self.other, self.out]))
        confirm.side_effect = ["cancel", "copy", "overwrite"]
        app._publish()
        self.assertEqual(self.out.read_bytes(), original)
        app._publish(two_up=False)
        self.assertEqual(self.out.read_bytes(), original)
        with fitz.open(self.other) as doc:
            self.assertEqual(len(doc), 2)
        app._publish()
        self.assertEqual(pdfchecks.checked_count(self.out), 0)
        self.assertEqual([c.args[1] for c in confirm.call_args_list], [2, 2, 2])
        self.assertTrue(app.dirty)
        app.history.mark_saved.assert_not_called()

    @patch("packages.review.decisions.check_math", return_value=("publish", None))
    @patch("packages.review.decisions.checked_pdf", return_value="copy")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_approving_raw_math_never_approves_overwrite(self, choose, confirm, math):
        original = self.student_copy()
        self.pins[0].text = "$α$"
        choose.side_effect = [str(self.out), str(self.other)]
        self.app()._publish()
        math.assert_called_once()
        confirm.assert_called_once()
        self.assertEqual(self.out.read_bytes(), original)
        with fitz.open(self.other) as doc:
            self.assertIn("$α$", doc[0].get_text())

    @patch("packages.review.decisions.save_problem")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_locked_pdf_retry_and_copy_keep_original_layout(self, choose, decision):
        app = self.app()
        choose.side_effect = [str(self.out), str(self.other)]
        decision.side_effect = ["retry", "copy"]
        publish = self.project.publish
        attempts = []

        def locked(path, **kwargs):
            attempts.append(path)
            if path == self.out:
                raise PermissionError("secret-path")
            return publish(path, **kwargs)

        with patch.object(self.project, "publish", side_effect=locked):
            app._publish(two_up=False)
        self.assertEqual(attempts, [self.out, self.out, self.other])
        self.assertIn("保存先のPDFが他のアプリケーションで開かれているか、",
                      decision.call_args.args[1].message)
        self.assertNotIn("secret-path", decision.call_args.args[1].message)
        with fitz.open(self.other) as doc:
            self.assertEqual(len(doc), 2)
        self.assertTrue(app.dirty)

    @patch("packages.review.decisions.save_problem", return_value="copy")
    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_no_space_allows_save_as_without_losing_work(self, choose, decision):
        app = self.app()
        app.work_path = self.base / "before.rps"
        self.project.save(app.work_path)
        old = app.work_path.read_bytes()
        self.pins[0].text = "new text"
        copy = self.base / "after.rps"
        choose.return_value = str(copy)
        save = self.project.save

        def full(path, **kwargs):
            if path != copy:
                raise OSError(errno.ENOSPC, "disk full")
            save(path, **kwargs)

        with patch.object(self.project, "save", side_effect=full):
            app._save()
        self.assertIn("空き容量", decision.call_args.args[1].message)
        self.assertEqual((self.base / "before.rps").read_bytes(), old)
        self.assertEqual(Project.load(copy).record, self.project.record)
        self.assertFalse(app.dirty)

    def test_password_and_damage_have_recovery_instructions(self):
        with fitz.open(self.input) as doc:
            doc.save(self.other, encryption=fitz.PDF_ENCRYPT_AES_256,
                     owner_pw="test", user_pw="user")
        with self.assertRaisesRegex(ValueError, "パスワード"):
            Project.from_pdf(self.other).open_document()
        self.other.write_bytes(b"broken")
        with self.assertRaises(BadZipFile) as failure:
            Project.load(self.other)
        notice = messages.read_notice(failure.exception, work=True)
        self.assertIn("バックアップ", notice.message)
        self.assertNotIn("zip", notice.message)
        self.assertIn("破損", messages.read_notice(fitz.FileDataError("broken")).message)

    def test_cropped_rewritten_progress_box_blocks_silent_overwrite(self):
        for mode in (True, False):
            self.project.publish(self.other, two_up=mode)
            for changes in range(4):
                with fitz.open(self.other) as doc:
                    page = doc[0 if mode else 1]
                    xref = page.first_widget.xref
                    doc.xref_set_key(xref, "AS", "/Yes")
                    doc.xref_set_key(xref, "V", "/Yes")
                    if changes >= 1:
                        doc.xref_set_key(xref, "TU", "null")
                    if changes >= 2:
                        ref = int(doc.xref_get_key(xref, "AP/N/Yes")[1].split()[0])
                        doc.update_stream(ref, doc.xref_stream(ref) + b"\n ")
                    if changes >= 3:
                        crop = page.cropbox
                        crop.x1 -= 5
                        page.set_cropbox(crop)
                    doc.save(self.out)
                if changes < 3:
                    self.assertEqual(pdfchecks.checked_count(self.out), 1)
                else:
                    before = self.out.read_bytes()
                    with self.assertRaises(pdfchecks.AmbiguousChecks):
                        self.project.publish(self.out, two_up=mode)
                    self.assertEqual(before, self.out.read_bytes())

    def test_numbered_equation_ink_tail_and_tag_survive_cache_and_both_layouts(self):
        for count in (16, 17, 20):
            body = "y&=" + "x+" * count + "12345"
            source = r"\begin{align}" + "\n" + body + "\n" + r"\end{align}"
            artifact = texrender.render_formula(source, str(self.base))
            with patch.object(texrender, "_compile", side_effect=AssertionError("cache miss")):
                self.assertEqual(texrender.render_formula(source, str(self.base)), artifact)
            with fitz.open(artifact.pdf_path) as doc:
                page = doc[0]
                self.assertIn("12345", page.get_text())
                self.assertIn("(1)", page.get_text())
                self.assertLessEqual(max(r[2] for _, r in page.get_bboxlog()), page.rect.width)
        self.pins[0].text = source
        for mode in (True, False):
            self.assertIsNone(self.project.publish(self.out, two_up=mode))
            with fitz.open(self.out) as doc:
                page = doc[0 if mode else 1]
                # Distinguish the actual math glyphs from the copyable source.
                self.assertIn("(1)", page.get_text())
                self.assertGreaterEqual(len(page.search_for("12345")), 2)

    def test_failed_reflow_is_not_cached(self):
        source = r"\begin{align}y&=x\end{align}"
        with patch.object(texrender, "_required_width", return_value=450) as width:
            with self.assertRaisesRegex(texrender.TeXRenderError, "幅"):
                texrender.render_formula(source, str(self.base / "cache"))
            self.assertEqual(width.call_count, 2)
        self.assertFalse(list((self.base / "cache").rglob("*.pdf")))

    def test_direct_unicode_is_warned_in_preview_before_cache_or_compiler(self):
        with patch.object(texrender, "_compiler") as launch:
            parts = preview.render_parts("前 $α+β=γ$ 後", 1)
            self.assertEqual(parts[0].segment.source, "前 ")
            self.assertIn(r"\alpha", parts[1].error)
            self.assertIn(r"\beta", parts[1].error)
            self.assertIn(r"\gamma", parts[1].error)
            self.assertIsNone(parts[1].image)
            self.assertIn("数式の外", preview.render_parts(r"$\text{平均}$", 1)[0].error)
            launch.assert_not_called()

    def test_verbatim_copy_in_both_layouts_and_unchanged_work_file(self):
        sources = ["$α + β = γ$", r"$\text{平均}_i = \mu$", r"\begin{align*}x &= 出力\end{align*}"]
        for pin, text in zip(self.pins, sources):
            pin.text = "説明 " + text
        work = self.base / "従来.rps"
        self.project.save(work)
        before = work.read_bytes()
        for mode in (True, False):
            project = Project.load(work)
            plan = project.publish(self.out, two_up=mode)
            self.assertEqual([i.number for i in plan.issues], [1, 2, 3])
            self.assertIsNone(project.publish(self.out, approved=plan, two_up=mode))
            with fitz.open(self.out) as doc:
                page = doc[0 if mode else 1]
                self.assertNotIn("可能性", page.get_text())
                for source in sources:
                    self.assertEqual(page.get_text().count(source), 2)
                boxes = [d["rect"] for d in page.get_drawings()
                         if d["fill"] and abs(d["fill"][0] - .95) < .001]
                self.assertEqual(len(boxes), 3)
                for box, source in zip(boxes, sources):
                    self.assertIn(source, page.get_text(clip=box))
        self.assertEqual(work.read_bytes(), before)
