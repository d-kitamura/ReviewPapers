"""Resizable source editor and non-blocking TeX preview for one comment."""

from __future__ import annotations

from collections.abc import Callable
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import ImageTk

from packages.review import style
from packages.review.preview import insert_parts, render_parts
from packages.review.record import CommentPin, TextSelection


def bind_ime_punctuation(widget: tk.Text | ttk.Entry) -> None:
    if widget.tk.call("tk", "windowingsystem") == "win32":
        widget.bind("<KeyPress>", _insert_ime_punctuation)


def _insert_ime_punctuation(event: tk.Event) -> str | None:
    """Prevent a committed Windows IME symbol from invoking an editing key."""
    # Tk 8.6.13 (win/tkWinX.c, HandleIMEComposition) passes the Unicode
    # character as the keycode. U+0021..U+002F overlap VK_PRIOR..VK_HELP,
    # including '.' / VK_DELETE. Real navigation keys carry no such text.
    if 0x21 <= event.keycode <= 0x2F and event.char == chr(event.keycode):
        # Reuse the native insertion binding for each widget so selection
        # replacement, cursor visibility and undo separators stay intact.
        insert = "ttk::entry::Insert" if isinstance(event.widget, ttk.Entry) else "tk::TextInsert"
        event.widget.tk.call(insert, event.widget, event.char)
        return "break"
    return None


def _modal_while_visible(dialog: tk.Toplevel, source: tk.Widget) -> None:
    """Keep the editor modal without blocking Windows' restore command."""
    if dialog.tk.call("tk", "windowingsystem") != "win32":
        dialog.grab_set()
        source.focus_set()
        return

    # Tk 8.6.13 rejects SC_RESTORE for a parent outside the grab tree
    # (Tk ticket ed6c3a). Win+D unmaps the owned dialog before the parent.
    # The toplevel bind tag also sees events from every child widget.
    def on_hide(event: tk.Event) -> None:
        if event.widget is dialog and dialog.grab_current() is dialog:
            dialog.grab_release()

    def on_show(event: tk.Event) -> None:
        if event.widget is dialog and dialog.grab_current() is None:
            dialog.grab_set()
            source.focus_set()

    dialog.bind("<Unmap>", on_hide, add="+")
    dialog.bind("<Map>", on_show, add="+")


class CommentEditor:
    def __init__(self, root: tk.Tk, scale: float):
        self.root = root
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
             draft: CommentPin | None = None, on_close: Callable[[], None] | None = None) -> None:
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
        bind_ime_punctuation(text_widget)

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

        preview_after_id: list[str | None] = [None]
        preview_poll_id: list[str | None] = [None]
        preview_revision = [0]
        preview_photos: list[ImageTk.PhotoImage] = []
        preview_results: queue.Queue[tuple[int, list, str | None]] = queue.Queue()
        dialog_closed = [False]

        def show_preview(parts, error: str | None, revision: int) -> None:
            if dialog_closed[0] or revision != preview_revision[0]:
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

        def render_preview(text: str, revision: int) -> None:
            try:
                preview_results.put((revision, render_parts(text, 2.5 * self.UI_SCALE), None))
            except Exception as exc:
                preview_results.put((revision, [], str(exc)))

        def poll_preview_results() -> None:
            if dialog_closed[0]:
                return
            try:
                while True:
                    revision, parts, error = preview_results.get_nowait()
                    show_preview(parts, error, revision)
            except queue.Empty:
                pass
            preview_poll_id[0] = dialog.after(50, poll_preview_results)

        def start_preview() -> None:
            if preview_after_id[0] is not None:
                dialog.after_cancel(preview_after_id[0])
            preview_after_id[0] = None
            preview_revision[0] += 1
            revision = preview_revision[0]
            source = text_widget.get("1.0", "end-1c")
            preview_status.configure(text="プレビューを更新中…")
            threading.Thread(
                target=render_preview, args=(source, revision), daemon=True).start()

        def schedule_preview(_event=None) -> None:
            if text_widget.edit_modified():
                text_widget.edit_modified(False)
            if preview_after_id[0] is not None:
                dialog.after_cancel(preview_after_id[0])
            preview_after_id[0] = dialog.after(450, start_preview)

        def close_dialog() -> None:
            dialog_closed[0] = True
            if preview_after_id[0] is not None:
                dialog.after_cancel(preview_after_id[0])
            if preview_poll_id[0] is not None:
                dialog.after_cancel(preview_poll_id[0])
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
        ttk.Button(preview_frame, text="再表示", command=start_preview, style="Small.TButton").grid(
            row=0, column=0, columnspan=2, sticky="e", pady=(0, 5))
        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        dialog.bind("<Escape>", lambda _event: close_dialog())
        text_widget.bind("<Control-Return>", lambda _event: (save(), "break")[1])
        text_widget.bind("<<Modified>>", schedule_preview)
        text_widget.edit_modified(False)
        preview_poll_id[0] = dialog.after(50, poll_preview_results)
        preview_after_id[0] = dialog.after(100, start_preview)
        self._active = dialog
        _modal_while_visible(dialog, text_widget)
