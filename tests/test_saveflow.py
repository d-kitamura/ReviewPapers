"""Exercise retry boundaries directly, without constructing a ReviewApp."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from packages.review import decisions
from packages.review.project import CheckedOutput, Project, _export_revision
from packages.review.revisions import SaveConflict, WorkRevision
from packages.review.saveflow import SaveFlow


class SaveFlowTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / "output.pdf"
        self.project = Mock(spec=Project)
        self.project.record = Mock(pdf_relpath="paper.pdf")
        self.project.save_baseline.return_value = None
        self.run = Mock(side_effect=lambda label, work, done, **options: done(work()))
        self.flow = SaveFlow(None, self.project, run=self.run, decide=Mock(), current_view=Mock(),
                             on_saved=Mock(), on_export=Mock(), edit_pin=Mock())

    def test_baseline_failure_can_only_offer_a_copy(self):
        for pdf in (False, True):
            with self.subTest(pdf=pdf), patch.object(self.flow.targets, "baseline",
                    side_effect=PermissionError()), patch("tkinter.filedialog.asksaveasfilename",
                                                          return_value=str(self.path)):
                self.flow.decide.return_value = False
                if pdf:
                    self.flow.publish(two_up=True)
                else:
                    self.flow.save(self.path.with_suffix(".rps"), close_after=True)
                self.assertIs(self.flow.decide.call_args.args[0],
                              decisions.publish_copy if pdf else decisions.save_copy)
                self.project.save.assert_not_called()
                self.project.publish.assert_not_called()
                self.flow.on_saved.assert_not_called()
                self.flow.on_export.assert_not_called()

    def test_retry_keeps_the_original_save_and_close_request(self):
        path = self.path.with_suffix(".rps")
        self.project.save.side_effect = [PermissionError(), None]
        self.flow.decide.return_value = "retry"
        self.flow.save(path, close_after=True)
        self.assertEqual(self.run.call_count, 2)
        first, second = self.project.save.call_args_list
        self.assertEqual(first, second)
        self.flow.on_saved.assert_called_once_with(path, True)
        self.flow.on_export.assert_not_called()

    def test_retry_reuses_layout_but_requires_new_overwrite_consent(self):
        self.path.write_bytes(b"previous")
        revision = WorkRevision.current(self.path)
        plan = Mock()
        self.project.publish.side_effect = [
            CheckedOutput(revision, 1, plan), PermissionError(), None]
        self.flow.decide.side_effect = ["overwrite", "retry"]
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(self.path)):
            self.flow.publish(two_up=False)
        attempts = [c.kwargs for c in self.project.publish.call_args_list]
        self.assertEqual([a["overwrite"] for a in attempts], [None, revision, None])
        self.assertEqual([a["approved"] for a in attempts], [None, plan, plan])
        self.assertEqual([a["two_up"] for a in attempts], [False] * 3)
        self.assertEqual(len({id(c.kwargs["control"]) for c in self.run.call_args_list}), 3)
        self.flow.on_export.assert_called_once_with(self.path)
        self.flow.on_saved.assert_not_called()

    def test_replacing_target_invalidates_old_plan_only_at_that_path(self):
        old = WorkRevision.current(self.path)
        self.path.write_bytes(b"arrived")
        current = WorkRevision.current(self.path)
        with self.assertRaises(SaveConflict):
            _export_revision(self.path, current, None, old)
        with self.assertRaises(SaveConflict):
            _export_revision(self.path, current, old, None)
        copy = self.path.with_name("copy.pdf")
        self.assertEqual(_export_revision(copy, None, None, old), WorkRevision.current(copy))
        self.assertEqual(self.path.read_bytes(), b"arrived")
