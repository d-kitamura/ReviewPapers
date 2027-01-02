"""Session-local split positions for the two comment editor layouts."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


class EditorLayout:
    """Retain per-axis proportions, never widgets or document data."""

    def __init__(self):
        self.side_by_side = False
        self.fractions = {False: .55, True: .5}

    def remember(self, panes: tk.PanedWindow) -> None:
        size = panes.winfo_width() if self.side_by_side else panes.winfo_height()
        if size > 1:
            x, y = panes.sash_coord(0)
            self.fractions[self.side_by_side] = (x if self.side_by_side else y) / size

    def connect(self, panes: tk.PanedWindow, source: tk.Text, view: tk.Text,
                toggle: ttk.Button, scale: float) -> None:
        # The classic paned window supports changing orientation in place.
        # Both Text widgets, the undo stack and preview links remain alive.
        left, right = source.master, view.master
        gap = round(5 * scale)

        def arrange() -> None:
            side = self.side_by_side
            toggle.configure(text="上下に並べる" if side else "左右に並べる")
            panes.configure(orient="horizontal" if side else "vertical")
            left.configure(padding=(0, 0, gap, 0) if side else (0, 0, 0, gap))
            right.configure(padding=(gap, 0, 0, 0) if side else (0, gap, 0, 0))
            panes.update_idletasks()
            for frame in (left, right):
                # With width=1 on Text, the header determines the minimum
                # usable pane width, including the current font and DPI.
                minimum = frame.winfo_reqwidth() if side else round(84 * scale)
                panes.paneconfigure(frame, minsize=minimum)
            panes.update_idletasks()
            fraction = self.fractions[self.side_by_side]
            if self.side_by_side:
                panes.sash_place(0, round(fraction * panes.winfo_width()), 0)
            else:
                panes.sash_place(0, 0, round(fraction * panes.winfo_height()))

        def first_map(_event) -> None:
            panes.unbind("<Map>")
            arrange()

        def switch() -> None:
            self.remember(panes)
            self.side_by_side = not self.side_by_side
            arrange()
            source.focus_set()

        toggle.configure(command=switch)
        panes.bind("<Map>", first_map)
