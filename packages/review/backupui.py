"""Tk scheduling and recovery choices for one window. All file writes stay in recovery."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

from packages.review import recovery


class BackupController:
    def __init__(self, root: tk.Tk, folder: Path | None, *,
                 on_tick: Callable[[], None], on_status: Callable[[], None]):
        self.root = root
        self.folder = folder
        self.on_tick = on_tick
        self.on_status = on_status
        minutes = recovery.minutes(folder) if folder else recovery.DEFAULT_MINUTES
        self.interval = tk.IntVar(root, value=minutes)
        self.writer: recovery.BackupWriter | None = None
        self.timer: str | None = None
        self.poll: str | None = None
        self.failed = False
        self.cleanup_failed = False
        self._removing = False

    def start(self, recovered: recovery.Session | None) -> None:
        if self.folder:
            self.writer = recovery.BackupWriter(self.folder, recovered)
            self.schedule()

    def settings(self, parent: tk.Widget) -> ttk.Menubutton:
        button = ttk.Menubutton(parent)
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu, text=f"自動バックアップ　{self.interval.get()}分")

        def select() -> None:
            value = self.interval.get()
            button.configure(text=f"自動バックアップ　{value}分")
            if self.folder:
                try:
                    recovery.set_minutes(self.folder, value)
                except OSError as exc:
                    messagebox.showwarning("自動バックアップ", f"今回のみ設定を変更します。\n{exc}",
                                           parent=self.root)
            self.schedule()

        for minutes in recovery.INTERVALS:
            menu.add_radiobutton(label=f"{minutes}分ごと", variable=self.interval,
                                 value=minutes, command=select)
        return button

    def choose(self) -> recovery.Session | None:
        """Transfer a held lock only for the backup the user accepted."""
        if not self.folder:
            return None
        try:
            paths = recovery.candidates(self.folder)
        except OSError as exc:
            messagebox.showwarning("バックアップを確認できません", str(exc), parent=self.root)
            return
        for path in paths:
            session = recovery.Session(path)
            try:
                session.acquire()
            except (OSError, ValueError):
                continue  # Another instance is still using this manuscript.
            keep_lock = False
            try:
                latest = session.latest()
                if latest is None:
                    continue
                stamp = datetime.fromtimestamp(latest.stat().st_mtime)
                hint = "書き込み中に中断されました。復元できる最新の記録を確認します。\n" if latest != session.state else ""
                choice = messagebox.askyesnocancel(
                    "自動バックアップから復元",
                    f"{session.title()}　{stamp:%Y/%m/%d %H:%M}\n{hint}前回の添削を復元しますか？\n\n"
                    "はい　原稿とコメント、入力中の下書きを開く\n"
                    "いいえ　このバックアップを破棄する\n"
                    "キャンセル　次回起動時まで保留する", parent=self.root)
                if choice is False:
                    if messagebox.askyesno("バックアップの破棄", "このバックアップを削除しますか？",
                                           parent=self.root, default="no"):
                        session.discard()
                    continue
                if choice is None:
                    continue
                keep_lock = True
            except (OSError, ValueError) as exc:
                messagebox.showwarning("バックアップを確認できません", str(exc), parent=self.root)
                continue
            finally:
                if not keep_lock:
                    session.release()
            return session
        return None

    def schedule(self) -> None:
        if self.writer is None:
            return
        if self.timer:
            self.root.after_cancel(self.timer)
        self.timer = self.root.after(self.interval.get() * 60_000, self.tick)

    def tick(self) -> None:
        self.timer = None
        self.schedule()
        self.on_tick()

    def submit(self, snapshot: recovery.Snapshot | None) -> None:
        if self.writer is None:
            return
        if not self.writer.submit(snapshot):
            return
        self._removing = snapshot is None
        if not self.poll:
            self.poll = self.root.after(120, self._check)

    def _check(self) -> None:
        future = self.writer.pending
        if not future.done():
            self.poll = self.root.after(120, self._check)
            return
        self.poll = None
        self.failed = future.exception() is not None
        self.cleanup_failed = self.failed and self._removing
        self.on_status()

    def close(self) -> None:
        for token in (self.timer, self.poll):
            if token:
                self.root.after_cancel(token)
        self.timer = self.poll = None
        if self.writer:
            try:
                self.writer.close()
            except OSError as exc:
                messagebox.showwarning("自動バックアップを削除できません", str(exc), parent=self.root)
            self.writer = None
