"""A portable review consists of the exact PDF being viewed and editable notes."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from packages.review import pdfchecks, pdfview, reportpdf
from packages.review.cancellation import ExportControl, checkpoint, current_export
from packages.review.record import ReviewRecord, decode_record
from packages.review.viewstate import ViewState
from packages.review.revisions import WorkRevision, save_guard

EXTENSION = ".rps"
FORMAT_VERSION = 1


@contextmanager
def _atomic_output(path: Path, *, expected: WorkRevision | None = None,
                   export: ExportControl | None = None):
    """Keep a previous save intact even if generation or replacement fails."""
    with NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
        if expected is None:
            os.replace(temporary, path)
        else:
            with save_guard(path):
                expected.verify(path)
                if export is not None:
                    export.begin_commit()
                os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _check_annotations(doc, record: ReviewRecord) -> None:
    """Reject invalid coordinates before creating Canvas images or PDF links."""
    seen = set()
    for pin in record.comments:
        if (not isinstance(pin.id, str) or not pin.id or pin.id in seen
                or not isinstance(pin.text, str) or not isinstance(pin.page, int)
                or not 0 <= pin.page < len(doc)):
            raise ValueError("コメントの番号、本文またはページが不正です。")
        seen.add(pin.id)
        bounds = doc[pin.page].rect
        if not (0 <= pin.pdf_x <= bounds.width and 0 <= pin.pdf_y <= bounds.height):
            raise ValueError("原稿の外にコメントがあります。原稿の版をご確認ください。")
        if pin.selection:
            if not isinstance(pin.selection.text, str):
                raise ValueError("選択した文字列が不正です。")
            for x0, y0, x1, y1 in pin.selection.rects:
                if not (all(math.isfinite(v) for v in (x0, y0, x1, y1))
                        and 0 < x1 - x0 <= bounds.width + 2
                        and 0 < y1 - y0 <= bounds.height + 2
                        and x0 < bounds.width and y0 < bounds.height and x1 > 0 and y1 > 0):
                    raise ValueError("選択範囲が原稿と一致しません。")


@dataclass(frozen=True)
class CheckedOutput:
    """Confirmation is valid only for this exact destination and its contents."""

    revision: WorkRevision
    count: int
    prepared: reportpdf.PreparedComments


@dataclass
class Project:
    # Keep one immutable snapshot. Moving or replacing the source PDF during
    # a review cannot change the pages underneath the saved coordinates.
    pdf: bytes
    record: ReviewRecord
    source_path: Path | None = None
    view: ViewState | None = None
    _revision: WorkRevision | None = field(init=False, default=None, repr=False, compare=False)

    @classmethod
    def from_pdf(cls, path: Path, legacy: ReviewRecord | None = None) -> Project:
        record = legacy or ReviewRecord(path.stem, path.stem, path.name, path.stat().st_mtime)
        record.pdf_relpath = path.name
        return cls(path.read_bytes(), record, path)

    @classmethod
    def load(cls, path: Path) -> Project:
        # Never extract user-provided paths. This format deliberately only
        # stores uncompressed members, so an archive cannot expand on read.
        with path.open("rb") as stream, ZipFile(stream) as archive:
            for name in ("review.json", "original.pdf"):
                info = archive.getinfo(name)
                if info.compress_type != ZIP_STORED or info.file_size != info.compress_size:
                    raise ValueError("作業ファイルの保存形式が異なります。")
            data = json.loads(archive.read("review.json"))
            if data.get("version") != FORMAT_VERSION:
                raise ValueError("このバージョンの作業ファイルには対応していません。")
            record = decode_record(data["record"])
            name = record.pdf_relpath
            if Path(name).name != name or Path(name).suffix.lower() != ".pdf":
                raise ValueError("原稿名が不正です。")
            project = cls(archive.read("original.pdf"), record, view=ViewState.decode(data.get("view")))
            project._revision = WorkRevision.loaded(path, stream)
            return project

    def open_document(self):
        doc = pdfview.open_pdf(self.pdf)
        try:
            if doc.needs_pass:
                raise ValueError("パスワード付きのPDFは開けません。パスワードのない原稿を選んでください。")
            if not doc.is_pdf or not len(doc):
                raise ValueError("1ページ以上のPDFを指定してください。")
            _check_annotations(doc, self.record)
        except Exception:
            doc.close()
            raise
        return doc

    def save(self, path: Path) -> None:
        if path.suffix.lower() != EXTENSION:
            raise ValueError(f"途中保存の拡張子は {EXTENSION} を指定してください。")
        data = {"version": FORMAT_VERSION, "record": asdict(self.record)}
        # v0.1.0–v0.1.2 only consume version and record. Keep both unchanged.
        if self.view is not None:
            data["view"] = asdict(self.view)
        # Save As may explicitly replace another file after the native prompt.
        # Choosing this same file again must never bypass conflict protection.
        expected = self._revision
        if expected is None or not expected.matches_path(path):
            expected = WorkRevision.current(path)
        with _atomic_output(path, expected=expected) as temporary:
            with ZipFile(temporary, "w", compression=ZIP_STORED) as archive:
                archive.writestr("review.json", json.dumps(data, ensure_ascii=False))
                archive.writestr("original.pdf", self.pdf)
            with temporary.open("rb") as stream:
                revision = WorkRevision.loaded(path, stream)
        # Commit the new baseline only after the atomic replacement succeeded.
        self._revision = revision

    def publish(
        self, path: Path, *, two_up: bool = True,
        approved: reportpdf.PreparedComments | None = None,
        overwrite: WorkRevision | None = None,
        progress: reportpdf.ProgressCallback | None = None,
    ) -> reportpdf.PreparedComments | CheckedOutput | None:
        """Return problems for a decision before creating or replacing any PDF."""
        checkpoint()
        if path.suffix.lower() != ".pdf":
            raise ValueError("発行先には拡張子 .pdf を指定してください。")
        # After a portable file has moved, the original absolute path may
        # be unknown. Protect identical originals regardless of their name.
        if ((self.source_path and path.resolve() == self.source_path.resolve())
                or (path.exists() and path.stat().st_size == len(self.pdf)
                    and path.read_bytes() == self.pdf)):
            raise ValueError("原稿の上書きを防ぐため、別の保存先を指定してください。")
        revision = overwrite if overwrite is not None else WorkRevision.current(path)
        if overwrite is not None:
            overwrite.verify(path)
        prepared = approved if approved is not None else reportpdf.prepare_comments(self.record, progress)
        checkpoint()
        if approved is None and prepared.issues:
            return prepared
        if overwrite is None and revision.digest is not None:
            if progress:
                progress(reportpdf.ExportProgress("保存先のチェックを確認中…"))
            count = pdfchecks.checked_count(path)
            if count:
                return CheckedOutput(revision, count, prepared)
        # A second viewer may have saved a tick while we were rendering.
        # Compare again under the same local lock used by .rps saves.
        checkpoint()
        with _atomic_output(path, expected=revision, export=current_export.get()) as temporary:
            reportpdf.generate_comment_pdf(
                self.record, self.pdf, str(temporary), title=f"添削コメント　{self.record.target_name}",
                two_up=two_up, prepared=prepared, progress=progress)
            checkpoint()
        return None
