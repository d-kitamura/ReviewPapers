"""Inline page selection without changing the viewport dimensions."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import ttk


class PagePicker(ttk.Frame):
    def __init__(self, parent, total: int, jump: Callable[[int], None]):
        super().__init__(parent)
        self.total = total
        self.jump = jump
        self.display = ttk.Button(self, text=f"1 / {total}", style="Small.TButton",
                                  width=max(8, 2 * len(str(total)) + 3), cursor="hand2",
                                  command=self.begin)
        self.display.pack()
        self.entry = ttk.Entry(self, justify="center", width=1, exportselection=False, style="Page.TEntry")
        self.entry.bind("<Return>", self._confirm)
        self.entry.bind("<KP_Enter>", self._confirm)
        self.entry.bind("<Escape>", self.cancel)
        self.entry.bind("<FocusOut>", self.cancel)
        self.entry.bind("<KeyPress>", lambda _: self.entry.state(["!invalid"]))
        self.entry.bind("<Control-a>", self._select_all)
        for key in ("<Control-z>", "<Control-y>", "<Control-Shift-Z>"):
            self.entry.bind(key, lambda _: "break")

    def _select_all(self, _event=None) -> str:
        self.entry.selection_range(0, "end")
        return "break"

    def begin(self) -> str:
        if not self.display.instate(["disabled"]):
            if not self.entry.winfo_manager():
                self.entry.delete(0, "end")
                self.entry.insert(0, self.display["text"].split("/")[0].strip())
                self.entry.place(x=0, y=0, relwidth=1, relheight=1)
            self.entry.focus_set()
            self._select_all()
        return "break"

    def cancel(self, event=None) -> str:
        self.entry.place_forget()
        self.entry.state(["!invalid"])
        if event is not None and event.keysym == "Escape":
            self.display.focus_set()
        return "break"

    def _confirm(self, _event) -> str:
        value = self.entry.get().strip()
        # int understands full-width decimal digits typed through a Japanese IME.
        if not (value.isdecimal() and len(value) <= 12 and 1 <= int(value) <= self.total):
            self.entry.state(["invalid"])
            self._select_all()
            self.entry.bell()
            return "break"
        self.cancel()
        self.jump(int(value) - 1)
        return "break"
