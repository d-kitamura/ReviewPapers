"""Private crash recovery, independent of the portable .rps format."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from packages.review import pdfworker
from packages.review.errors import UserError
from packages.review.project import Project, _atomic_output, check_source_name
from packages.review.record import CommentPin, ReviewRecord, decode_record, encode_record, load_json
from packages.review.viewstate import ViewState

INTERVALS = (1, 3, 5, 10, 15)
DEFAULT_MINUTES = 3


def local_folder() -> Path:
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "ReviewPapers" / "recovery"


def dark_mode(folder: Path | None) -> bool:
    """Local preference only. Never include display settings in a work file."""
    if folder is None:
        return False
    try:
        return (folder / "appearance.txt").read_bytes() == b"dark"
    except OSError:
        return False


def set_dark_mode(folder: Path, dark: bool) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _atomic_output(folder / "appearance.txt") as tmp:
        tmp.write_bytes(b"dark" if dark else b"light")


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
        raise UserError("自動バックアップ間隔が不正です。")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _atomic_output(folder / "interval.txt") as tmp:
        tmp.write_text(str(value), encoding="ascii")


@dataclass
class Snapshot:
    project: Project
    draft: CommentPin | None

    @classmethod
    def capture(cls, project: Project, view: ViewState | None, draft: CommentPin | None):
        # Share only immutable PDF bytes and the frozen view with the worker.
        copy = Project(project.pdf, deepcopy(project.record), view=view)
        copy.repaired = project.repaired
        return cls(copy, deepcopy(draft))


def _linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


# Recognize the former NamedTemporaryFile default as well as our reserved
# prefix. Never glob arbitrary JSON/PDF files or traverse a linked directory.
_STAGED = re.compile(r"(?:rp_pending_|tmp)[a-z0-9_]{8}\.(?:json|pdf)")


def _is_type(path: Path, check) -> bool:
    # Path.is_file/is_dir can hide permission errors, making an inaccessible
    # checkpoint look like an empty directory eligible for cleanup.
    try:
        return check(path.stat(follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def _temporary(path: Path) -> list[Path]:
    return [p for p in path.iterdir()
            if _STAGED.fullmatch(p.name) and not _linked(p) and _is_type(p, stat.S_ISREG)]


def _states(path: Path) -> list[Path]:
    # Staging starts only after the original PDF is committed. Once a
    # session is discarded, unrelated tmp*.json files must stay invisible.
    original = path / "original.pdf"
    states = ([p for p in _temporary(path) if p.suffix == ".json"]
              if not _linked(original) and _is_type(original, stat.S_ISREG) else [])
    committed = path / "review.json"
    if not _linked(committed) and _is_type(committed, stat.S_ISREG):
        states.append(committed)
    return sorted(states, key=lambda p: (p.stat().st_mtime_ns, p != committed), reverse=True)


def candidates(folder: Path) -> list[Path]:
    """Discovery is advisory. Always recheck after claiming the OS lock."""
    found = []
    if _is_type(folder, stat.S_ISDIR) and not _linked(folder):
        for path in folder.iterdir():
            if not re.fullmatch("[0-9a-f]{32}", path.name) or _linked(path) or not _is_type(path, stat.S_ISDIR):
                continue
            try:
                states = _states(path)
                if states:
                    found.append((states[0].stat().st_mtime_ns, path))
                elif not _linked(path / "active.lock") and (path / "active.lock").is_file():
                    # A stop during initial PDF staging or after removal of
                    # the last JSON leaves no edits. Recheck under the lock.
                    session = Session(path)
                    try:
                        session.acquire()
                        if not _states(path):
                            session.discard()
                    except (OSError, UserError):
                        pass  # In use, linked, or temporarily unavailable.
                    finally:
                        session.release()
            except FileNotFoundError:
                continue  # Another window completed its save during discovery.
    return [path for _, path in sorted(found, reverse=True)]


class SessionBusy(BlockingIOError):
    """A different window already holds this particular byte lock."""


def _lock_session(handle) -> None:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt
        # msvcrt.locking collapses a collision and access denial into EACCES.
        # Lock the same first byte as older releases, retaining the OS reason.
        lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFile
        lock.argtypes = (wintypes.HANDLE,) + (wintypes.DWORD,) * 4
        lock.restype = wintypes.BOOL
        if not lock(msvcrt.get_osfhandle(handle.fileno()), 0, 0, 1, 0):
            code = ctypes.get_last_error()
            if code == 33:  # ERROR_LOCK_VIOLATION
                raise SessionBusy()
            raise ctypes.WinError(code)
    else:
        import fcntl
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SessionBusy() from exc


class Session:
    """One recovery directory per window. OS locks survive minimization, not a crash."""

    def __init__(self, path: Path):
        self.path = path
        self.state = path / "review.json"
        self.original = path / "original.pdf"
        self.lock = None
        self.fell_back = False
        self._pdf: bytes | None = None
        self._digest: str | None = None

    def _identify(self, pdf: bytes) -> str:
        # Each new checkpoint identifies the immutable in-memory manuscript.
        # Restore independently hashes the bytes read back from disk.
        if self._pdf is not pdf or self._digest is None:
            self._digest = hashlib.sha256(pdf).hexdigest()
            self._pdf = pdf
        return self._digest

    def acquire(self) -> None:
        if self.lock is not None:
            return
        if any(_linked(p) for p in (self.path, self.path / "active.lock", self.state, self.original)):
            raise UserError("復元用フォルダーがリンクになっています。")
        handle = (self.path / "active.lock").open("a+b")
        try:
            _lock_session(handle)
        except Exception:
            handle.close()
            raise
        self.lock = handle

    def release(self) -> None:
        if self.lock:
            self.lock.close()
            self.lock = None

    def _clear_staging(self) -> None:
        for tmp in _temporary(self.path):
            if tmp.name.startswith("tmp"):
                # Older releases used a generic prefix. Only unlink a
                # recognizable record, never an unidentified lookalike.
                if tmp.suffix != ".json":
                    continue
                try:
                    data = load_json(tmp.read_bytes())
                    if data.get("version") != 1 or "draft" not in data:
                        continue
                    decode_record(data.get("record"))
                except (ValueError, RecursionError):
                    continue
            tmp.unlink(missing_ok=True)

    def discard(self) -> None:
        if self.lock is None:
            return
        # Remove staged records before the committed one. A stop at any
        # boundary must not resurrect an older draft or strand the lock.
        self._clear_staging()
        self.state.unlink(missing_ok=True)
        self.original.unlink(missing_ok=True)
        self.release()
        (self.path / "active.lock").unlink(missing_ok=True)
        try:
            self.path.rmdir()
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY and getattr(exc, "winerror", None) != 145:
                raise  # Unrecognized files remain untouched.

    def write(self, snapshot: Snapshot) -> None:
        if self.lock is None:
            self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.acquire()
        project = snapshot.project
        if not self.original.exists():
            with _atomic_output(self.original, prefix="rp_pending_") as tmp:
                tmp.write_bytes(project.pdf)
        # An edited draft gets its date from the committed pin with the
        # same ID. A new draft has no creation time until the user adds it.
        draft = asdict(snapshot.draft) if snapshot.draft else None
        if draft is not None:
            draft.pop("created_at")
            draft.pop("formatted")
        # This version belongs only to private recovery, not portable .rps.
        data = {"version": 2, "pdf_sha256": self._identify(project.pdf),
                **encode_record(project.record), "display_points": True,
                "view": asdict(project.view) if project.view else None, "draft": draft}
        if snapshot.draft and snapshot.draft.formatted:
            data["draft_formatted"] = True
        if project.repaired:
            data["repaired"] = True
        with _atomic_output(self.state, prefix="rp_pending_") as tmp:
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._clear_staging()

    def latest(self) -> Path | None:
        if self.lock is None:
            return None
        return next(iter(_states(self.path)), None)

    def title(self) -> str:
        for state in _states(self.path) if self.lock else ():
            try:
                name = load_json(state.read_bytes())["record"]["pdf_relpath"]
                return Path(name).name[:96]
            except (ValueError, TypeError, KeyError, RecursionError):
                continue
        return "原稿名不明"

    def read(self) -> Snapshot:
        if self.lock is None or _linked(self.original) or _linked(self.state):
            raise UserError("復元用ファイルを確認できません。")
        # Keep the committed file unchanged until the next successful write.
        # Validate against the actual PDF before preferring a pending draft.
        pdf = self.original.read_bytes()
        digest = self._identify(pdf)
        records = []
        for index, path in enumerate(_states(self.path)):
            try:
                data = load_json(path.read_bytes())
            except (ValueError, RecursionError):
                continue
            if path != self.state and "draft" not in data:
                continue  # Not a checkpoint written by this application.
            # Check the entire set before using even a legacy draft. Unlike
            # an interrupted JSON write, a mismatched PDF affects every state.
            if (data.get("version") == 2 or "pdf_sha256" in data) and data.get("pdf_sha256") != digest:
                raise UserError("バックアップの原稿とコメントの対応を確認できません。"
                                "取り違えを防ぐため復元を中止し、原稿と記録を両方残しました。")
            records.append((index, data))
        for index, data in records:
            try:
                record, draft, repaired = pdfworker.run(self._decode, data, pdf)
                project = Project(pdf, record, view=ViewState.decode(data.get("view")))
                project.recovered = True
                project.repaired = repaired or data.get("repaired") is True
            except pdfworker.WorkerError:
                # Never silently roll back a draft on an infrastructure error.
                raise
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                continue
            self.fell_back = index > 0
            return Snapshot(project, draft)
        raise UserError("復元できる記録を確認できません。バックアップを残しました。")

    @staticmethod
    def _decode(data: dict, pdf: bytes) -> tuple[ReviewRecord, CommentPin | None, bool]:
        if (type(data.get("version")) is not int or data["version"] not in (1, 2)
                or type(data.get("display_points", False)) is not bool):
            raise UserError("このバージョンのバックアップには対応していません。")
        record = decode_record(data.get("record"), created_at=data.get("comment_created_at"),
                               styles=data.get("comment_styles"))
        check_source_name(record.pdf_relpath)
        legacy = data.get("display_points") is not True
        project = Project(pdf, record, legacy_units=legacy)
        draft = None
        with project.open_document() as doc:
            if data.get("draft") is not None:
                draft = decode_record(dict(data["record"], comments=[data["draft"]])).comments[0]
                if data.get("draft_formatted") is True:
                    draft.formatted = True
                project.validate_draft(doc, draft, legacy_units=legacy)
                existing = next((p for p in record.comments if p.id == draft.id), None)
                if existing:
                    draft.created_at = existing.created_at
                    if replace(draft, text=existing.text, color=existing.color, formatted=existing.formatted) != existing:
                        raise UserError("下書きと元のコメントの位置が一致しません。")
        # The parent already owns the original. Avoid a second transfer of
        # a potentially large manuscript after validation.
        return record, draft, project.repaired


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
