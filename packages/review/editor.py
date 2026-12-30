"""Resizable source editor and non-blocking TeX preview for one comment."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import ImageTk

from packages.review import style
from packages.review.originalview import OriginalText
from packages.review.preview import COMMENT_SIZE, Part, PreviewRunner, insert_parts
from packages.review.record import CommentPin, TextSelection
from packages.review.selection import join_original
from packages.review.tkinput import bind_ime_text, modal_while_visible


# A Japanese clause after a space (e.g. "-5 dB以降…") may otherwise
# move to the next line as a single word. Keep English word wrap opt-in.
_CHAR_WRAP = "文字折り返し"
_WRAP_MODES = {_CHAR_WRAP: "char", "単語折り返し": "word"}


def _original_button(parent: ttk.Frame, source: tk.Text, original: str, scale: float) -> ttk.Button:
    def insert(keep_breaks: bool = False) -> None:
        value = original if keep_breaks else join_original(original)
        # Tk handles selection replacement and scrolling. Keep each insertion
        # separate from adjacent typing in the editor's undo history.
        source.edit_separator()
        source.tk.call("tk::TextInsert", source, value)
        source.edit_separator()
        source.focus_set()

    button = ttk.Button(parent, text="原文挿入", style="Small.TButton", command=insert)

    def shift_release(_event) -> str:
        # Match ttk's release rule: dragging out cancels the click. Consume the
        # release so the default command cannot insert a second, joined copy.
        if button.instate(("pressed", "!disabled")):
            button.state(("!pressed",))
            insert(keep_breaks=True)
        return "break"

    button.bind("<Shift-ButtonRelease-1>", shift_release)

    # Use the spare space in the header so the hint never obscures the draft,
    # takes focus or changes the layout of the resizable panes.
    hint = ttk.Label(parent.master, text="改行を除去　Shift＋クリックで改行を残す",
                     foreground=style.colors(parent).accent, font=(style.FAMILY, 9))

    def show_hint(_event) -> None:
        # Keep the picker accessible even at the smallest supported width.
        hint.configure(text="改行を除去　Shift＋クリックで改行を残す")
        available = parent.winfo_x() - round(48 * scale)
        if hint.winfo_reqwidth() > available:
            hint.configure(text="Shift＋クリックで改行保持")
        hint.place(in_=parent, anchor="e", x=-round(8 * scale), rely=0.5)

    button.bind("<Enter>", show_hint)
    button.bind("<Leave>", lambda _event: hint.place_forget())
    button.bind("<Unmap>", lambda _event: hint.place_forget())
    return button


class _EditorPreview:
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
            self.status.configure(text="数式は $...$、align、align* に対応しています。")
        else:
            self.photos = insert_parts(view, parts, self._width,
                                       source_ranges=self.ranges)
            errors = sum(part.error is not None for part in parts)
            if any(part.environment_error for part in parts):
                self.status.configure(text="数式の処理環境をご確認ください。原文はそのまま保存できます。")
            elif errors:
                self.status.configure(text=f"TeXエラー {errors}件（原文は保存可能）")
            elif self.photos:
                self.status.configure(text=f"プレビュー更新済み（数式 {len(self.photos)}件）　数式をクリックして原文を選択")
            else:
                self.status.configure(text="数式は $...$、align、align* に対応しています。")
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


class CommentEditor:
    def __init__(self, root: tk.Tk, scale: float):
        self.root = root
        self.previews = PreviewRunner()
        self.UI_SCALE = scale
        self._comment_dialog_geometry: str | None = None
        self._input_fraction: float | None = None
        self._wrap_label = _CHAR_WRAP
        self._active: tk.Toplevel | None = None
        self.read_input: Callable[[], tuple[str, str]] | None = None

    def resume_if_open(self) -> bool:
        """A hidden draft still owns the session, even without a Tk grab."""
        if self._active is None:
            return False
        if self.root.state() == "iconic":
            self.root.deiconify()
        self._active.lift()
        return True

    def open(self, page: int, existing: CommentPin | None, selection: TextSelection | None,
             color: str, commit: Callable[[str, str], None], remove: Callable[[], None], *,
             draft: CommentPin | None = None, on_close: Callable[[], None] | None = None,
             on_color: Callable[[str], None] | None = None) -> None:
        if self.resume_if_open():
            return
        dialog = tk.Toplevel(self.root)
        p = style.colors(dialog)
        dialog.configure(bg=p.panel)
        dialog.title("コメントを追加" if existing is None else "コメント編集")
        dialog.transient(self.root)
        dialog.resizable(True, True)
        dialog.minsize(int(560 * self.UI_SCALE), int(420 * self.UI_SCALE))
        if self._comment_dialog_geometry:
            dialog.geometry(self._comment_dialog_geometry)
        else:
            width = min(int(760 * self.UI_SCALE), int(self.root.winfo_screenwidth() * 0.85))
            height = min(int(720 * self.UI_SCALE), int(self.root.winfo_screenheight() * 0.88))
            dialog.geometry(f"{width}x{height}")
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(2, weight=1)

        if existing:
            selection = existing.selection
        pad = round(18 * self.UI_SCALE)
        if selection:
            heading = OriginalText(dialog, self.UI_SCALE)
            heading.set_text(selection.text, f"{page + 1} ページ　指摘箇所")
        else:
            heading = ttk.Label(dialog, text=f"{page + 1} ページ　・　位置へのコメント",
                                width=1, style="Heading.TLabel")
        heading.grid(row=0, column=0, sticky="ew", padx=pad, pady=(pad, 8))
        initial = draft or existing
        selected = tk.StringVar(dialog, value=initial.color if initial else color)
        style.color_picker(dialog, selected, self.UI_SCALE).grid(
            row=1, column=0, sticky="w", padx=pad, pady=(0, 8))
        panes = ttk.Panedwindow(dialog, orient="vertical")
        panes.grid(row=2, column=0, sticky="nsew", padx=pad)

        editor = ttk.Frame(panes, padding=(0, 0, 0, 6))
        ttk.Label(editor, text="入力", font=(style.FAMILY, 10, "bold")).grid(
            row=0, column=0, sticky="w")
        text_options = dict(wrap=_WRAP_MODES[self._wrap_label], padx=12, pady=10, height=6, bd=0,
                            font=(style.FAMILY, COMMENT_SIZE), background=p.field, foreground=p.ink, highlightthickness=1,
                            highlightbackground=p.line, highlightcolor=p.accent)
        editor.rowconfigure(1, weight=1)
        editor.columnconfigure(0, weight=1)
        text_widget = tk.Text(editor, undo=True, **text_options)
        bind_ime_text(text_widget)

        def insert_align_template() -> None:
            prefix = "\\begin{align*}\n"
            template = prefix + "\n\\end{align*}"
            insertion_index = text_widget.index("insert")
            text_widget.edit_separator()
            text_widget.insert(insertion_index, template)
            text_widget.edit_separator()
            text_widget.mark_set(
                "insert", f"{insertion_index}+{len(prefix)}c")
            text_widget.see("insert")
            text_widget.focus_set()
            schedule_preview()

        insert_buttons = ttk.Frame(editor)
        insert_buttons.grid(row=0, column=0, columnspan=2, sticky="e", padx=(4, 2), pady=(2, 4))
        wrap = ttk.Combobox(insert_buttons, state="readonly", values=tuple(_WRAP_MODES),
                            exportselection=False, width=13)
        wrap.set(self._wrap_label)
        wrap.pack(side="left", padx=(0, 6))
        if selection:
            original = _original_button(insert_buttons, text_widget, selection.text, self.UI_SCALE)
            original.pack(side="left", padx=(0, 6))
        ttk.Button(insert_buttons, text="align*挿入", style="Small.TButton",
                   command=insert_align_template).pack(side="left")
        source_scrollbar = ttk.Scrollbar(editor, orient="vertical", command=text_widget.yview)
        text_widget.configure(yscrollcommand=source_scrollbar.set)
        text_widget.grid(row=1, column=0, sticky="nsew")
        source_scrollbar.grid(row=1, column=1, sticky="ns")

        preview_frame = ttk.Frame(panes, padding=(0, 6, 0, 0))
        preview_frame.rowconfigure(1, weight=1)
        preview_frame.columnconfigure(0, weight=1)
        ttk.Label(preview_frame, text="プレビュー", font=(style.FAMILY, 10, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        preview_widget = tk.Text(preview_frame, state="disabled", cursor="arrow", **text_options)
        preview_widget.tag_configure("error", foreground=p.error)
        preview_scrollbar = ttk.Scrollbar(
            preview_frame, orient="vertical", command=preview_widget.yview)
        preview_widget.configure(yscrollcommand=preview_scrollbar.set)
        preview_widget.grid(row=1, column=0, sticky="nsew")
        preview_scrollbar.grid(row=1, column=1, sticky="ns")
        panes.add(editor, weight=3)
        panes.add(preview_frame, weight=2)

        # Restore once, when Tk knows the actual height. Restoring again on
        # Win+D / resume would undo a divider drag in the current dialog.
        def restore_split(_event) -> None:
            panes.unbind("<Map>")
            if self._input_fraction is not None:
                panes.sashpos(0, round(self._input_fraction * panes.winfo_height()))

        panes.bind("<Map>", restore_split)

        if initial:
            text_widget.insert("1.0", initial.text)
            # Undo in this window must stop at the initial or recovered text.
            text_widget.edit_reset()
        self.read_input = lambda: (text_widget.get("1.0", "end-1c"), selected.get())

        preview_status = ttk.Label(
            dialog,
            text="$...$、\\begin{align}...\\end{align}、align* に対応します。",
            foreground=p.muted,
        )
        preview_status.grid(row=3, column=0, sticky="w", padx=pad, pady=(4, 0))
        buttons = ttk.Frame(dialog)
        buttons.grid(row=4, column=0, sticky="ew", padx=pad, pady=(8, pad))

        preview = _EditorPreview(text_widget, preview_widget, preview_status)

        def schedule_preview(event=None, *, delay: int = 450) -> None:
            if event is not None and not text_widget.edit_modified():
                return  # Tk also emits <<Modified>> when the flag is reset.
            text_widget.edit_modified(False)
            source = text_widget.get("1.0", "end-1c")
            preview.updating()
            self.previews.request(dialog, source, 2.5 * self.UI_SCALE, preview.show, delay=delay)

        # The canvas follows the radio variable for mouse and keyboard changes.
        # Never commit a color until the user confirms the comment.
        def notify_color(*_args) -> None:
            if on_color:
                on_color(selected.get())

        color_trace = selected.trace_add("write", notify_color)
        notify_color()

        def close_dialog() -> None:
            selected.trace_remove("write", color_trace)
            self.previews.cancel(dialog)
            self._comment_dialog_geometry = dialog.geometry()
            height = panes.winfo_height()
            if height > 1:
                self._input_fraction = panes.sashpos(0) / height
            self._active = None
            self.read_input = None
            dialog.destroy()
            if on_close:
                on_close()

        def save() -> None:
            text = text_widget.get("1.0", "end-1c").strip()
            if not text:
                preview_status.configure(text="コメントを入力してください。")
                text_widget.focus_set()
                return
            commit(text, selected.get())
            close_dialog()

        def delete() -> None:
            if messagebox.askyesno("コメントの削除", "このコメントを削除しますか？", parent=dialog):
                remove()
                close_dialog()

        if existing:
            ttk.Button(buttons, text="削除", style="Delete.TButton", command=delete).pack(side="left")
        ttk.Button(buttons, text="変更を反映" if existing else "追加", command=save,
                   style="Primary.TButton").pack(side="right")
        ttk.Button(buttons, text="キャンセル", command=close_dialog).pack(side="right", padx=8)
        ttk.Label(buttons, text="Ctrl + Enter で確定", style="Muted.TLabel").pack(
            side="right", padx=6)

        def change_wrap(_event) -> None:
            # Reflow in place. Reinserting the draft or rebuilding the preview
            # would disturb undo, the current selection and formula links.
            self._wrap_label = wrap.get()
            for pane in (text_widget, preview_widget):
                pane.configure(wrap=_WRAP_MODES[self._wrap_label])
            wrap.selection_clear()
            text_widget.see("insert")
            text_widget.focus_set()

        wrap.bind("<<ComboboxSelected>>", change_wrap)
        ttk.Button(preview_frame, text="再表示", command=lambda: schedule_preview(delay=0),
                   style="Small.TButton").grid(row=0, column=0, columnspan=2, sticky="e", pady=(0, 5))
        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        # Esc is next to the Japanese IME toggle. Never discard a draft
        # on that keystroke, regardless of which editor control has focus.
        dialog.bind("<Escape>", lambda _event: "break")
        text_widget.bind("<Control-Return>", lambda _event: (save(), "break")[1])
        text_widget.bind("<<Modified>>", schedule_preview)
        dialog.bind("<Destroy>", lambda e: self.previews.cancel(dialog) if e.widget is dialog else None)
        schedule_preview(delay=100)
        self._active = dialog
        modal_while_visible(dialog, text_widget)
