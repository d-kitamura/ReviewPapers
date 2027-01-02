"""Atomic writes for portable work files and small local preferences."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
import time
from typing import BinaryIO

from packages.review.revisions import SaveConflict, WorkRevision, commit_output, save_guard

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    _set_attributes.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    _set_attributes.restype = wintypes.BOOL


# Preferences are synchronous. Cap requested sleep at 100 ms in total.
_PREFERENCE_DELAYS = (.01, .02, .03, .04)
# Only the background save worker uses these longer waits.
_REPLACE_DELAYS = (.05, .10, .20, .40, .80)
_CLEANUP_DELAYS = (.05, .10, .20, .40)


def _retry(operation: Callable[[], None], delays: tuple[float, ...], *,
           retry: Callable[[], None] | None = None) -> None:
    for delay in delays:
        try:
            return operation()
        except OSError as exc:
            # Windows can report access denied (5) for an open destination,
            # and sharing/lock violations (32/33) for a busy source.
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
        time.sleep(delay)
        if retry is not None:
            operation = retry
    return operation()


def _hidden(path: Path, hide: bool) -> None:
    if os.name != "nt":
        return
    attributes = path.lstat().st_file_attributes
    if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and path.is_symlink():
        raise SaveConflict("保存用の一時ファイルが変更されました。")
    mask = stat.FILE_ATTRIBUTE_HIDDEN
    if bool(attributes & mask) == hide:
        return
    # NORMAL is valid only on its own. Leave other attributes intact.
    flags = attributes & ~stat.FILE_ATTRIBUTE_NORMAL
    flags = (flags | mask) if hide else (flags & ~mask)
    if not _set_attributes(str(path), flags or stat.FILE_ATTRIBUTE_NORMAL):
        raise ctypes.WinError(ctypes.get_last_error())


@dataclass(frozen=True)
class _Pending:
    path: Path
    info: os.stat_result
    digest: bytes | None = None

    def unchanged(self) -> bool:
        try:
            current = self.path.lstat()
        except FileNotFoundError:
            return False
        return (stat.S_ISREG(current.st_mode) and os.path.samestat(current, self.info)
                and current.st_size == self.info.st_size
                and current.st_mtime_ns == self.info.st_mtime_ns)

    def contents_match(self) -> bool:
        return self.digest is not None and WorkRevision.current(self.path).digest == self.digest

    def remove(self) -> None:
        if self.unchanged() and (self.digest is None or self.contents_match()):
            self.path.unlink(missing_ok=True)


def write_preference(path: Path, value: bytes) -> None:
    """Replace a small local setting without truncating its previous value."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Write through the original handle. Avoid reopening the file for
    # writing while Windows readers may already be inspecting it.
    handle = NamedTemporaryFile(dir=path.parent, prefix="rp_setting_", delete=False)
    temporary = Path(handle.name)
    identity = None
    try:
        with handle:
            identity = os.fstat(handle.fileno())
            handle.write(value)

        def commit() -> None:
            # Check again on each attempt, including after any delay.
            if not os.path.samestat(identity, temporary.lstat()):
                raise OSError("設定の一時ファイルが置き換えられました。")
            os.replace(temporary, path)

        _retry(commit, _PREFERENCE_DELAYS)
    except BaseException:
        # Never hide the original error or remove someone else's file.
        with suppress(OSError):
            if identity is not None and os.path.samestat(identity, temporary.lstat()):
                temporary.unlink()
        raise


class WorkOutput:
    """Track only this project's own locked leftovers, never scan a user folder."""

    def __init__(self):
        self._pending: list[_Pending] = []

    def _tidy(self) -> None:
        waiting = []
        for entry in self._pending:
            try:
                entry.remove()
            except OSError:
                waiting.append(entry)  # Another destination must remain available.
        self._pending = waiting

    def write(self, path: Path, expected: WorkRevision,
              write_zip: Callable[[BinaryIO], None]) -> WorkRevision:
        self._tidy()
        # Dropbox recognizes .~ names. Use the original w+b handle for the
        # entire ZIP: reopening a hidden file with "wb" fails on Windows.
        handle = NamedTemporaryFile(dir=path.parent, prefix=".~rp-", suffix=".tmp", delete=False)
        temporary = Path(handle.name)
        identity = stage = None
        try:
            with handle:
                identity = os.fstat(handle.fileno())
                with suppress(OSError):
                    _hidden(temporary, True)  # Some volumes lack hidden attributes.
                write_zip(handle)
                revision = WorkRevision.loaded(path, handle)
            stage = _Pending(temporary, temporary.lstat(), revision.digest)
            if not os.path.samestat(identity, stage.info):
                raise SaveConflict("保存用の一時ファイルが置き換えられました。")

            def commit() -> None:
                with save_guard(path):
                    if not stage.unchanged():
                        raise SaveConflict("保存用の一時ファイルが変更されました。")
                    expected.verify(path)
                    # Rename preserves attributes. Never commit a hidden .rps.
                    _hidden(temporary, False)
                    try:
                        commit_output(temporary, path, expected)
                    except OSError:
                        with suppress(OSError, SaveConflict):
                            if stage.unchanged():
                                _hidden(temporary, True)
                        raise

            def retry_commit() -> None:
                # A delayed commit must still refer to the ZIP we wrote.
                if not stage.unchanged() or not stage.contents_match():
                    raise SaveConflict("保存用の一時ファイルが変更されました。")
                commit()

            _retry(commit, _REPLACE_DELAYS, retry=retry_commit)
        except BaseException:
            # A failed cleanup must never mask the original failure/conflict.
            with suppress(OSError):
                entry = stage or _Pending(temporary, temporary.lstat())
                if identity and os.path.samestat(identity, entry.info):
                    try:
                        _retry(entry.remove, _CLEANUP_DELAYS)
                    except OSError:
                        if entry.digest is not None:
                            self._pending.append(entry)
            raise
        self._tidy()
        return revision
