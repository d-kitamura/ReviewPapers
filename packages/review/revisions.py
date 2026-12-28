"""Detect changes to work files and outgoing PDFs without locking during editing."""

from __future__ import annotations

from contextlib import contextmanager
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


class SaveTargets:
    """One UI operation, including retries and repeated 'save as' choices.

    The worker captures each target on first use. An absent file is a real
    baseline. A failed read, in contrast, must lead back to the picker.
    """

    def __init__(self):
        self._seen: list[WorkRevision] = []

    def baseline(self, path: Path) -> WorkRevision:
        for previous in self._seen:
            if previous.matches_path(path):
                return previous
        revision = WorkRevision.current(path)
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
