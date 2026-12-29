"""One reusable non-modal comment list per manuscript."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import ttk

from packages.review import style
from packages.review.record import COLORS, CommentPin, sorted_pins


class CommentList:
    def __init__(self, root: tk.Tk, scale: float, *, can_edit: Callable[[], bool],
                 edit: Callable[[str], None], search: Callable[[], str]):
        self._needs_refresh = True
        self.can_edit = can_edit
        self.edit = edit
        self.window = window = tk.Toplevel(root)
        self.window.withdraw()
        window.transient(root)
        window.configure(bg=style.colors(window).panel)
        window.title("コメント一覧")
        window.geometry(f"{int(650 * scale)}x{int(480 * scale)}")
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        ttk.Label(window, text="コメント一覧（ダブルクリックで編集）",
                  style="Heading.TLabel").pack(anchor="w", padx=8, pady=(8, 0))
        frame = ttk.Frame(window, padding=8)
        frame.pack(fill="both", expand=True)
        columns = ("no", "page", "color", "text")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", height=15)
        self.tree.heading("no", text="番号")
        self.tree.heading("page", text="頁")
        self.tree.heading("color", text="色")
        self.tree.column("color", width=round(95 * scale), anchor="center", stretch=False)
        self.tree.heading("text", text="コメント")
        self.tree.column("no", width=round(60 * scale), anchor="center", stretch=False)
        self.tree.column("page", width=round(60 * scale), anchor="center", stretch=False)
        self.tree.column("text", width=round(320 * scale))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._choose)
        self.tree.bind("<Return>", self._choose)
        window.bind("<Escape>", lambda _: window.withdraw())

        def find(_event):
            window.withdraw()
            return search()

        window.bind("<Control-f>", find)

    def comments_changed(self, comments: list[CommentPin]) -> None:
        # Both closing the window and choosing an item withdraw it. The
        # main window still updates the count immediately in either case.
        if self.window.state() == "withdrawn":
            self._needs_refresh = True
        else:
            self.refresh(comments)

    def show(self, comments: list[CommentPin]) -> None:
        if self._needs_refresh:
            self.refresh(comments)
        self.window.deiconify()
        self.window.lift()
        self.tree.focus_set()

    def refresh(self, comments: list[CommentPin]) -> None:
        self.tree.delete(*self.tree.get_children())
        for number, pin in enumerate(sorted_pins(comments), start=1):
            snippet = pin.text if len(pin.text) <= 60 else pin.text[:60] + "…"
            self.tree.insert("", "end", iid=pin.id,
                             values=(number, pin.page + 1, COLORS[pin.color][0],
                                     snippet.replace("\n", " ")))
        self._needs_refresh = False

    def _choose(self, _event) -> None:
        selected = self.tree.selection()
        if selected and self.can_edit():
            self.window.withdraw()
            self.edit(selected[0])
