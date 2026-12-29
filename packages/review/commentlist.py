"""One reusable non-modal comment list per manuscript."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import ttk

from packages.review import style, texrender
from packages.review.preview import COMMENT_SIZE, Part, PreviewRunner, insert_parts
from packages.review.record import COLORS, CommentPin, sorted_pins


class CommentList:
    def __init__(self, root: tk.Tk, scale: float, *, can_edit: Callable[[], bool],
                 edit: Callable[[str], None], search: Callable[[], str],
                 locate: Callable[[CommentPin | None], None],
                 end_browse: Callable[[], None]):
        self._needs_refresh = True
        self.locate = locate
        self.end_browse = end_browse
        self.scale = scale
        self._pins: dict[str, CommentPin] = {}
        self._selected: str | None = None
        self._pressed_row: str | None = None
        self._photos = []
        self._parts: list[Part] | None = None
        # Independent of hover/editor requests. Opening the editor, hiding
        # the list or changing rows invalidates the previous delivery.
        self._previews = PreviewRunner()
        self.can_edit = can_edit
        self.edit = edit
        self.window = window = tk.Toplevel(root)
        self.window.withdraw()
        window.transient(root)
        window.configure(bg=style.colors(window).panel)
        window.title("コメント一覧")
        width = min(round(570 * scale), int(root.winfo_screenwidth() * .9))
        height = min(round(535 * scale), int(root.winfo_screenheight() * .72))
        # Leave a strip of the paper visible above the list on small displays.
        # Only set an initial position. Never move the window while browsing.
        right = root.winfo_rootx() + root.winfo_width()
        screen = root.winfo_screenwidth()
        x = min(right + 8, screen - width - 16)
        y = min(root.winfo_rooty() + root.winfo_height() - height,
                root.winfo_screenheight() - height - round(60 * scale))
        size = f"{width}x{height}"
        if 0 <= root.winfo_rootx() < screen and 0 <= root.winfo_rooty() < root.winfo_screenheight():
            size += f"+{max(0, x)}+{max(0, y)}"
        window.geometry(size)
        window.minsize(min(width, round(420 * scale)), min(height, round(280 * scale)))
        window.protocol("WM_DELETE_WINDOW", self.hide)
        window.bind("<Unmap>", self._unmap)
        window.bind("<Destroy>", self._destroy)
        pad = round(10 * scale)
        header = ttk.Frame(window, padding=(pad, pad, pad, 0))
        header.pack(fill="x")
        ttk.Label(header, text="コメント一覧", style="Heading.TLabel").pack(side="left")
        ttk.Label(header, text="ダブルクリック / Enter で編集",
                  style="Muted.TLabel").pack(side="right")
        panes = ttk.Panedwindow(window, orient="vertical")
        panes.pack(fill="both", expand=True, padx=pad, pady=pad)
        frame = ttk.Frame(panes, padding=(0, 0, 0, pad))
        panes.add(frame, weight=2)
        columns = ("no", "page", "color", "text")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=5)
        self.tree.heading("no", text="番号")
        self.tree.heading("page", text="頁")
        self.tree.heading("color", text="色")
        self.tree.column("color", width=round(82 * scale), anchor="center", stretch=False)
        self.tree.heading("text", text="コメント")
        self.tree.column("no", width=round(46 * scale), anchor="center", stretch=False)
        self.tree.column("page", width=round(46 * scale), anchor="center", stretch=False)
        self.tree.column("text", width=round(320 * scale))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        lower = ttk.Frame(panes, padding=(0, pad, 0, 0))
        panes.add(lower, weight=3)
        self.caption = ttk.Label(lower, text="行を選択すると原稿の位置と全文を確認できます",
                                 style="Muted.TLabel")
        self.caption.pack(anchor="w", pady=(0, pad // 2))
        self.body = tk.Text(lower, height=7, width=1, wrap="char", relief="flat",
                            font=(style.FAMILY, COMMENT_SIZE), state="disabled", cursor="arrow",
                            padx=pad, pady=pad, exportselection=False, takefocus=False)
        bar = ttk.Scrollbar(lower, command=self.body.yview)
        self.body.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.body.pack(fill="both", expand=True)
        self.body.bind("<Configure>", self._fit_formulas)
        self.tree.bind("<<TreeviewSelect>>", self._select)
        self.tree.bind("<Down>", self._start_browsing)
        self.tree.bind("<Up>", self._start_browsing)
        self.tree.bind("<ButtonPress-1>", self._remember_row)
        self.tree.bind("<Double-1>", self._choose)
        window.bind("<Return>", self._choose)
        window.bind("<Escape>", lambda _: self.hide())

        def find(_event):
            self.hide()
            return search()

        window.bind("<Control-f>", find)

    def preview_margin(self, canvas: tk.Canvas) -> int:
        """Aim for the larger visible area when the list covers the centre."""
        window = self.window
        height = canvas.winfo_height()
        middle = height // 2
        left = window.winfo_rootx() - canvas.winfo_rootx()
        top = window.winfo_rooty() - canvas.winfo_rooty()
        bottom = top + window.winfo_height()
        if left >= canvas.winfo_width() or left + window.winfo_width() <= 0:
            return middle
        if top < middle < bottom:
            margin = top // 2 if top > height - bottom else (height + bottom) // 2
            if 36 * self.scale <= margin <= height - 36 * self.scale:
                return margin
        return middle

    def _destroy(self, event) -> None:
        if event.widget is self.window:
            self._previews.cancel(self.window)

    def _unmap(self, event) -> None:
        if event.widget is self.window and self.tree.winfo_exists():
            self.clear_selection()

    def hide(self) -> None:
        self.clear_selection()
        self.window.withdraw()

    def clear_selection(self) -> None:
        self._pressed_row = None
        if self.tree.selection():
            self.tree.selection_remove(*self.tree.selection())
        self._clear_preview()
        self.end_browse()

    def _clear_preview(self) -> None:
        self._previews.cancel(self.window)
        if self._selected is not None:
            self._selected = None
            self.locate(None)
            self._write("")
        self.caption.configure(text="行を選択すると原稿の位置と全文を確認できます"
                               if self._pins else "まだコメントがありません")

    def _fit_formulas(self, event) -> None:
        # Refit the existing images after a width change, without restarting TeX.
        if self._parts and event.width != self._render_width:
            top = self.body.yview()[0]
            self._write("", self._parts)
            self.body.yview_moveto(top)

    def _write(self, text: str, parts: list[Part] | None = None) -> None:
        body = self.body
        self._parts = parts
        self._render_width = body.winfo_width()
        body.configure(state="normal")
        body.delete("1.0", "end")
        self._photos.clear()
        if parts:
            width = body.winfo_width() - 2 * body.winfo_pixels(body["padx"]) - 6
            self._photos = insert_parts(body, parts, max(80, width), show_source_on_error=True)
        else:
            body.insert("end", text)
        body.configure(state="disabled")
        body.yview_moveto(0)

    def _start_browsing(self, event) -> str | None:
        # Native Treeview arrow handling needs a focused row. Don't jump
        # just because the list opened, wait for the first up/down key.
        if self.tree.focus() or not self._pins:
            return None
        first = next(iter(self._pins)) if event.keysym == "Down" else next(reversed(self._pins))
        self.tree.focus(first)
        self.tree.selection_set(first)
        self.tree.see(first)
        return "break"

    def _select(self, _event=None) -> None:
        selected = self.tree.selection()
        pin = self._pins.get(selected[0]) if selected else None
        if pin is None or self.window.state() == "withdrawn":
            self._clear_preview()
            return
        if pin.id == self._selected:
            return
        if not self.can_edit():
            self.clear_selection()
            return
        self._show_pin(pin)
        self.locate(pin)

    def _show_pin(self, pin: CommentPin) -> None:
        self._previews.cancel(self.window)
        self._selected = pin.id
        number = self.tree.set(pin.id, "no")
        heading = f"{number}　・　{pin.page + 1} 頁　・　{COLORS[pin.color][0]}"
        self.caption.configure(text=heading)
        self._write(pin.text)
        try:
            if not texrender.math_sources(pin.text):
                return
        except texrender.TeXSyntaxError:
            return  # Incomplete TeX is still readable as source.

        def ready(parts: list[Part], error: str | None) -> None:
            if self._selected != pin.id:
                return
            self.caption.configure(text=heading)
            if parts and not error:
                self._write(pin.text, parts)

        self.caption.configure(text=heading + "　数式を準備中…")
        self._previews.request(self.window, pin.text, 2.5 * self.scale, ready, delay=220)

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
        # Restore by stable ID, never row number. A refresh from Undo or
        # Redo should update the text without jumping to a different page.
        self._pins = {pin.id: pin for pin in sorted_pins(comments)}
        self.tree.delete(*self.tree.get_children())
        for number, pin in enumerate(self._pins.values(), start=1):
            snippet = pin.text if len(pin.text) <= 60 else pin.text[:60] + "…"
            self.tree.insert("", "end", iid=pin.id,
                             values=(number, pin.page + 1, COLORS[pin.color][0],
                                     snippet.replace("\n", " ")))
        self._needs_refresh = False
        if self._selected in self._pins:
            self.tree.selection_set(self._selected)
            self.tree.focus(self._selected)
            self.tree.see(self._selected)
            self._show_pin(self._pins[self._selected])
        else:
            self._clear_preview()

    def _remember_row(self, event) -> None:
        # The default Treeview binding scrolls a partially visible row into
        # view. Capture the ID before that happens, while the pointer is on it.
        self._pressed_row = (self.tree.identify_row(event.y)
                             if self.tree.identify_region(event.x, event.y) == "cell" else None)

    def _choose(self, event) -> str:
        selected = self.tree.selection()
        if event is not None and event.type == tk.EventType.ButtonPress:
            # Ignore blank space and selections changed between clicks.
            if not self._pressed_row or self._pressed_row not in selected:
                return "break"
        if selected and self.can_edit():
            self.hide()
            self.edit(selected[0])
        return "break"
