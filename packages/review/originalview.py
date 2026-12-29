"""A read-only excerpt shared by the comment list and the editor."""

from __future__ import annotations

import tkinter as tk
from tkinter import font, ttk

from packages.review import style


class OriginalText(ttk.Frame):
    """Keep long PDF selections out of the input and TeX preview widgets."""

    def __init__(self, parent: tk.Widget, scale: float):
        super().__init__(parent)
        p = style.colors(self)
        self._text = ""
        self._inline = ""
        self._pad = pad = round(7 * scale)
        self._font = font.Font(root=self, family=style.FAMILY, size=10)
        self._area: ttk.Frame | None = None
        self.columnconfigure(1, weight=1)
        self.title = ttk.Label(self, foreground=p.muted)
        self.title.grid(row=0, column=0, sticky="nw", padx=(0, pad), pady=pad)
        self.line = ttk.Label(self, width=1, background=p.hover, font=self._font,
                              padding=pad, anchor="w")
        self.line.grid(row=0, column=1, sticky="ew")
        self.toggle = ttk.Button(self, style="Small.TButton", text="全文を見る",
                                 command=self._toggle)
        self.toggle.grid(row=0, column=2, sticky="ne", padx=(pad, 0))
        self.toggle.grid_remove()
        self.line.bind("<Button-1>", self._click)
        self.bind("<Configure>", self._fit)

    def set_text(self, text: str, title: str = "指摘箇所") -> None:
        self._collapse()
        self.title.configure(text=title)
        self._text = text
        # Only measure a short prefix on resize, even for a whole PDF page.
        self._inline = text[:128].replace("\n", " ").replace("\r", " ")
        self._fit()

    def _fit(self, _event=None) -> None:
        if self._area is not None:
            return
        width = self.winfo_width() - self.title.winfo_reqwidth() - 3 * self._pad
        if width <= 0:
            self.line.configure(text=self._inline)
            return
        if self._inline == self._text and self._font.measure(self._inline) <= width:
            self.toggle.grid_remove()
            self.line.configure(text=self._inline, cursor="")
            return
        self.toggle.grid()
        width -= self.toggle.winfo_reqwidth() + self._pad
        end = len(self._inline)
        if len(self._text) > end or self._font.measure(self._inline) > width:
            low = 0
            while low < end:
                mid = (low + end + 1) // 2
                if self._font.measure(self._inline[:mid] + "…") <= width:
                    low = mid
                else:
                    end = mid - 1
            excerpt = self._inline[:end] + "…"
        else:
            excerpt = self._inline
        self.line.configure(text=excerpt, cursor="hand2")

    def _click(self, _event) -> None:
        if self.toggle.winfo_ismapped():
            self._toggle()

    def _collapse(self) -> None:
        if self._area is not None:
            self._area.destroy()
            self._area = None
            self.line.grid()
        self.toggle.configure(text="全文を見る")

    def _toggle(self) -> None:
        if self._area is not None:
            self._collapse()
            self._fit()
            return
        self.toggle.configure(text="折りたたむ")
        self.line.grid_remove()
        area = self._area = ttk.Frame(self)
        area.grid(row=0, column=1, sticky="ew")
        view = tk.Text(area, width=1, height=3, font=self._font, wrap="char",
                       background=style.colors(self).hover, relief="flat",
                       padx=self._pad, pady=self._pad, borderwidth=0,
                       highlightthickness=0, takefocus=False, exportselection=False)
        bar = ttk.Scrollbar(area, command=view.yview)
        view.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        view.pack(side="left", fill="both", expand=True)
        # Show exactly the saved selection. Joining lines belongs only to insertion.
        view.insert("1.0", self._text)
        view.configure(state="disabled")
