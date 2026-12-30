"""Save and export decisions for one user command, including retries."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox

from packages.review import decisions, messages
from packages.review.cancellation import ExportControl
from packages.review.errors import UserError
from packages.review.pdfchecks import AmbiguousChecks, UnreadableOutput
from packages.review.project import EXTENSION, CheckedOutput, Project
from packages.review.reportpdf import PreparedComments
from packages.review.revisions import SaveConflict, SaveTargets, WorkRevision
from packages.review.viewstate import ViewState


@dataclass
class SaveFlow:
    root: tk.Tk
    project: Project
    run: Callable
    decide: Callable
    current_view: Callable[[], ViewState | None]
    on_saved: Callable[[Path, bool], None]
    on_export: Callable[[Path], None]
    edit_pin: Callable[[str], None]
    # Remember each destination's original revision across retries and
    # "save a copy" dialogs, but never across independent user commands.
    targets: SaveTargets = field(default_factory=SaveTargets, init=False)

    def _write_work(self, path: Path) -> Exception | None:
        """Worker half of Save. Only a completed replacement returns None."""
        try:
            expected = self.project.save_baseline(path) or self.targets.baseline(path)
        except SaveConflict as exc:
            return exc
        except OSError as exc:
            return SaveConflict(messages.unreadable_target(exc))
        try:
            self.project.save(path, expected=expected)
        except (OSError, SaveConflict, ValueError) as exc:
            return exc

    def _write_pdf(self, path: Path, *, two_up: bool, approved: PreparedComments | None,
                   overwrite: WorkRevision | None, events: queue.SimpleQueue,
                   control: ExportControl) -> PreparedComments | CheckedOutput | Exception | None:
        """Worker half of one attempt. No dialogs, retries or Tk calls here."""
        try:
            with control.active():
                try:
                    expected = self.targets.baseline(path)
                except OSError as exc:
                    return SaveConflict(messages.unreadable_target(exc))
                return self.project.publish(path, two_up=two_up, approved=approved,
                                            expected=expected, overwrite=overwrite, progress=events.put)
        except (OSError, SaveConflict, UnreadableOutput, UserError) as exc:
            return exc
        except Exception as exc:
            # Native MuPDF errors are not necessarily Python OSErrors.
            if messages.space_error(exc):
                return exc
            raise

    def save(self, path: Path | None, *, close_after: bool, copy_of: Path | None = None) -> None:
        if not path:
            stem = copy_of.stem + "_別名" if copy_of else Path(self.project.record.pdf_relpath).stem
            if not copy_of and self.project.recovered:
                stem += "_復元"
            elif not copy_of and self.project.repaired:
                stem += "_補正"
            name = filedialog.asksaveasfilename(
                parent=self.root, title="原稿とコメントを途中保存", initialfile=stem + EXTENSION,
                defaultextension=EXTENSION, filetypes=[("ReviewPapers 作業ファイル", "*" + EXTENSION)])
            if not name:
                return
            path = Path(name)

        try:
            path = self.targets.select(path)
        except OSError as exc:
            if self.decide(decisions.save_copy, messages.unreadable_target(exc)):
                self.save(None, close_after=close_after, copy_of=path)
            return

        # Snapshot the actual Tk viewport here, before the worker starts.
        self.project.view = self.current_view()

        write = partial(self._write_work, path)

        def saved(conflict):
            if isinstance(conflict, ValueError):
                messagebox.showerror("作業ファイルを保存できませんでした",
                                     messages.save_notice(conflict, pdf=False).message, parent=self.root)
                return
            if isinstance(conflict, OSError):
                choice = self.decide(decisions.save_problem, messages.save_notice(conflict, pdf=False))
                if choice == "retry":
                    self.run("作業ファイルを保存中…", write, saved, task="save")
                elif choice == "copy":
                    self.save(None, close_after=close_after, copy_of=path)
                return
            if isinstance(conflict, SaveConflict):
                if self.decide(decisions.save_copy, str(conflict)):
                    self.save(None, close_after=close_after, copy_of=path)
                return
            self.on_saved(path, close_after)

        self.run("作業ファイルを保存中…", write, saved, task="save")

    def publish(self, *, two_up: bool, copy_of: Path | None = None,
                prepared: PreparedComments | None = None) -> None:
        layout = "2アップ" if two_up else "従来形式"
        prefix = "添削結果_2アップ_" if two_up else "添削結果_"
        suggested = (copy_of.stem + "_別名.pdf" if copy_of else prefix + self.project.record.pdf_relpath)
        name = filedialog.asksaveasfilename(
            parent=self.root, title=f"コメント付きPDFの保存先を選択（{layout}）", defaultextension=".pdf",
            initialfile=suggested, initialdir=str(copy_of.parent) if copy_of else None,
            filetypes=[("PDF", "*.pdf")])
        if not name:
            return
        path = Path(name).absolute()
        try:
            path = self.targets.select(path)
        except OSError as exc:
            if self.decide(decisions.publish_copy, messages.unreadable_target(exc)):
                self.publish(two_up=two_up, copy_of=path, prepared=prepared)
            return

        def start(approved=None, overwrite=None):
            # Reuse only an accepted typesetting plan. Permission to replace a
            # checked copy never carries over to another path or another retry.
            events = queue.SimpleQueue()
            control = ExportControl()

            publish = partial(self._write_pdf, path, two_up=two_up, approved=approved,
                              overwrite=overwrite, events=events, control=control)
            self.run("PDFを発行中…", publish, lambda result: finish(result, approved),
                      task="publish", progress=events, control=control)

        def finish(result, approved):
            if isinstance(result, CheckedOutput):
                confirm = partial(decisions.checked_pdf, two_up=two_up, same_name=result.same_name)
                choice = self.decide(confirm, result.count)
                if choice == "copy":
                    self.publish(two_up=two_up, copy_of=path, prepared=result.prepared)
                elif choice == "overwrite":
                    start(result.prepared, result.revision)
                return
            if isinstance(result, (SaveConflict, AmbiguousChecks)):
                if self.decide(decisions.publish_copy, str(result)):
                    self.publish(two_up=two_up, copy_of=path, prepared=approved)
                return
            if isinstance(result, UserError):
                notice = messages.publish_notice(result)
                messagebox.showerror(notice.title, notice.message, parent=self.root)
                return
            if isinstance(result, Exception):
                choice = self.decide(decisions.save_problem, messages.save_notice(result, pdf=True))
                if choice == "copy":
                    self.publish(two_up=two_up, copy_of=path, prepared=approved)
                elif choice == "retry":
                    start(approved)
                return
            if isinstance(result, PreparedComments):
                action, pin_id = self.decide(decisions.check_math, result.issues)
                if action == "edit":
                    self.edit_pin(pin_id)
                elif action == "publish":
                    start(result)
                return
            # Only a completed atomic replacement makes this path actionable.
            self.on_export(path)

        start(prepared)
