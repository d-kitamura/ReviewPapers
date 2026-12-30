"""Detect changes to work files and outgoing PDFs without locking during editing."""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import BinaryIO


class SaveConflict(Exception):
    """The destination is no longer the revision this window opened."""


def _key(path: Path) -> str:
    # realpath expands 8.3 components (including existing parents of a new
    # file). Windows keeps an explicit extended prefix even after resolving.
    name = os.path.normcase(os.path.realpath(path))
    if os.name == "nt" and name.startswith("\\\\?\\"):
        if name.startswith("\\\\?\\unc\\"):
            return "\\\\" + name[8:]
        if name[5:7] == ":\\":
            return name[4:]
    return name


def destination_path(path: Path) -> Path:
    """Expand Windows short names before opening, comparing *and* replacing.

    Resolving a symlink target here would change which directory entry a
    replace operates on. GetLongPathName only expands the spelling.
    """
    if os.name != "nt" or "~" not in str(path):
        return path
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    for candidate in (path, *path.parents):
        count = ctypes.windll.kernel32.GetLongPathNameW(str(candidate), buf, len(buf))
        if 0 < count < len(buf):
            return Path(buf.value) / path.relative_to(candidate)
        # A missing suffix can be saved after a retry (e.g. when a folder
        # becomes available). Never accept an unexpanded, existing alias.
        try:
            candidate.lstat()
        except FileNotFoundError:
            continue
        break
    raise OSError("保存先の正式なファイル名を確認できません。")


def same_destination(first: Path, second: Path) -> bool:
    """Keep aliases, including hard links, inside the same approval boundary."""
    if _key(first) == _key(second):
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        return False


def _digest(stream: BinaryIO) -> bytes:
    stream.seek(0)
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.digest()


@dataclass(frozen=True)
class WorkRevision:
    name: str
    digest: bytes | None

    @classmethod
    def unused(cls, path: Path) -> WorkRevision:
        if _stamp(path) is not None:
            raise SaveConflict("復元した作業は、最初に未使用の名前で保存してください。")
        return cls(_key(path), None)

    @classmethod
    def loaded(cls, path: Path, stream: BinaryIO) -> WorkRevision:
        # Hash the handle used by ZipFile, not a second open of the same path.
        return cls(_key(path), _digest(stream))

    @classmethod
    def current(cls, path: Path) -> WorkRevision:
        try:
            with path.open("rb") as stream:
                return cls.loaded(path, stream)
        except FileNotFoundError:
            return cls(_key(path), None)

    def matches_path(self, path: Path) -> bool:
        if self.name == _key(path):
            return True
        try:
            return Path(self.name).samefile(path)
        except FileNotFoundError:
            return False

    def verify(self, path: Path) -> None:
        if not self.matches_path(path) or self.digest != self.current(path).digest:
            raise SaveConflict(f"{path.name} は変更または移動されました。")


def commit_output(temporary: Path, path: Path, expected: WorkRevision) -> None:
    """New destinations stay create-only even after the final verification."""
    if expected.digest is not None:
        os.replace(temporary, path)
        return
    try:
        if os.name == "nt":
            os.rename(temporary, path)  # Windows refuses an existing entry.
        else:
            os.link(temporary, path)
            with suppress(OSError):
                temporary.unlink()
    except FileExistsError as exc:
        raise SaveConflict(f"{path.name} は保存先の選択後に作成されました。") from exc


def _stamp(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class SaveTargets:
    """One UI operation, including retries and repeated 'save as' choices.

    Snapshot metadata when the picker returns. Reading file contents stays
    on the worker. Reselecting a path must not reset the first observation.
    """

    def __init__(self):
        self._seen: list[WorkRevision] = []
        self._selected: dict[Path, tuple[int, ...] | None] = {}

    def select(self, path: Path) -> Path:
        path = destination_path(path)
        if path not in self._selected:
            self._selected[path] = _stamp(path)
        return path

    def baseline(self, path: Path) -> WorkRevision:
        for previous in self._seen:
            if previous.matches_path(path):
                return previous
        stamp = self._selected[path]
        if _stamp(path) != stamp:
            raise SaveConflict(f"{path.name} は保存先の選択後に変更されました。")
        revision = WorkRevision.current(path)
        if _stamp(path) != stamp or (revision.digest is None) != (stamp is None):
            raise SaveConflict(f"{path.name} は確認中に変更されました。")
        self._seen.append(revision)
        return revision


@contextmanager
def save_guard(path: Path):
    """Serialize the final compare and replace across local ReviewPapers windows.

    A stable, empty lock file outside the manuscript folder survives crashes.
    The OS releases the lock on close. Never unlink a lock while another window
    may already have opened it. This is not a distributed sync service lock.
    """
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    folder = (Path(base) if base else Path.home() / ".cache") / "ReviewPapers" / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(os.fsencode(_key(path))).hexdigest()
    with (folder / (name + ".lock")).open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SaveConflict(f"{path.name} は別の画面で保存中です。") from exc
        yield
