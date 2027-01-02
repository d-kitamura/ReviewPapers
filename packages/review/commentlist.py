"""One reusable non-modal comment list per manuscript."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import ttk

from packages.review import style, texrender, textstyle
from packages.review.originalview import OriginalText
from packages.review.preview import COMMENT_SIZE, Part, PreviewRunner, insert_parts
from packages.review.record import COLORS, CommentPin, sorted_pins


class CommentList:
    def __init__(self, root: tk.Tk, scale: float, *, can_edit: Callable[[], bool],
                 edit: Callable[[str, Callable[[], None]], None], search: Callable[[], str],
                 locate: Callable[[CommentPin | None], None],
                 end_browse: Callable[[], None]):
        self._needs_refresh = True
        self._editing = False
        self._comments: list[CommentPin] = []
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
        width = min(round(620 * scale), int(root.winfo_screenwidth() * .9))
        height = min(round(585 * scale), int(root.winfo_screenheight() * .72))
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
        window.minsize(min(width, round(420 * scale)), min(height, round(345 * scale)))
        window.protocol("WM_DELETE_WINDOW", self.hide)
        window.bind("<Unmap>", self._unmap)
        window.bind("<Destroy>", self._destroy)
        pad = round(10 * scale)
        header = ttk.Frame(window, padding=(pad, pad, pad, 0))
        header.pack(fill="x")
        self.count = ttk.Label(header, style="Heading.TLabel")
        self.count.pack(side="left")
        self.filter = ttk.Combobox(header, state="readonly", width=11,
                                   values=["すべての色", *(name for name, _ in COLORS.values())])
        self.filter.current(0)
        self.filter.pack(side="right")
        self.filter.bind("<<ComboboxSelected>>", self._filter_changed)
        self._hint = ttk.Label(header, style="Muted.TLabel")
        self._hint.pack(side="right", padx=pad)
        header.bind("<Configure>", self._fit_hint)
        panes = ttk.Panedwindow(window, orient="vertical")
        panes.pack(fill="both", expand=True, padx=pad, pady=pad)
        frame = ttk.Frame(panes, padding=(0, 0, 0, pad))
        panes.add(frame, weight=2)
        # Only the native tree column can carry an image in Tk 8.6. This
        # flat view has no branches, so omit the expansion indicator.
        theme = ttk.Style(frame)
        theme.configure("Comments.Treeview.Item", padding=(pad, 0))
        theme.layout("Comments.Treeview.Item", [
            ("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"side": "left", "sticky": ""}),
            ]}),
        ])
        self._swatches = {key: style.swatch(frame, color, round(15 * scale), False)
                          for key, (_, color) in COLORS.items()}
        self.tree = ttk.Treeview(frame, columns=("no", "page", "text", "created"),
                                 style="Comments.Treeview", selectmode="browse", height=5)
        self.tree.heading("#0", text="色")
        self.tree.column("#0", width=round(91 * scale), stretch=False)
        self.tree.heading("no", text="番号")
        self.tree.heading("page", text="頁")
        self.tree.heading("text", text="コメント")
        self.tree.column("no", width=round(46 * scale), anchor="center", stretch=False)
        self.tree.column("page", width=round(46 * scale), anchor="center", stretch=False)
        self.tree.column("text", width=round(170 * scale))
        self.tree.heading("created", text="作成日時")
        self.tree.column("created", width=round(109 * scale), anchor="center", stretch=False)
        self._date_column = True
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        lower = ttk.Frame(panes, padding=(0, pad, 0, 0))
        panes.add(lower, weight=3)
        self._caption_row = ttk.Frame(lower)
        self._caption_row.pack(fill="x", pady=(0, pad // 2))
        self.caption = ttk.Label(self._caption_row, text="行を選択すると原稿の位置と全文を確認できます",
                                 style="Muted.TLabel")
        self.created = ttk.Label(self._caption_row, style="Muted.TLabel", anchor="e")
        self.created.pack(side="right")
        self.caption.pack(side="left", fill="x", expand=True)
        self._caption_row.bind("<Configure>", self._fit_caption)
        self.original = OriginalText(lower, scale)
        # A small notebook window must still fit both the excerpt and
        # several lines of feedback. Don't move a divider that already fits.
        self.original.bind("<Configure>", self._fit_excerpt, add="+")
        lower.bind("<Configure>", self._fit_excerpt)
        self.body = tk.Text(lower, height=7, width=1, wrap="char", relief="flat",
                            font=(style.FAMILY, COMMENT_SIZE), state="disabled", cursor="arrow",
                            padx=pad, pady=pad, exportselection=False, takefocus=False)
        bar = ttk.Scrollbar(lower, command=self.body.yview)
        self.body.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.body.pack(fill="both", expand=True)
        self._bar = bar
        self.body.bind("<Configure>", self._fit_formulas)
        self.tree.bind("<<TreeviewSelect>>", self._select)
        # Tk applies the new count of visible rows after <Configure>.
        self.tree.bind("<Configure>", self._fit_columns)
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

    def _fit_columns(self, event) -> None:
        # Protect the text column on narrow screens. The selected comment's
        # complete date remains visible below the table in either layout.
        show = event.width >= round(500 * self.scale)
        if show != self._date_column:
            self._date_column = show
            self.tree.configure(displaycolumns="#all" if show else ("no", "page", "text"))
        self.tree.after_idle(self._reveal_selection)

    def _fit_caption(self, _event=None) -> None:
        room = self._caption_row.winfo_width() - self.created.winfo_reqwidth()
        self.caption.configure(wraplength=max(80, room - round(6 * self.scale)))

    def _fit_hint(self, _event=None) -> None:
        header = self._hint.master
        room = header.winfo_width() - self.count.winfo_reqwidth() - self.filter.winfo_reqwidth()
        text = "ダブルクリック / Enter で編集" if room >= round(208 * self.scale) else "Enter で編集"
        self._hint.configure(text=text if room >= round(110 * self.scale) else "")

    def _reveal_selection(self) -> None:
        # Expanding the original can shrink the table below the selected row.
        if self._selected in self._pins and self.tree.winfo_ismapped():
            self.tree.see(self._selected)

    def _fit_excerpt(self, _event) -> None:
        if not self.original.winfo_ismapped():
            return
        lower = self.original.master
        panes = lower.master
        # Keep at least one full row and the heading available at the top.
        minimum = self.original.winfo_height() + self._caption_row.winfo_reqheight() + round(81 * self.scale)
        shortfall = minimum - lower.winfo_height()
        if shortfall > 0:
            current = panes.sashpos(0)
            target = max(round(87 * self.scale), current - shortfall)
            if target < current:
                panes.sashpos(0, target)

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
        if (event.widget is self.window and self.tree.winfo_exists()
                and not self.window.winfo_ismapped()):
            self.clear_selection()

    def hide(self) -> None:
        self.clear_selection()
        self.window.withdraw()

    def clear_selection(self) -> None:
        self._pressed_row = None
        if self.tree.selection():
            self.tree.selection_remove(*self.tree.selection())
        self._clear_preview()
        if not self._editing:
            self.end_browse()

    def _clear_preview(self) -> None:
        self._previews.cancel(self.window)
        if self._selected is not None:
            self._selected = None
            self.locate(None)
            self._write("")
        self.original.pack_forget()
        self.original.set_text("")
        if self._pins:
            prompt = "行を選択すると原稿の位置と全文を確認できます"
        elif self._comments:
            prompt = "この色のコメントはありません。「すべての色」で戻れます。"
        else:
            prompt = "まだコメントがありません"
        self.created.configure(text="")
        self._fit_caption()
        self.caption.configure(text=prompt)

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
        heading = f"コメント {number}　・　p. {pin.page + 1}　・　{COLORS[pin.color][0]}"
        self.created.configure(text=f"作成　{pin.creation_label()}" if pin.created_at else "")
        self._fit_caption()
        if pin.selection:
            self.original.set_text(pin.selection.text)
            self.original.pack(before=self._bar, fill="x", pady=(0, round(6 * self.scale)))
        else:
            self.original.pack_forget()
            self.original.set_text("")
        self.caption.configure(text=heading)
        self._write(pin.text)
        try:
            if not texrender.math_sources(pin.text):
                if pin.formatted and textstyle.has_markup(pin.text):
                    self._write(pin.text, [Part(s) for s in textstyle.parse(pin.text)])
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
        self._previews.request(self.window, pin.text, 2.5 * self.scale, ready, delay=220,
                               formatted=pin.formatted)

    def comments_changed(self, comments: list[CommentPin]) -> None:
        self._comments = comments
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

    def _filter_changed(self, _event) -> None:
        self.refresh(self._comments)
        self.tree.focus_set()

    def refresh(self, comments: list[CommentPin]) -> None:
        # Number the entire manuscript first. Filtering is local to this
        # window and never changes the document or the export selection.
        self._comments = comments
        index = self.filter.current()
        color = tuple(COLORS)[index - 1] if index > 0 else None
        self._pins.clear()
        self.tree.delete(*self.tree.get_children())
        for number, pin in enumerate(sorted_pins(comments), start=1):
            if color and pin.color != color:
                continue
            self._pins[pin.id] = pin
            text = textstyle.summary(pin.text, pin.formatted)
            snippet = text if len(text) <= 60 else text[:60] + "…"
            self.tree.insert("", "end", iid=pin.id, text=" " + COLORS[pin.color][0],
                             image=self._swatches[pin.color],
                             values=(number, pin.page + 1, snippet.replace("\n", " "),
                                     pin.creation_label(short=True)))
        count = f"{len(self._pins)} / {len(comments)}" if color else str(len(comments))
        self.count.configure(text=f"コメント一覧  {count}件")
        self._fit_hint()
        self._needs_refresh = False
        if self._selected in self._pins:
            self.tree.selection_set(self._selected)
            self.tree.focus(self._selected)
            self.tree.see(self._selected)
            self._show_pin(self._pins[self._selected])
        else:
            self._clear_preview()

    def _return_from_editor(self, pin_id: str, index: int, top: int) -> None:
        self._editing = False
        self.show(self._comments)
        rows = self.tree.get_children()
        if not rows:
            return
        # Prefer the stable ID. Deletion or a change out of the filtered
        # color leaves the next visible row at this index (previous at end).
        target = pin_id if pin_id in self._pins else rows[min(index, len(rows) - 1)]
        self.tree.yview_moveto(top / len(rows))
        self.tree.focus(target)
        self.tree.selection_set(target)
        self.tree.see(target)

    def _remember_row(self, event) -> None:
        # The default Treeview binding scrolls a partially visible row into
        # view. Capture the ID before that happens, while the pointer is on it.
        region = self.tree.identify_region(event.x, event.y)
        self._pressed_row = self.tree.identify_row(event.y) if region in ("cell", "tree") else None

    def _choose(self, event) -> str:
        selected = self.tree.selection()
        if event is not None and event.widget in (self.filter, self.original.toggle):
            return "break"
        if event is not None and event.type == tk.EventType.ButtonPress:
            # Ignore blank space and selections changed between clicks.
            if not self._pressed_row or self._pressed_row not in selected:
                return "break"
        if selected and self.can_edit():
            pin_id = selected[0]
            index = self.tree.index(pin_id)
            top = round(self.tree.yview()[0] * len(self._pins))
            self._editing = True
            self.hide()
            self.edit(pin_id, lambda: self._return_from_editor(pin_id, index, top))
        return "break"
