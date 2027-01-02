"""Resizable source editor and non-blocking TeX preview for one comment."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk

from packages.review import style
from packages.review.editorlayout import EditorLayout
from packages.review.editorwindow import modal_editor
from packages.review.originalview import OriginalText
from packages.review.editorpreview import MATH_HINT, EditorPreview
from packages.review.preview import COMMENT_SIZE, PreviewRunner
from packages.review.record import CommentPin, TextSelection
from packages.review.selection import join_original
from packages.review.tkinput import bind_ime_text


# A Japanese clause after a space (e.g. "-5 dB以降…") may otherwise
# move to the next line as a single word. Keep English word wrap opt-in.
_CHAR_WRAP = "文字折り返し"
_WRAP_MODES = {_CHAR_WRAP: "char", "単語折り返し": "word"}


def _original_button(parent: ttk.Frame, source: tk.Text, original: str, scale: float,
                     status: ttk.Label) -> ttk.Button:
    def insert(keep_breaks: bool = False) -> None:
        value = original if keep_breaks else join_original(original)
        # Tk handles selection replacement and scrolling. Keep each insertion
        # separate from adjacent typing in the editor's undo history.
        source.edit_separator()
        source.tk.call("tk::TextInsert", source, value)
        source.edit_separator()
        source.focus_set()

    button = ttk.Button(parent, text="原文挿入", width=0, style="Small.TButton", command=insert)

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
    hint = ttk.Label(status.master, text="改行を除去　Shift＋クリックで改行を残す",
                     foreground=style.colors(parent).accent, font=(style.FAMILY, 9))

    def show_hint(_event) -> None:
        # Keep the picker accessible even at the smallest supported width.
        hint.configure(text="改行を除去　Shift＋クリックで改行を残す")
        available = parent.winfo_x() - round(48 * scale)
        if hint.winfo_reqwidth() > available:
            hint.configure(text="Shift＋クリックで改行保持")
        hint.place_forget()
        if hint.winfo_reqwidth() <= available:
            hint.place(in_=parent, anchor="e", x=-round(8 * scale), rely=0.5)
        else:
            # In a narrow side-by-side editor the header has no spare
            # space. Cover the status temporarily, never the input or tools.
            hint.place(in_=status, x=0, rely=0.5, anchor="w", relwidth=1)
            hint.lift()

    button.bind("<Enter>", show_hint)
    button.bind("<Leave>", lambda _event: hint.place_forget())
    button.bind("<Unmap>", lambda _event: hint.place_forget())
    return button


def _insert_align(text_widget: tk.Text, schedule_preview: Callable) -> None:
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


class CommentEditor:
    def __init__(self, root: tk.Tk, scale: float):
        self.root = root
        self.previews = PreviewRunner()
        self.UI_SCALE = scale
        self._comment_dialog_geometry: str | None = None
        self._layout = EditorLayout()
        self._wrap_label = _CHAR_WRAP
        self._active: tk.Toplevel | None = None
        self.formatted = True
        self.read_input: Callable[[], tuple[str, str]] | None = None

    def resume_if_open(self) -> bool:
        """A hidden draft still owns the session, even without a Tk grab."""
        if self._active is None:
            return False
        if self.root.state() == "iconic":
            self.root.deiconify()
        self._active.lift()
        return True

    def _window(self, *, editing: bool) -> tk.Toplevel:
        dialog = tk.Toplevel(self.root)
        p = style.colors(dialog)
        dialog.configure(bg=p.panel)
        dialog.title("コメントを追加" if not editing else "コメント編集")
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

        # A maximized client rectangle is not a useful normal window size.
        def remember_normal(event: tk.Event) -> None:
            if event.widget is dialog and dialog.state() == "normal":
                self._comment_dialog_geometry = dialog.geometry()

        dialog.bind("<Configure>", remember_normal, add="+")
        return dialog

    def _heading(self, dialog: tk.Toplevel, page: int, selection: TextSelection | None,
                 color: str, pad: int) -> tk.StringVar:
        if selection:
            heading = OriginalText(dialog, self.UI_SCALE)
            heading.set_text(selection.text, f"{page + 1} ページ　指摘箇所")
        else:
            heading = ttk.Label(dialog, text=f"{page + 1} ページ　・　位置へのコメント",
                                width=1, style="Heading.TLabel")
        heading.grid(row=0, column=0, sticky="ew", padx=pad, pady=(pad, 8))
        selected = tk.StringVar(dialog, value=color)
        style.color_picker(dialog, selected, self.UI_SCALE).grid(
            row=1, column=0, sticky="w", padx=pad, pady=(0, 8))
        return selected

    def _panes(self, dialog: tk.Toplevel, selection: TextSelection | None,
               initial: CommentPin | None, pad: int) -> tuple[tk.PanedWindow, tk.Text, ttk.Label]:
        """Keep source, wrap mode and preview tied to this one dialog."""
        p = style.colors(dialog)
        toggle = ttk.Button(dialog, text="左右に並べる", width=0, style="Small.TButton")
        toggle.grid(row=1, column=0, sticky="e", padx=pad, pady=(0, 8))
        panes = tk.PanedWindow(dialog, orient="horizontal" if self._layout.side_by_side else "vertical",
                               background=p.line, bd=0, sashwidth=round(6 * self.UI_SCALE),
                               opaqueresize=True)
        panes.grid(row=2, column=0, sticky="nsew", padx=pad)

        editor = ttk.Frame(panes)
        ttk.Label(editor, text="入力", font=(style.FAMILY, 10, "bold")).grid(
            row=0, column=0, sticky="w")
        text_options = dict(wrap=_WRAP_MODES[self._wrap_label], padx=12, pady=10, height=6, width=1, bd=0,
                            font=(style.FAMILY, COMMENT_SIZE), background=p.field, foreground=p.ink, highlightthickness=1,
                            highlightbackground=p.line, highlightcolor=p.accent)
        editor.rowconfigure(1, weight=1)
        editor.columnconfigure(0, weight=1)
        text_widget = tk.Text(editor, undo=True, **text_options)
        bind_ime_text(text_widget)

        insert_buttons = ttk.Frame(editor)
        insert_buttons.grid(row=0, column=1, sticky="e", padx=(4, 0), pady=(2, 4))
        wrap = ttk.Combobox(insert_buttons, state="readonly", values=tuple(_WRAP_MODES),
                            exportselection=False, width=12)
        wrap.set(self._wrap_label)
        wrap.pack(side="left", padx=(0, 6))
        preview_status = ttk.Label(dialog, text=MATH_HINT, foreground=p.muted)
        preview_status.grid(row=3, column=0, sticky="w", padx=pad, pady=(4, 0))
        if selection:
            original = _original_button(insert_buttons, text_widget, selection.text, self.UI_SCALE, preview_status)
            original.pack(side="left", padx=(0, 6))
        align = ttk.Button(insert_buttons, text="align*挿入", width=0, style="Small.TButton")
        align.pack(side="left")
        source_scrollbar = ttk.Scrollbar(editor, orient="vertical", command=text_widget.yview)
        text_widget.configure(yscrollcommand=source_scrollbar.set)
        text_widget.grid(row=1, column=0, columnspan=2, sticky="nsew")
        source_scrollbar.grid(row=1, column=2, sticky="ns")

        preview_frame = ttk.Frame(panes)
        preview_frame.rowconfigure(1, weight=1)
        preview_frame.columnconfigure(0, weight=1)
        ttk.Label(preview_frame, text="プレビュー", font=(style.FAMILY, 10, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        preview_widget = tk.Text(preview_frame, state="disabled", cursor="arrow", **text_options)
        preview_widget.tag_configure("error", foreground=p.error)
        preview_scrollbar = ttk.Scrollbar(
            preview_frame, orient="vertical", command=preview_widget.yview)
        preview_widget.configure(yscrollcommand=preview_scrollbar.set)
        preview_widget.grid(row=1, column=0, columnspan=3, sticky="nsew")
        preview_scrollbar.grid(row=1, column=3, sticky="ns")
        panes.add(editor, stretch="always")
        panes.add(preview_frame, stretch="always")

        self.formatted = initial is None or initial.formatted
        if initial:
            text_widget.insert("1.0", initial.text)
            # Undo in this window must stop at the initial or recovered text.
            text_widget.edit_reset()

        preview = EditorPreview(text_widget, preview_widget, preview_status)

        def schedule_preview(event=None, *, delay: int = 450) -> None:
            if event is not None and not text_widget.edit_modified():
                return  # Tk also emits <<Modified>> when the flag is reset.
            text_widget.edit_modified(False)
            source = text_widget.get("1.0", "end-1c")
            preview.updating()
            self.previews.request(dialog, source, None, preview.show, delay=delay,
                                  formatted=self.formatted)

        # A legacy example is literal until the author explicitly opts in.
        # Keep this control out of the normal editing path.
        if not self.formatted:
            enabled = tk.BooleanVar(dialog, False)

            def apply_styles() -> None:
                self.formatted = enabled.get()
                schedule_preview(delay=0)
                text_widget.focus_set()

            ttk.Checkbutton(preview_frame, text="書式を適用", variable=enabled,
                            command=apply_styles).grid(row=0, column=1, sticky="e", padx=(4, 0))

        def change_wrap(_event) -> None:
            # Reflow in place. Reinserting the draft or rebuilding the preview
            # would disturb undo, the current selection and formula links.
            self._wrap_label = wrap.get()
            for pane in (text_widget, preview_widget):
                pane.configure(wrap=_WRAP_MODES[self._wrap_label])
            wrap.selection_clear()
            text_widget.see("insert")
            text_widget.focus_set()

        align.configure(command=lambda: _insert_align(text_widget, schedule_preview))
        wrap.bind("<<ComboboxSelected>>", change_wrap)
        refresh = ttk.Button(preview_frame, text="再表示", width=0, style="Small.TButton",
                             command=lambda: schedule_preview(delay=0))
        refresh.grid(row=0, column=2, sticky="e", padx=(4, 0), pady=(2, 4))
        self._layout.connect(panes, text_widget, preview_widget, toggle, self.UI_SCALE)
        text_widget.bind("<<Modified>>", schedule_preview)
        dialog.bind("<Destroy>", lambda e: self.previews.cancel(dialog) if e.widget is dialog else None)
        schedule_preview(delay=100)
        return panes, text_widget, preview_status

    def open(self, page: int, existing: CommentPin | None, selection: TextSelection | None,
             color: str, commit: Callable[[str, str], None], remove: Callable[[], None], *,
             paper: tk.Canvas | None = None, scrollbars: tuple[ttk.Scrollbar, ...] = (),
             draft: CommentPin | None = None, on_close: Callable[[], None] | None = None,
             on_color: Callable[[str], None] | None = None) -> None:
        """Own the draft until confirmation, deletion or explicit cancellation."""
        if self.resume_if_open():
            return
        dialog = self._window(editing=existing is not None)
        selection = existing.selection if existing else selection
        initial = draft or existing
        pad = round(18 * self.UI_SCALE)
        selected = self._heading(dialog, page, selection, initial.color if initial else color, pad)
        panes, text_widget, preview_status = self._panes(dialog, selection, initial, pad)
        self.read_input = lambda: (text_widget.get("1.0", "end-1c"), selected.get())

        buttons = ttk.Frame(dialog)
        buttons.grid(row=4, column=0, sticky="ew", padx=pad, pady=(8, pad))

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
            self._layout.remember(panes)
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

        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        # Esc is next to the Japanese IME toggle. Never discard a draft
        # on that keystroke, regardless of which editor control has focus.
        dialog.bind("<Escape>", lambda _event: "break")
        text_widget.bind("<Control-Return>", lambda _event: (save(), "break")[1])
        self._active = dialog
        modal_editor(dialog, text_widget, self.root, paper, scrollbars)
