"""Resizable source editor and non-blocking TeX preview for one comment."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import ImageTk

from packages.review import style
from packages.review.preview import PreviewRunner, insert_parts
from packages.review.record import CommentPin, TextSelection
from packages.review.tkinput import bind_ime_text, modal_while_visible


class CommentEditor:
    def __init__(self, root: tk.Tk, scale: float):
        self.root = root
        self.previews = PreviewRunner()
        self.UI_SCALE = scale
        self._comment_dialog_geometry: str | None = None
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
        dialog.configure(bg=style.PAPER)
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
        heading = f"{page + 1} ページ　・　位置へのコメント"
        if selection:
            excerpt = selection.text.replace("\n", " ")
            heading = f"{page + 1} ページ　・　「" + (excerpt if len(excerpt) <= 32 else excerpt[:32] + "…") + "」"
        pad = round(18 * self.UI_SCALE)
        ttk.Label(dialog, text=heading, width=1, style="Heading.TLabel").grid(
            row=0, column=0, sticky="ew", padx=pad, pady=(pad, 8))
        initial = draft or existing
        selected = tk.StringVar(dialog, value=initial.color if initial else color)
        style.color_picker(dialog, selected, self.UI_SCALE).grid(
            row=1, column=0, sticky="w", padx=pad, pady=(0, 8))
        panes = ttk.Panedwindow(dialog, orient="vertical")
        panes.grid(row=2, column=0, sticky="nsew", padx=pad)

        editor = ttk.Frame(panes, padding=(0, 0, 0, 6))
        ttk.Label(editor, text="入力", font=(style.FAMILY, 10, "bold")).grid(
            row=0, column=0, sticky="w")
        text_options = dict(wrap="word", padx=12, pady=10, height=6, bd=0,
                            font=(style.FAMILY, 11), foreground=style.INK, highlightthickness=1,
                            highlightbackground=style.LINE, highlightcolor=style.TEAL)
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

        ttk.Button(
            editor, text="align*挿入", style="Small.TButton", command=insert_align_template,
        ).grid(row=0, column=0, columnspan=2, sticky="e", padx=(4, 2), pady=(2, 4))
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
        preview_widget.tag_configure("error", foreground="#b00020")
        preview_scrollbar = ttk.Scrollbar(
            preview_frame, orient="vertical", command=preview_widget.yview)
        preview_widget.configure(yscrollcommand=preview_scrollbar.set)
        preview_widget.grid(row=1, column=0, sticky="nsew")
        preview_scrollbar.grid(row=1, column=1, sticky="ns")
        panes.add(editor, weight=3)
        panes.add(preview_frame, weight=2)

        if initial:
            text_widget.insert("1.0", initial.text)
            # Undo in this window must stop at the initial or recovered text.
            text_widget.edit_reset()
        self.read_input = lambda: (text_widget.get("1.0", "end-1c"), selected.get())

        preview_status = ttk.Label(
            dialog,
            text="$...$、\\begin{align}...\\end{align}、align* に対応します。",
            foreground="#555555",
        )
        preview_status.grid(row=3, column=0, sticky="w", padx=pad, pady=(4, 0))
        buttons = ttk.Frame(dialog)
        buttons.grid(row=4, column=0, sticky="ew", padx=pad, pady=(8, pad))

        preview_photos: list[ImageTk.PhotoImage] = []

        def show_preview(parts, error: str | None) -> None:
            # The edit notification can still be waiting in Tk's event queue.
            if text_widget.edit_modified():
                return
            preview_widget.configure(state="normal")
            preview_widget.delete("1.0", "end")
            preview_photos.clear()
            if error:
                preview_widget.insert("end", "TeXエラー:\n" + error, "error")
                preview_status.configure(text="TeXエラーがあります。原文はそのまま保存できます。")
            elif not parts:
                preview_widget.insert("end", "コメントを入力すると、ここに表示結果が出ます。")
                preview_status.configure(text="数式は $...$、align、align* に対応しています。")
            else:
                preview_photos.extend(insert_parts(
                    preview_widget, parts, max(120, preview_widget.winfo_width() - 36)))
                formula_count = sum(part.segment.kind != "text" for part in parts)
                error_count = sum(part.error is not None for part in parts)
                if error_count:
                    preview_status.configure(text=f"TeXエラー {error_count}件（原文は保存可能）")
                else:
                    preview_status.configure(
                        text=f"プレビュー更新済み（数式 {formula_count}件）"
                        if formula_count else "数式は $...$、align、align* に対応しています。")
            preview_widget.configure(state="disabled")

        def schedule_preview(event=None, *, delay: int = 450) -> None:
            if event is not None and not text_widget.edit_modified():
                return  # Tk also emits <<Modified>> when the flag is reset.
            text_widget.edit_modified(False)
            source = text_widget.get("1.0", "end-1c")
            # Invalidate immediately, not at the end of the typing delay.
            # Clear an already displayed old formula as well as late results.
            preview_widget.configure(state="normal")
            preview_widget.delete("1.0", "end")
            preview_widget.configure(state="disabled")
            preview_photos.clear()
            preview_status.configure(text="プレビューを更新中…")
            self.previews.request(dialog, source, 2.5 * self.UI_SCALE, show_preview, delay=delay)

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
