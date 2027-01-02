"""Single-document workflow, portable work files, and color regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import fitz

from packages.review import __version__
from packages.review.app import ReviewApp
from packages.review.pagecanvas import PageCanvas
from packages.review.session import EditSession
from packages.review.history import CommentHistory
from packages.review.project import EXTENSION, Project
from packages.review.record import COLORS, TextSelection, new_comment_pin
from packages.review.reportpdf import HIGHLIGHT_FILL_OPACITY, PIN_FILL_OPACITY


class ProjectTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.source = self.folder / "原稿.pdf"
        self.work = self.folder / "続き.rps"
        with fitz.open() as doc:
            doc.new_page().insert_text((80, 160), "Sample paper")
            doc.save(self.source)
        self.project = Project.from_pdf(self.source)
        self.selection = TextSelection("Sample", [(80, 147, 118, 163)])
        self.project.record.comments = [
            new_comment_pin(0, 65, 155, "置換", self.selection, "pink"),
            new_comment_pin(0, 210, 300, r"測定値 $\bm{x}_i$", color="blue"),
        ]

    def test_portable_file_restores_pdf_and_both_kinds_of_comments(self):
        self.assertEqual(EXTENSION, ".rps")
        self.project.save(self.work)
        pdf = self.source.read_bytes()
        self.source.rename(self.folder / "moved.pdf")
        restored = Project.load(self.work)
        self.assertEqual(restored.pdf, pdf)
        self.assertEqual(restored.record, self.project.record)
        with restored.open_document() as doc:
            self.assertIn("Sample paper", doc[0].get_text())
        restored.record.comments[0].color = "green"
        restored.save(self.work)
        self.assertEqual(Project.load(self.work).record.comments[0].color, "green")

    def test_format_one_work_file_preserves_metadata_and_defaults(self):
        # Independent of the current writer, including optional fields that
        # may be absent in files saved by earlier versions.
        data = ('{"version":1,"record":{"target_id":"paper","target_name":"原稿",'
                '"pdf_relpath":"paper.pdf","issued_at":"2025-03-01","updated_at":"2025-02-01",'
                '"comments":[{"id":"a","page":0,"pdf_x":42,"pdf_y":72,"text":"確認"}]}}')
        with ZipFile(self.work, "w") as archive:
            archive.writestr("review.json", data)
            archive.writestr("original.pdf", self.project.pdf)
        original = self.work.read_bytes()
        project = Project.load(self.work)
        pin, = project.record.comments
        self.assertEqual((pin.text, pin.selection, pin.color), ("確認", None, "yellow"))
        self.assertEqual(project.record.issued_at, "2025-03-01")
        self.assertEqual(project.record.updated_at, "2025-02-01")
        copy = self.folder / "別名.rps"
        project.save(copy)
        self.assertEqual(Project.load(copy).record, project.record)
        self.assertEqual(self.work.read_bytes(), original)

    def test_cannot_replace_source_or_mix_file_types(self):
        self.project.save(self.work)
        for project in (self.project, Project.load(self.work)):
            with self.assertRaises(ValueError):
                project.publish(self.source)
            with self.assertRaises(ValueError):
                project.publish(self.work)
            with self.assertRaises(ValueError):
                project.save(self.source)
        self.assertEqual(self.source.read_bytes(), self.project.pdf)

    def test_failed_save_preserves_previous_file(self):
        self.project.save(self.work)
        original = self.work.read_bytes()
        with patch.object(ZipFile, "writestr", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.project.save(self.work)
        self.assertEqual(self.work.read_bytes(), original)
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.work})

    def test_reject_damaged_coordinates_and_unknown_versions(self):
        self.project.record.comments[0].selection.rects = [(0, 0, 900000, 900000)]
        with self.assertRaises(ValueError):
            self.project.open_document()
        with ZipFile(self.work, "w") as archive:
            archive.writestr("review.json", '{"version": 999}')
            archive.writestr("original.pdf", self.project.pdf)
        with self.assertRaises(ValueError):
            Project.load(self.work)

    def test_repeat_publish_preserves_colors_links_and_text(self):
        self.project.record.comments = [
            new_comment_pin(0, 65, 155 + i * 30, key, self.selection, key)
            for i, key in enumerate(COLORS)
        ]
        self.project.save(self.work)
        output = self.folder / "学生用.pdf"
        project = Project.load(self.work)
        for _ in range(2):
            project.publish(output, two_up=False)
        self.assertEqual(self.source.read_bytes(), self.project.pdf)
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.work, output})
        with fitz.open(output) as result:
            self.assertEqual(len(result), 2)
            self.assertIn("Sample paper", result[0].get_text())
            for page in result:
                self.assertEqual(len(page.get_links()), len(COLORS))
            for opacity in [HIGHLIGHT_FILL_OPACITY, PIN_FILL_OPACITY]:
                marks = [mark for mark in result[0].get_drawings()
                         if abs((mark["fill_opacity"] or 0) - opacity) < 1e-5]
                self.assertEqual(len(marks), len(COLORS))
                for mark, pin in zip(marks, project.record.comments):
                    self.assertEqual(tuple(round(c * 255) for c in mark["fill"]), pin.rgb)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.app = ReviewApp.__new__(ReviewApp)
        project = Mock(record=Mock(pdf_relpath="sample.pdf", comments=[]), repaired=False)
        self.app.session = EditSession(project, unsaved=True)
        self.app.backup_warning = Mock()
        self.app.backups = Mock(failed=False, writer=None)
        self.app.root = Mock()
        self.app._marks = Mock(hidden=False)
        self.app.editor = Mock()
        self.app._preview = Mock()
        self.app.editor.resume_if_open.return_value = False
        self.app.busy = False
        self.app.work_path = None
        self.app._initial_view = None
        self.app.page_layout = []
        self.app._refresh = Mock()
        self.app._run = lambda _, run, done, **kw: done(run())
        self.app.status = Mock()

    def test_review_title_keeps_version_and_unsaved_indicator(self):
        app = self.app
        app.record.comments = []
        app.list_button = Mock()
        app.save_status = Mock()
        app.comment_list = None
        for dirty, prefix in [(True, "* "), (False, "")]:
            app.session.history = CommentHistory(unsaved=dirty)
            ReviewApp._refresh(app)
            app.root.title.assert_called_with(f"{prefix}sample.pdf  —  ReviewPapers v{__version__}")

    @patch("packages.review.pagecanvas.ImageTk.PhotoImage")
    def test_long_document_scroll_keeps_only_nearby_images_and_offsets(self, photo):
        app = self.app
        app.doc = fitz.open()
        self.addCleanup(app.doc.close)
        for i in range(60):
            app.doc.new_page(width=300 if i == 30 else 600, height=800)
        app.project.page_sizes = tuple((p.rect.width, p.rect.height) for p in app.doc)
        app.canvas = Mock()
        app.canvas.winfo_width.return_value = 602
        app.canvas.winfo_height.return_value = 600
        app.canvas.yview.return_value = (0, 0.01)
        app.canvas.canvasy.side_effect = lambda y: y
        app.canvas.canvasx.side_effect = lambda x: x
        app.UI_SCALE = 1
        app.zoom_percent = 100
        app.zoom_label = Mock()
        app.hsb = Mock()
        app._pointer = None
        app._initial_view = None
        app.page_layout = []
        app._pages = PageCanvas(app.canvas, app.doc)
        app._sync_pin_pages = Mock()
        app._clear_selection = Mock()
        app._draw_pins = Mock()
        app.page_label = Mock()
        app._rebuild_page_layout()
        self.assertEqual(set(app._pages.photos), {0, 1})
        top = app.page_layout[30]["y0"]
        app.canvas.canvasy.side_effect = lambda y: y + top
        app._render_visible_pages()
        self.assertEqual(set(app._pages.photos), {29, 30, 31})
        self.assertEqual(app._page_point(251, 100, 30), (100, 100))
        self.assertEqual(photo.call_count, 5)

    def test_edit_color_and_delete_preserve_other_comments(self):
        app = self.app
        app.editor = Mock()
        app.editor.resume_if_open.return_value = False
        app._draw_pins = Mock()
        app.canvas = Mock()
        app.vsb, app.hsb = Mock(), Mock()
        app._pointer = None
        app._hint = Mock()
        app.session.color = "yellow"
        app.record.comments = []
        app.history.mark_saved()
        app._open_comment_dialog(0, 10, 20)
        commit, _ = app.editor.open.call_args.args[-2:]
        commit("first", "blue")
        self.assertTrue(app.dirty)
        self.assertEqual(app.session.color, "blue")
        first = app.record.comments[0]
        app._open_comment_dialog(0, 40, 20)
        commit, _ = app.editor.open.call_args.args[-2:]
        commit("second", "pink")
        app._open_comment_dialog(0, 10, 20, first)
        edit, remove = app.editor.open.call_args.args[-2:]
        edit("updated", "green")
        self.assertEqual([pin.color for pin in app.record.comments], ["green", "pink"])
        remove()
        self.assertEqual([pin.text for pin in app.record.comments], ["second"])

    @patch("packages.review.app.filedialog.asksaveasfilename")
    def test_every_publish_asks_and_does_not_mark_draft_saved(self, choose):
        choose.side_effect = ["one.pdf", "", "two.pdf"]
        for _ in range(3):
            self.app._publish()
        self.assertEqual(choose.call_count, 3)
        self.assertEqual(self.app.project.publish.call_count, 2)
        self.assertTrue(self.app.dirty)

    @patch("packages.review.app.filedialog.asksaveasfilename", return_value="notes.rps")
    def test_subsequent_saves_reuse_path(self, choose):
        self.app._save()
        self.app._save()
        self.assertEqual(choose.call_count, 1)
        self.assertFalse(self.app.dirty)
        self.assertEqual(self.app.work_path, Path("notes.rps"))
        self.assertEqual(self.app.project.save.call_count, 2)

    def test_taskbar_close_cannot_discard_an_uncommitted_comment(self):
        self.app.editor.resume_if_open.return_value = True
        self.app.history.mark_saved()
        self.app.doc = Mock()
        self.app._close()
        self.app.doc.close.assert_not_called()
        self.app.root.destroy.assert_not_called()

    @patch("packages.review.app.messagebox.askyesnocancel", return_value=True)
    @patch("packages.review.app.filedialog.asksaveasfilename", return_value="")
    def test_cancel_save_on_exit_keeps_review_open(self, choose, prompt):
        self.app._close()
        self.assertTrue(self.app.dirty)
        self.app.root.destroy.assert_not_called()
        self.app.project.save.assert_not_called()
