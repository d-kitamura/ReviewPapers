"""Private crash recovery, independent of the portable .rps format."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from packages.review.project import Project, _atomic_output, check_source_name
from packages.review.record import CommentPin, decode_record
from packages.review.viewstate import ViewState

INTERVALS = (1, 3, 5, 10, 15)
DEFAULT_MINUTES = 3


def local_folder() -> Path:
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "ReviewPapers" / "recovery"


def minutes(folder: Path) -> int:
    try:
        value = int((folder / "interval.txt").read_text(encoding="ascii"))
        if value in INTERVALS:
            return value
    except (OSError, ValueError):
        pass
    return DEFAULT_MINUTES


def set_minutes(folder: Path, value: int) -> None:
    if value not in INTERVALS:
        raise ValueError("自動バックアップ間隔が不正です。")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _atomic_output(folder / "interval.txt") as tmp:
        tmp.write_text(str(value), encoding="ascii")


@dataclass
class Snapshot:
    project: Project
    draft: CommentPin | None

    @classmethod
    def capture(cls, project: Project, view: ViewState | None, draft: CommentPin | None):
        # Freeze only the editable fields on the Tk thread. The worker shares
        # immutable PDF bytes and selection geometry, never widgets or a fitz document.
        record = replace(project.record, comments=[replace(p) for p in project.record.comments])
        return cls(Project(project.pdf, record, view=view), replace(draft) if draft else None)


def _linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def candidates(folder: Path) -> list[Path]:
    """Return only app-created session names. Claim the lock before showing any."""
    found = []
    if folder.is_dir():
        for path in folder.iterdir():
            if re.fullmatch("[0-9a-f]{32}", path.name) and path.is_dir() and not _linked(path):
                try:
                    found.append(((path / "review.json").stat().st_mtime, path))
                except FileNotFoundError:
                    continue
    return [path for _, path in sorted(found, reverse=True)]


class Session:
    """One recovery directory per window. OS locks survive minimization, not a crash."""

    def __init__(self, path: Path):
        self.path = path
        self.state = path / "review.json"
        self.original = path / "original.pdf"
        self.lock = None

    def acquire(self) -> None:
        if self.lock is not None:
            return
        if _linked(self.path) or _linked(self.path / "active.lock"):
            raise ValueError("復元用フォルダーがリンクになっています。")
        handle = (self.path / "active.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            handle.close()
            raise
        self.lock = handle

    def release(self) -> None:
        if self.lock:
            self.lock.close()
            self.lock = None

    def discard(self) -> None:
        # Remove the commit marker first. Never recursively remove files
        # or follow paths from recovered JSON, including the manuscript name.
        if self.lock is None:
            return
        # On failure keep the lock until the next retry or shutdown.
        self.state.unlink(missing_ok=True)
        self.original.unlink(missing_ok=True)
        self.release()
        (self.path / "active.lock").unlink(missing_ok=True)
        self.path.rmdir()

    def write(self, snapshot: Snapshot) -> None:
        if self.lock is None:
            self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.acquire()
        project = snapshot.project
        if not self.original.exists():
            with _atomic_output(self.original) as tmp:
                tmp.write_bytes(project.pdf)
        data = {"version": 1, "record": asdict(project.record), "display_points": True,
                "view": asdict(project.view) if project.view else None,
                "draft": asdict(snapshot.draft) if snapshot.draft else None}
        with _atomic_output(self.state) as tmp:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def title(self) -> str:
        try:
            if not _linked(self.state):
                name = json.loads(self.state.read_bytes())["record"]["pdf_relpath"]
                return Path(name).name[:96]
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
        return "原稿名不明"

    def read(self) -> Snapshot:
        if self.lock is None or _linked(self.state) or _linked(self.original):
            raise ValueError("復元用ファイルを確認できません。")
        data = json.loads(self.state.read_bytes())
        if data["version"] != 1:
            raise ValueError("このバージョンのバックアップには対応していません。")
        record = decode_record(data["record"])
        check_source_name(record.pdf_relpath)
        legacy = data.get("display_points") is not True
        project = Project(self.original.read_bytes(), record, view=ViewState.decode(data.get("view")),
                          legacy_units=legacy)
        draft = None
        if data.get("draft") is not None:
            draft = decode_record(dict(data["record"], comments=[data["draft"]])).comments[0]
            with project.open_document() as doc:
                project.validate_draft(doc, draft, legacy_units=legacy)
            existing = next((p for p in record.comments if p.id == draft.id), None)
            if existing and replace(draft, text=existing.text, color=existing.color) != existing:
                raise ValueError("下書きと元のコメントの位置が一致しません。")
        return Snapshot(project, draft)


class BackupWriter:
    """Serialize checkpoints and removals so a slow write cannot resurrect a draft."""

    def __init__(self, folder: Path, session: Session | None = None):
        self.session = session or Session(folder / uuid4().hex)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recovery")
        self.pending: Future | None = None
        self._has_backup = session is not None

    def submit(self, snapshot: Snapshot | None) -> bool:
        # A recovered session already owns a backup even before the first
        # timer tick. Saving it immediately must also queue a deletion.
        if (snapshot is None and not self._has_backup
                and not (self.pending and self.pending.done() and self.pending.exception())):
            return False
        # Coalesce queued snapshots while the first (possibly large) PDF is writing.
        if self.pending is not None:
            self.pending.cancel()
        if snapshot is None:
            self.pending = self.pool.submit(self.session.discard)
        else:
            self.pending = self.pool.submit(self.session.write, snapshot)
        self._has_backup = snapshot is not None
        return True

    def close(self) -> None:
        self.pool.shutdown(wait=True, cancel_futures=True)
        try:
            self.session.discard()
        finally:
            self.session.release()
