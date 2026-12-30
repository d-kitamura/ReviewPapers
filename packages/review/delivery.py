"""Controls for this session's export. Keep paths out of the saved review."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from tkinter import font, messagebox, ttk

from packages.review.messages import read_notice
from packages.review.reportpdf import ExportProgress


def open_output(pdf: Path, *, folder: bool) -> None:
    """Only open a local export chosen in the save dialog, never a PDF link."""
    target = pdf.parent if folder else pdf
    if folder:
        if not target.is_dir():
            raise FileNotFoundError(f"保存先のフォルダが見つかりません。\n{target}")
    elif target.suffix.lower() != ".pdf" or not target.is_file():
        raise FileNotFoundError(f"発行したPDFが見つかりません。\n{target}")
    if sys.platform == "win32":
        os.startfile(str(target))
    else:
        # Pass the path as a single argument, including spaces or shell characters.
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)])


class ExportStatus(ttk.Frame):
    """Keep progress and the two shortcuts in the same space as the usual hint."""

    def __init__(self, parent, scale: float, cancel):
        super().__init__(parent)
        self.pdf: Path | None = None
        self.columnconfigure(0, weight=1)
        self._event: ExportProgress | None = None
        self._font = font.Font(root=self, font=ttk.Style(self).lookup("Muted.TLabel", "font"))
        self.message = ttk.Label(self, width=1, anchor="w", font=self._font, style="Muted.TLabel")
        self.message.bind("<Configure>", self._fit_text)
        self.message.grid(row=0, column=0, sticky="ew")
        self.open_pdf = ttk.Button(self, text="PDFを開く", style="Small.TButton",
                                   command=lambda: self._open(False))
        self.open_folder = ttk.Button(self, text="保存先を開く", style="Small.TButton",
                                      command=lambda: self._open(True))
        self.open_pdf.grid(row=0, column=1, padx=4)
        self.open_folder.grid(row=0, column=2)
        self.cancel = ttk.Button(self, text="キャンセル", style="Small.TButton",
                                 command=cancel, cursor="hand2", width=10)
        self.cancel.grid(row=0, column=2)
        self.bar = ttk.Progressbar(self, length=round(64 * scale),
                                   style="Export.Horizontal.TProgressbar")
        self.bar.grid(row=0, column=1, sticky="ew", padx=5)
        self.clear()

    def _fit_text(self, _event=None) -> None:
        # Preserve the count before the stage name, and the completion status
        # before a long filename. Never let a clipped filename hide the buttons.
        available = self.message.winfo_width() - 4
        if self.pdf:
            text = f"発行しました　{self.pdf.name}"
            if self._font.measure(text) > available:
                text = "発行しました" if self._font.measure("発行しました") <= available else "発行済み"
        elif self._event:
            event = self._event
            text = event.label
            if event.total:
                count = f"{event.current} / {event.total}"
                text = f"{event.label}　{count}"
                if self._font.measure(text) > available:
                    text = f"{event.unit}　{count}"
                if self._font.measure(text) > available:
                    text = count
        else:
            text = ""
        self.message.configure(text=text)

    def _open(self, folder: bool) -> None:
        if self.pdf is None:
            return
        try:
            open_output(self.pdf, folder=folder)
        except OSError as exc:
            messagebox.showerror("保存先を開けません" if folder else "PDFを開けません",
                                 read_notice(exc).message, parent=self.winfo_toplevel())

    def clear(self) -> None:
        self.pdf = None
        self._event = None
        self.bar.stop()
        self.bar.grid_remove()
        self.cancel.grid_remove()
        self.cancel.state(["!disabled"])
        self.open_pdf.grid_remove()
        self.open_folder.grid_remove()
        self.message.configure(text="")

    def progress(self, event: ExportProgress) -> None:
        self._event = event
        self.bar.stop()
        if event.total:
            self.bar.configure(mode="determinate", maximum=event.total, value=event.current)
        else:
            self.bar.configure(mode="indeterminate", maximum=100)
            self.bar.start(24)
        self.bar.grid()
        self.cancel.grid()
        self._fit_text()

    def cancelling(self) -> None:
        self.cancel.state(["disabled"])
        self.progress(ExportProgress("キャンセル中…"))

    def finished(self, path: Path) -> None:
        self.clear()
        self.pdf = path
        self.open_pdf.grid()
        self.open_folder.grid()
        self._fit_text()
