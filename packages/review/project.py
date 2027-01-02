"""A portable review consists of the exact PDF being viewed and editable notes."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import threading
from zipfile import ZIP_STORED, ZipFile

from packages.review import pdfchecks, pdfcompose, pdfview, pdfworker, reportpdf
from packages.review.errors import UserError
from packages.review.geometry import user_unit
from packages.review.cancellation import ExportControl, checkpoint, current_export
from packages.review.record import ReviewRecord, decode_record, encode_record, load_json, validate_comments
from packages.review.viewstate import ViewState
from packages.review.revisions import (
    SaveConflict, WorkRevision, commit_output, destination_path, same_destination, save_guard,
)
from packages.review.selection import PageText
from packages.review.workoutput import WorkOutput

EXTENSION = ".rps"
FORMAT_VERSION = 1


@contextmanager
def _staging_file(path: Path, prefix: str | None = None):
    """The parent owns cleanup, even if a child dies before reporting back."""
    with NamedTemporaryFile(dir=path.parent, prefix=prefix, suffix=path.suffix, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def _replace_checked(temporary: Path, path: Path, expected: WorkRevision,
                     control: ExportControl | None = None) -> None:
    with save_guard(path):
        expected.verify(path)
        if control is not None:
            control.begin_commit()
        commit_output(temporary, path, expected)


@contextmanager
def _atomic_output(path: Path, *, prefix: str | None = None):
    """Private recovery files retain their recognizable crash-recovery names."""
    with _staging_file(path, prefix) as temporary:
        yield temporary
        os.replace(temporary, path)


def check_source_name(name: str) -> None:
    if not isinstance(name, str) or Path(name).name != name or Path(name).suffix.lower() != ".pdf":
        raise UserError("原稿名が不正です。拡張子が .pdf の原稿を選択してください。")


def _check_annotations(sizes, record: ReviewRecord, *, recover_from=None,
                       legacy_pages: frozenset[int] = frozenset()) -> bool:
    """Use the same bounds when opening and saving. Only repair proven glyphs."""
    repaired = False
    validate_comments(record.comments)
    for pin in record.comments:
        if pin.page >= len(sizes):
            raise UserError("コメントのページが原稿にありません。")
        width, height = sizes[pin.page]
        if not (0 <= pin.pdf_x <= width and 0 <= pin.pdf_y <= height):
            raise UserError("原稿の外にコメントがあります。原稿の版をご確認ください。")
        if not pin.selection:
            continue
        selection = pin.selection
        selection.validate_lines()
        oversized = False
        for x0, y0, x1, y1 in selection.rects:
            if not (all(math.isfinite(v) for v in (x0, y0, x1, y1))
                    and x0 < x1 and y0 < y1 and x0 < width and y0 < height and x1 > 0 and y1 > 0):
                raise UserError("選択範囲が原稿と一致しません。")
            # Keep the 2pt legacy tolerance, but check each edge as well.
            # A very distant box may touch the page by just one point.
            oversized |= (x1 - x0 > width + 2 or y1 - y0 > height + 2
                          or x0 < -2 or y0 < -2 or x1 > width + 2 or y1 > height + 2)
        # A pre-1.0.2 selection may be on the page yet offset by a whole
        # CropBox translation. Never infer a correction from the text alone.
        if pin.page in legacy_pages:
            page = recover_from[pin.page]
            pin.selection = PageText(page).corrected_units(page, selection, oversized=oversized)
            if pin.selection is not selection:
                repaired = True
                continue
        if oversized:
            if recover_from is None:
                raise UserError("選択範囲が原稿と一致しません。")
            text = PageText(recover_from[pin.page])
            ends = text.endpoints(selection, original_boxes=True)
            if ends is None:
                raise UserError("選択範囲が原稿と一致しません。")
            clipped = text.select(*ends)
            if clipped.text != selection.text or text.endpoints(clipped) != ends:
                raise UserError("選択範囲を特定できません。元の作業ファイルを保管してください。")
            pin.selection = clipped
            repaired = True
    return repaired


def _export_revision(path: Path, expected: WorkRevision | None,
                     overwrite: WorkRevision | None, prepared_for: WorkRevision | None) -> WorkRevision:
    """Verify one PDF target independently of the comments and rendering."""
    # Reusing typesetting must not authorize replacing a newly arrived
    # file. A new path, on the other hand, gets its own baseline.
    if prepared_for and prepared_for.matches_path(path):
        expected = prepared_for
    revision = expected or overwrite or WorkRevision.current(path)
    if expected or overwrite:
        revision.verify(path)
    if overwrite and overwrite != revision:
        raise SaveConflict("保存先が確認時から変更されました。")
    return revision


@dataclass(frozen=True)
class CheckedOutput:
    """Confirmation is valid only for this exact destination and its contents."""

    revision: WorkRevision
    count: int
    prepared: reportpdf.PreparedComments
    same_name: bool = False


@dataclass
class Project:
    # Keep one immutable snapshot. Moving or replacing the source PDF during
    # a review cannot change the pages underneath the saved coordinates.
    pdf: bytes
    record: ReviewRecord
    source_path: Path | None = None
    view: ViewState | None = None
    _revision: WorkRevision | None = field(init=False, default=None, repr=False, compare=False)
    work_path: Path | None = field(init=False, default=None, repr=False, compare=False)
    _opened_as: Path | None = field(init=False, default=None, repr=False, compare=False)
    recovered: bool = field(init=False, default=False, compare=False)
    _output: WorkOutput = field(init=False, default_factory=WorkOutput, repr=False, compare=False)

    # Only plain dimensions cross the GUI / save-worker boundary.
    _sizes: tuple[tuple[float, float], ...] = field(default=(), init=False, repr=False, compare=False)
    repaired: bool = field(default=False, init=False, compare=False)
    _unit_pages: frozenset[int] = field(default_factory=frozenset, init=False, repr=False, compare=False)
    legacy_units: bool = field(default=False, repr=False, compare=False)

    @classmethod
    def from_pdf(cls, path: Path) -> Project:
        check_source_name(path.name)
        record = ReviewRecord(path.stem, path.stem, path.name, path.stat().st_mtime)
        return cls(path.read_bytes(), record, path)

    @classmethod
    def load(cls, path: Path) -> Project:
        # Never extract user-provided paths. This format deliberately only
        # stores uncompressed members, so an archive cannot expand on read.
        opened_as, path = path, destination_path(path)
        with path.open("rb") as stream, ZipFile(stream) as archive:
            for name in ("review.json", "original.pdf"):
                if archive.namelist().count(name) != 1:
                    raise UserError("作業ファイルに必要なデータの欠落または重複があります。元のファイルを保管してください。")
                info = archive.getinfo(name)
                if info.compress_type != ZIP_STORED or info.file_size != info.compress_size:
                    raise UserError("作業ファイルの保存形式が異なります。")
            data = load_json(archive.read("review.json"))
            if type(data.get("version")) is not int or data["version"] != FORMAT_VERSION:
                raise UserError("このバージョンの作業ファイルには対応していません。")
            if not isinstance(data.get("display_points", False), bool):
                raise UserError("作業ファイルの座標単位が不正です。")
            record = decode_record(data.get("record"), created_at=data.get("comment_created_at"),
                                   styles=data.get("comment_styles"))
            check_source_name(record.pdf_relpath)
            project = cls(archive.read("original.pdf"), record, view=ViewState.decode(data.get("view")))
            project.legacy_units = data.get("display_points") is not True
            project._revision = WorkRevision.loaded(path, stream)
            project.work_path, project._opened_as = path, opened_as
            return project

    @property
    def page_sizes(self) -> tuple[tuple[float, float], ...]:
        """Displayed dimensions of the immutable PDF, populated by open_document."""
        return self._sizes

    def open_document(self):
        doc = pdfview.open_pdf(self.pdf)
        try:
            if doc.needs_pass:
                raise UserError("パスワード付きのPDFは開けません。パスワードのない原稿を選んでください。")
            if not doc.is_pdf or not len(doc):
                raise UserError("1ページ以上のPDFを指定してください。")
            dimensions = []
            unit_pages = set()
            for page in doc:
                if user_unit(page) != 1 and page.rotation:
                    unit_pages.add(page.number)
                rect = page.rect
                dimensions.append((rect.width, rect.height))
            sizes = tuple(dimensions)
            self._unit_pages = frozenset(unit_pages)
            self.repaired |= _check_annotations(
                sizes, self.record, recover_from=doc,
                legacy_pages=self._unit_pages if self.legacy_units else frozenset())
            self.legacy_units = False
            self._sizes = sizes
        except Exception:
            doc.close()
            raise
        return doc

    def _validate_unopened(self) -> None:
        # GUI documents already have dimensions. A background library caller
        # can also save/publish an unopened legacy project safely.
        if threading.current_thread() is threading.main_thread():
            with self.open_document():
                return
        verified = pdfworker.run(_validate_project, self.pdf, self.record, self.legacy_units)
        self._sizes, self._unit_pages, self.legacy_units = verified.sizes, verified.unit_pages, False
        if verified.repaired:
            self.record.comments[:] = verified.record.comments
            self.repaired = True

    def validate_draft(self, doc, draft, *, legacy_units=False) -> None:
        self.repaired |= _check_annotations(
            self._sizes, replace(self.record, comments=[draft]), recover_from=doc,
            legacy_pages=self._unit_pages if legacy_units else frozenset())

    def save_baseline(self, path: Path) -> WorkRevision | None:
        if self.recovered:
            # Recovery snapshots, including older ones, carry no trusted
            # destination revision. Only a first save to a fresh path is safe.
            return WorkRevision.unused(path)
        if self._revision and self._revision.matches_path(path):
            if self.repaired:
                raise SaveConflict("選択範囲を補正したため元の作業ファイルを保護しました。")
            return self._revision
        return None

    def save(self, path: Path, *, expected: WorkRevision | None = None) -> None:
        requested, path = path, destination_path(path)
        if requested == self._opened_as and path != self.work_path:
            raise SaveConflict("作業ファイルの短縮名が変更されました。")
        if path.suffix.lower() != EXTENSION:
            raise UserError(f"途中保存の拡張子は {EXTENSION} を指定してください。")
        check_source_name(self.record.pdf_relpath)
        if self.source_path and same_destination(self.source_path, path):
            raise UserError("原稿の上書きを防ぐため、別の保存先を指定してください。")
        # Direct API callers may not have opened a viewer. Validate the same
        # immutable PDF once; never share the viewer's fitz document.
        if not self._sizes:
            # Capture a new target before validation. Opening a legacy file
            # may also require protecting its original via save_baseline.
            expected = expected or self.save_baseline(path) or WorkRevision.current(path)
            self._validate_unopened()
        data = {"version": FORMAT_VERSION, **encode_record(self.record)}
        validated = decode_record(data["record"], created_at=data.get("comment_created_at"),
                                  styles=data.get("comment_styles"))
        _check_annotations(self._sizes, validated)
        baseline = self.save_baseline(path) or expected or WorkRevision.current(path)
        if self._unit_pages:
            # Optional v1 hint. A new selection may legitimately be ambiguous
            # (duplicated text layers) and should not undergo legacy repair.
            data["display_points"] = True
        # v0.1.0–v0.1.2 only consume version and record. Keep both unchanged.
        if self.view is not None:
            data["view"] = asdict(self.view)

        def write_zip(stream):
            with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
                archive.writestr("review.json", json.dumps(data, ensure_ascii=False))
                archive.writestr("original.pdf", self.pdf)

        # Commit the new baseline only after the atomic replacement succeeded.
        self._revision = self._output.write(path, baseline, write_zip)
        if path != self.work_path or requested != path:
            self._opened_as = requested
        self.work_path = path
        self.repaired = self.recovered = False

    def publish(
        self, path: Path, *, two_up: bool = True,
        approved: reportpdf.PreparedComments | None = None,
        expected: WorkRevision | None = None,
        overwrite: WorkRevision | None = None,
        progress: reportpdf.ProgressCallback | None = None,
    ) -> reportpdf.PreparedComments | CheckedOutput | None:
        """Return problems for a decision before creating or replacing any PDF."""
        checkpoint()
        path = destination_path(path)
        if path.suffix.lower() != ".pdf":
            raise UserError("発行先には拡張子 .pdf を指定してください。")
        # After a portable file has moved, the original absolute path may
        # be unknown. Protect identical originals regardless of their name.
        if ((self.source_path and same_destination(self.source_path, path))
                or (path.exists() and path.stat().st_size == len(self.pdf)
                    and path.read_bytes() == self.pdf)):
            raise UserError("原稿の上書きを防ぐため、別の保存先を指定してください。")
        revision = _export_revision(path, expected, overwrite,
                                    approved.destination if approved else None)
        # Non-GUI callers may publish a loaded work file before opening a
        # viewer. Perform the same legacy range verification in that case.
        if not self._sizes:
            self._validate_unopened()
        else:
            _check_annotations(self._sizes, self.record)
        # A prior typesetting or overwrite decision cannot authorize new
        # text. Keep the file revision checks above independent of this one.
        state = approved.state if approved is not None else pdfcompose.comment_state(self.record)
        if approved is not None:
            pdfcompose.verify_comments(self.record, state)
        # The child sees the existing output only to read check marks. It
        # writes exclusively to our staging file and never authorizes a save.
        with _staging_file(path) as temporary:
            result = pdfworker.run(
                _render_export, self.record, self.pdf, temporary, two_up, approved, revision,
                path if overwrite is None and revision.digest is not None else None,
                progress=progress)
            # The worker may hold a detached copy. Recheck the live record
            # before offering a decision or replacing any existing output.
            pdfcompose.verify_comments(self.record, state)
            if result is not None:
                return result
            checkpoint()
            _replace_checked(temporary, path, revision, current_export.get())
        return None


@dataclass
class ValidatedRecord:
    """Validation results only. The caller retains the original PDF bytes."""
    record: ReviewRecord
    sizes: tuple[tuple[float, float], ...]
    unit_pages: frozenset[int]
    repaired: bool


def _validate_project(pdf: bytes, record: ReviewRecord, legacy: bool) -> ValidatedRecord:
    project = Project(pdf, record, legacy_units=legacy)
    with project.open_document():
        return ValidatedRecord(project.record, project._sizes, project._unit_pages, project.repaired)


def _render_export(record: ReviewRecord, pdf: bytes, temporary: Path, two_up: bool,
                   approved: reportpdf.PreparedComments | None, revision: WorkRevision,
                   existing: Path | None, *, progress: reportpdf.ProgressCallback | None = None
                   ) -> reportpdf.PreparedComments | CheckedOutput | None:
    prepared = approved if approved is not None else reportpdf.prepare_comments(record, progress)
    checkpoint()
    if approved is None and prepared.issues:
        prepared.destination = revision
        return prepared
    if existing is not None:
        if progress:
            progress(reportpdf.ExportProgress("保存先のチェックを確認中…"))
        count = pdfchecks.checked_count(existing)
        # A portable .rps cannot identify a revised manuscript by absolute
        # path. An existing file with the original name merits its own warning.
        # Combine both risks so one choice is bound to this exact revision.
        same_name = existing.name.casefold() == record.pdf_relpath.casefold()
        if count or same_name:
            return CheckedOutput(revision, count, prepared, same_name)
    checkpoint()
    reportpdf.generate_comment_pdf(
        record, pdf, str(temporary), title=f"添削コメント　{record.target_name}",
        two_up=two_up, prepared=prepared, progress=progress)
    return None
