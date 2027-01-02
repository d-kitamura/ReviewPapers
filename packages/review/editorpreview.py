"""Display and hit testing for the comment editor's rendered preview."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from packages.review.preview import Part, insert_parts


MATH_HINT = "数式は $...$ や align* などで囲みます。行列や場合分けも使えます。"


class EditorPreview:
    """One editor's visible content, scroll anchor and active formula links."""

    def __init__(self, source: tk.Text, view: tk.Text, status: ttk.Label):
        self.source = source
        self.view = view
        self.status = status
        self.photos: list[ImageTk.PhotoImage] = []
        self.ranges: dict[str, tuple[int, int]] = {}
        self.has_content = False
        self._parts: list[Part] = []
        self._width = 0
        self._widest = 0
        self._resize_id: str | None = None
        view.bind("<Configure>", self._resize)
        view.bind("<Destroy>", self._cancel_resize)
        view.bind("<Enter>", self._hover)
        view.bind("<Motion>", self._hover)
        view.bind("<Button-1>", self._select_formula)

    def _cancel_resize(self, _event=None) -> None:
        if self._resize_id is not None:
            self.view.after_cancel(self._resize_id)
            self._resize_id = None

    def _resize(self, event: tk.Event) -> None:
        if not self._parts or event.width <= 1:
            return
        self._cancel_resize()
        # Rescale only when the fitted image size changes. A sash drag or
        # a wider pane containing only short equations needs no redraw.
        width = max(1, event.width - 36)
        if min(width, self._widest) != min(self._width, self._widest):
            self._resize_id = self.view.after(60, self._refit)

    def _refit(self) -> None:
        self._resize_id = None
        if self._parts and self.view.winfo_width() > 1:
            self.show(self._parts, None)

    def updating(self) -> None:
        # Keep the old images visible, but never use their stale source offsets.
        self._cancel_resize()
        self._parts = []
        self.ranges.clear()
        self.view.configure(cursor="arrow")
        self.status.configure(text="プレビューを更新中…")

    def _formula_at(self, event: tk.Event) -> tuple[int, int] | None:
        if not self.ranges or self.source.edit_modified():
            return None
        index = self.view.index(f"@{event.x},{event.y}")
        span = self.ranges.get(index)
        # Tk returns the nearest index even beyond the end of a short line.
        box = self.view.bbox(index) if span else None
        if box:
            x, y, width, height = box
            if x <= event.x < x + width and y <= event.y < y + height:
                return span
        return None

    def _hover(self, event: tk.Event) -> None:
        cursor = "hand2" if self._formula_at(event) else "arrow"
        if self.view["cursor"] != cursor:
            self.view.configure(cursor=cursor)

    def _select_formula(self, event: tk.Event) -> str | None:
        span = self._formula_at(event)
        if span is None:
            return None
        # Use character motion, not a column number: Tk 8.6 column numbers
        # can count a non-BMP character twice. Include the TeX delimiters.
        first, last = (self.source.index(f"1.0+{offset}c") for offset in span)
        self.source.tag_remove("sel", "1.0", "end")
        self.source.tag_add("sel", first, last)
        self.source.mark_set("insert", last)
        self.source.see(f"{last}-1c")
        self.source.see(first)
        self.source.focus_set()
        return "break"

    def show(self, parts: list[Part], error: str | None) -> None:
        if self.source.edit_modified():
            return  # The edit notification may still be waiting in Tk's queue.
        self._cancel_resize()
        view = self.view
        # Retain the original PIL images only while these links are valid.
        # Never resample a previously reduced bitmap or submit TeX on resize.
        self._widest = max((p.image.width for p in parts if p.image is not None), default=0)
        self._parts = parts if self._widest and not error else []
        self._width = max(1, view.winfo_width() - 36)
        # Sample just before replacing the content. The user may scroll
        # during typesetting. A fraction would drift when more lines arrive.
        follow_end = False
        if self.has_content and view.dlineinfo("end-1c"):
            # Tk estimates wrapped heights lazily. Only synchronise if the
            # last line is visible and could be at the bottom of the pane.
            view.tk.call(view, "count", "-update", "-ypixels", "1.0", "end")
            follow_end = view.yview()[1] == 1.0
        top = view.index("@0,0")
        line = view.dlineinfo(top)
        inset = sum(view.winfo_pixels(view[key]) for key in ("pady", "bd", "highlightthickness"))
        clipped = max(0, inset - line[1]) if line else 0

        view.configure(state="normal")
        view.delete("1.0", "end")
        self.photos.clear()
        self.ranges.clear()
        if error:
            view.insert("end", "TeXエラー:\n" + error, "error")
            self.status.configure(text="TeXエラーがあります。原文はそのまま保存できます。")
        elif not parts:
            view.insert("end", "コメントを入力すると、ここに表示結果が出ます。")
            self.status.configure(text=MATH_HINT)
        else:
            self.photos = insert_parts(view, parts, self._width, compact=True,
                                       source_ranges=self.ranges)
            errors = sum(part.error is not None for part in parts)
            if any(part.environment_error for part in parts):
                self.status.configure(text="数式の処理環境をご確認ください。原文はそのまま保存できます。")
            elif errors:
                self.status.configure(text=f"TeXエラー {errors}件（原文は保存可能）")
            elif self.photos:
                self.status.configure(text=f"プレビュー更新済み（数式 {len(self.photos)}件）　数式をクリックして原文を選択")
            else:
                self.status.configure(text=MATH_HINT)
        view.configure(state="disabled")
        if self.has_content and parts:
            if follow_end:
                view.yview("end")
                view.tk.call(view, "count", "-update", "-ypixels", "1.0", "end")
            else:
                view.yview(top)
                if clipped:
                    view.yview_scroll(clipped, "pixels")
        self.has_content = bool(parts)
