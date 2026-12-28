"""Tkinter GUI for placing, editing, and publishing comments on PDF pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from packages.review import APP_NAME, APP_TITLE, __version__, pdfview, record as record_mod, style
from packages.review import decisions, messages, recovery
from packages.review.cancellation import ExportControl
from packages.review.filedrop import WelcomeDrop
from packages.review.errors import UserError
from packages.review.pdfchecks import AmbiguousChecks, UnreadableOutput
from packages.review.revisions import SaveConflict, SaveTargets
from packages.review.reportpdf import ExportProgress, PreparedComments
from packages.review.delivery import ExportStatus
from packages.review.pager import PagePicker
from packages.review.pinlayout import PinLayout
from packages.review.editor import CommentEditor
from packages.review.history import CommentHistory
from packages.review.manipulation import BLUE, PinDrag, RangeHandles
from packages.review.preview import HoverPreview
from packages.review.project import EXTENSION, CheckedOutput, Project
from packages.review.record import COLORS, DEFAULT_COLOR, CommentPin, ReviewRecord, TextSelection
from packages.review.search import Match, match_rects
from packages.review.searchbar import SearchBar
from packages.review.selection import PIN_RADIUS_PT, PageText, Position, pin_positions, selection_anchor
from packages.review.viewstate import ZOOM_LEVELS, ViewState, cache_path, load_local, remember_local

PIN_RADIUS = 10
PAGE_GAP_PX = 16
RESIZE_DEBOUNCE_MS = 150
DRAG_THRESHOLD_PX = 4
CONTROL_MASK = 0x0004
HOME_VERSION = f"バージョン {__version__}"


def configure_windows() -> None:
    """Set process-wide properties before Tk creates its first window."""
    if sys.platform != "win32":
        return
    import ctypes
    # Keep taskbar grouping stable across updates and separate from python.exe.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("d-kitamura.ReviewPapers")
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def detect_os_scale_factor() -> float:
    if sys.platform == "win32":
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForSystem()
            if dpi:
                return dpi / 96.0
        except Exception:
            pass
    return 1.0


class ReviewApp:
    """Edit one manuscript, opened from a PDF, a work file or a crash backup."""

    # Created on demand. A session has at most one search bar and one PDF.
    search: SearchBar | None = None
    _handles: RangeHandles | None = None
    _pin_drag: PinDrag | None = None
    _page_request: tuple[int, int] | None = None
    export_status: ExportStatus | None = None
    _export: ExportControl | None = None

    def __init__(self, root: tk.Tk, *, recovery_folder: Path | None = None):
        self.root = root
        root.title(APP_TITLE)
        self.UI_SCALE = detect_os_scale_factor()
        style.setup(root, self.UI_SCALE)
        width = min(self.px(1040), int(root.winfo_screenwidth() * 0.92))
        height = min(self.px(800), int(root.winfo_screenheight() * 0.86))
        root.geometry(f"{width}x{height}")
        root.minsize(min(self.px(720), width), min(self.px(460), height))
        root.protocol("WM_DELETE_WINDOW", self._close)
        self.project: Project | None = None
        self.work_path: Path | None = None
        self._view_cache: Path | None = None
        self._initial_view: ViewState | None = None
        self.history = CommentHistory()
        self.busy = False
        self.recovery_folder = recovery_folder
        minutes = recovery.minutes(recovery_folder) if recovery_folder else recovery.DEFAULT_MINUTES
        self.interval = tk.IntVar(root, value=minutes)
        self.backup: recovery.BackupWriter | None = None
        self._backup_timer: str | None = None
        self._backup_poll: str | None = None
        self.backup_failed = False
        self._removing_backup = False
        self._cleanup_failed = False
        self.color = DEFAULT_COLOR
        self.editor = CommentEditor(root, self.UI_SCALE)
        self.doc = None
        self.page_index = 0
        self.zoom_percent = 100  # Relative to fit-to-width, not the PDF's physical size.
        self.zoom = 1.0
        self.record: ReviewRecord | None = None
        self.page_layout: list[dict] = []
        self._photos: dict[int, ImageTk.PhotoImage] = {}
        self._rendered_bounds: dict[int, tuple[int, int, int, int]] = {}
        self._pointer: tuple[int, int] | None = None
        self._resize_after_id: str | None = None
        self._deferred_layout = False
        self._layout_width = 0
        self._drag_start: tuple[int, int] | None = None
        self._is_dragging = False
        self._text_page: int | None = None
        self._page_text: PageText | None = None
        self._selection_start: Position | None = None
        self._selection_end: Position | None = None
        self._selection: TextSelection | None = None
        self._highlight_photos: dict[int, list[ImageTk.PhotoImage]] = {}
        self._pin_layout = PinLayout()
        self._pin_items: dict[int, list[int]] = {}
        # Canvas IDs are local to the current drawing, never part of the .rps.
        self._comment_items: dict[int, CommentPin] = {}
        self._selection_photos: list[ImageTk.PhotoImage] = []
        self.comment_window: tk.Toplevel | None = None
        self._welcome()

    @property
    def dirty(self) -> bool:
        return self.history.dirty

    def px(self, value: int) -> int:
        return round(value * self.UI_SCALE)

    def _welcome(self) -> None:
        self.home = ttk.Frame(self.root, padding=(self.px(54), self.px(32)))
        self.home.place(relx=0.5, rely=0.5, anchor="center")
        style.paper_icon(self.home, self.UI_SCALE).pack()
        ttk.Label(self.home, text=APP_NAME, font=("Segoe UI", 24, "bold")).pack(pady=(6, self.px(24)))
        self.open_button = ttk.Button(self.home, text="PDFを開く", width=30,
                                      style="Primary.TButton", command=self._open)
        self.open_button.pack(fill="x")
        self.resume_button = ttk.Button(self.home, text="途中から再開", command=self._resume)
        self.resume_button.pack(fill="x", pady=(self.px(10), 0))
        self.status = ttk.Label(self.home, text=HOME_VERSION, style="Muted.TLabel", anchor="center")
        self.status.pack(pady=(self.px(16), 0))
        self.actions = [self.open_button, self.resume_button]
        self.root.bind("<Control-o>", lambda _: self._open())
        self.drop = WelcomeDrop(self.home, self._drop)
        self.open_button.focus_set()

    def _backup_settings(self, parent: tk.Widget) -> ttk.Menubutton:
        button = ttk.Menubutton(parent)
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu, text=f"自動バックアップ　{self.interval.get()}分")

        def select() -> None:
            value = self.interval.get()
            button.configure(text=f"自動バックアップ　{value}分")
            if self.recovery_folder:
                try:
                    recovery.set_minutes(self.recovery_folder, value)
                except OSError as exc:
                    messagebox.showwarning("自動バックアップ", f"今回のみ設定を変更します。\n{exc}",
                                           parent=self.root)
            self._schedule_backup()

        for minutes in recovery.INTERVALS:
            menu.add_radiobutton(label=f"{minutes}分ごと", variable=self.interval,
                                 value=minutes, command=select)
        return button

    def offer_recovery(self) -> None:
        if not self.recovery_folder or self.project or self.busy:
            return
        try:
            paths = recovery.candidates(self.recovery_folder)
        except OSError as exc:
            messagebox.showwarning("バックアップを確認できません", str(exc), parent=self.root)
            return
        for path in paths:
            session = recovery.Session(path)
            try:
                session.acquire()
            except (OSError, ValueError):
                continue  # Another instance is still using this manuscript.
            keep_lock = False
            try:
                latest = session.latest()
                if latest is None:
                    continue
                stamp = datetime.fromtimestamp(latest.stat().st_mtime)
                hint = "書き込み中に中断されました。復元できる最新の記録を確認します。\n" if latest != session.state else ""
                choice = messagebox.askyesnocancel(
                    "自動バックアップから復元",
                    f"{session.title()}　{stamp:%Y/%m/%d %H:%M}\n{hint}前回の添削を復元しますか？\n\n"
                    "はい　原稿とコメント、入力中の下書きを開く\n"
                    "いいえ　このバックアップを破棄する\n"
                    "キャンセル　次回起動時まで保留する", parent=self.root)
                if choice is False:
                    if messagebox.askyesno("バックアップの破棄", "このバックアップを削除しますか？",
                                           parent=self.root, default="no"):
                        session.discard()
                    continue
                if choice is None:
                    continue
                keep_lock = True
            except (OSError, ValueError) as exc:
                messagebox.showwarning("バックアップを確認できません", str(exc), parent=self.root)
                continue
            finally:
                if not keep_lock:
                    session.release()
            # Keep the original backup locked through the read and the entire
            # recovered session. A failed restore remains available for retry.
            def restore(snapshot: recovery.Snapshot) -> None:
                self._start(snapshot.project, imported=True, recovered=session)
                if session.fell_back:
                    messagebox.showwarning("前回分を復元しました",
                                           "最新の記録が不完全なため、その前の記録を復元しました。"
                                           "コメントと下書きをご確認ください。", parent=self.root)
                draft = snapshot.draft
                if draft:
                    pin = next((p for p in self.record.comments if p.id == draft.id), None)
                    self._open_comment_dialog(draft.page, draft.pdf_x, draft.pdf_y, pin,
                                              selection=draft.selection, draft=draft)

            self._run("バックアップを復元中…", session.read, restore, on_error=session.release)
            return

    def _schedule_backup(self) -> None:
        if self.backup is None:
            return
        if self._backup_timer:
            self.root.after_cancel(self._backup_timer)
        self._backup_timer = self.root.after(self.interval.get() * 60_000, self._periodic_backup)

    def _periodic_backup(self) -> None:
        self._backup_timer = None
        self._schedule_backup()
        if not self.busy:
            self._checkpoint()

    def _checkpoint(self) -> None:
        if self.backup is None:
            return
        draft = None
        if self.editor.read_input:
            text, color = self.editor.read_input()
            candidate = replace(self._editing_pin, text=text, color=color)
            if candidate != self._editing_pin and (self._editing_existing or text):
                draft = candidate
        snapshot = (recovery.Snapshot.capture(self.project, self._current_view(), draft)
                    if self.dirty or draft else None)
        if not self.backup.submit(snapshot):
            return
        self._removing_backup = snapshot is None
        if not self._backup_poll:
            self._backup_poll = self.root.after(120, self._check_backup)

    def _check_backup(self) -> None:
        future = self.backup.pending
        if not future.done():
            self._backup_poll = self.root.after(120, self._check_backup)
            return
        self._backup_poll = None
        self.backup_failed = future.exception() is not None
        self._cleanup_failed = self.backup_failed and self._removing_backup
        self._save_indicator()

    def _bind_history(self, window: tk.Toplevel | tk.Tk) -> None:
        # Each toplevel has its own bind tag. Text widgets in the modal editor
        # keep Tk's native text-level Undo and Redo bindings.
        window.bind("<Control-z>", lambda _: self._move_history(False))
        window.bind("<Control-y>", lambda _: self._move_history(True))
        window.bind("<Control-Shift-Z>", lambda _: self._move_history(True))

    def _move_history(self, redo: bool) -> str:
        if self.busy or self._drag_start is not None or self.editor.resume_if_open():
            return "break"
        if self.history.move(self.record.comments, redo=redo):
            if self._selection:
                self._clear_selection()
            self._changed()
            self._checkpoint()
        return "break"

    def _edit_menu(self, parent: tk.Widget) -> ttk.Menubutton:
        def update() -> None:
            for index, redo in enumerate((False, True)):
                menu.entryconfigure(index, state="normal" if self.history.available(redo) else "disabled")

        button = ttk.Menubutton(parent, text="編集")
        menu = tk.Menu(button, tearoff=False, postcommand=update)
        menu.add_command(label="元に戻す", accelerator="Ctrl+Z", command=lambda: self._move_history(False))
        menu.add_command(label="やり直す", accelerator="Ctrl+Y", command=lambda: self._move_history(True))
        button.configure(menu=menu)
        return button

    def _drop(self, path: Path | None) -> None:
        if self.busy or self.project is not None:
            return
        if path is None or path.suffix.lower() not in (".pdf", EXTENSION) or path.is_dir():
            messagebox.showwarning("ファイルを開けません",
                                   "PDF または .rps ファイルを1つだけドロップしてください。",
                                   parent=self.root)
            return
        if path.suffix.lower() == ".pdf":
            self._read_pdf(path)
        else:
            self._read_work(path)

    def _open(self) -> None:
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title="原稿PDFを開く",
                                          filetypes=[("PDF", "*.pdf")])
        if path:
            self._read_pdf(Path(path))

    def _read_pdf(self, path: Path) -> None:
        self._run("PDFを読み込み中…", lambda: Project.from_pdf(path), self._start)

    def _resume(self) -> None:
        if self.busy:
            return
        name = filedialog.askopenfilename(
            parent=self.root, title="途中から再開",
            filetypes=[("ReviewPapers 作業ファイル", "*" + EXTENSION), ("旧版のコメント", "*.json")])
        if not name:
            return
        path = Path(name)
        if path.suffix.lower() == ".json":
            # Never follow a path supplied by an imported JSON file.
            pdf = filedialog.askopenfilename(parent=self.root, title="旧版の記録に対応する原稿PDFを選択",
                                             initialdir=path.parent, filetypes=[("PDF", "*.pdf")])
            if not pdf:
                return

            def import_legacy():
                record = record_mod.load_record(str(path))
                if record is None:
                    raise FileNotFoundError(path)
                return Project.from_pdf(Path(pdf), record)

            self._run("コメントを読み込み中…", import_legacy,
                      lambda project: self._start(project, imported=True))
        else:
            self._read_work(path)

    def _read_work(self, path: Path) -> None:
        self._run("作業ファイルを読み込み中…", lambda: Project.load(path),
                  lambda project: self._start(project, path), reading_work=True)

    def _start(self, project: Project, path: Path | None = None, *, imported=False,
               recovered: recovery.Session | None = None) -> None:
        self.doc = project.open_document()
        self.project = project
        self.record = project.record
        self.work_path = path
        self._view_cache = cache_path(path) if path else None
        # A local reading session can be more recent than the last explicit
        # save. Other machines use the snapshot carried by the work file.
        for view in (load_local(self._view_cache), project.view):
            if view and view.page < len(self.doc):
                self._initial_view = view
                self.zoom_percent = view.zoom
                break
        if project.repaired:
            self.work_path = None
            self._view_cache = None
            messagebox.showinfo("選択範囲を補正しました",
                                "ページ端や特殊な座標単位の影響を受けた選択範囲を、原稿と照合して補正しました。"
                                "内容を確認し、別名で途中保存してください。元のファイルは変更していません。",
                                parent=self.root)
        self.history = CommentHistory(imported=imported or project.repaired)
        if self.recovery_folder:
            self.backup = recovery.BackupWriter(self.recovery_folder, recovered)
            self._schedule_backup()
        if self.record.comments:
            self.color = self.record.comments[-1].color
        self.home.destroy()
        self.root.unbind("<Control-o>")
        self.root.bind("<Control-s>", lambda _: self._save())
        self.root.bind("<Control-Shift-S>", lambda _: self._save(choose=True))
        self._bind_history(self.root)
        self._workspace()
        self._refresh()
        if imported and not recovered:
            self._checkpoint()

    def _workspace(self) -> None:
        top = ttk.Frame(self.root, padding=(self.px(16), self.px(12)))
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        title = ttk.Label(top, text=self.record.pdf_relpath, width=1, style="Heading.TLabel")
        title.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.save_status = ttk.Label(top, width=1, style="Muted.TLabel")
        self.save_status.grid(row=1, column=0, sticky="ew", padx=(0, 10))
        self.list_button = ttk.Button(top, command=self._show_comment_window)
        save = ttk.Button(top, text="途中保存", command=self._save)
        publish = ttk.Button(top, text="コメント付きPDFを発行",
                             command=self._publish, style="Primary.TButton")
        find = ttk.Button(top, text="検索", width=5, command=self._open_search)
        # Keep one-click publication. The adjacent menu changes only this
        # export, not the project or the next click on the primary button.
        options = ttk.Menubutton(top, style="Publish.TMenubutton", width=0, takefocus=True)
        menu = tk.Menu(options, tearoff=False)
        menu.add_command(label="2アップ（左に原稿・右にコメント）", command=self._publish)
        menu.add_command(label="従来形式（原稿の次にコメント）",
                         command=lambda: self._publish(two_up=False))
        options.configure(menu=menu)
        self.actions = [self._edit_menu(top), find, self.list_button, save, publish, options]
        for column, button in enumerate(self.actions, 1):
            gap = 1 if button is options else self.px(8)
            button.grid(row=0, column=column, rowspan=2, padx=(gap, 0), sticky="ns")

        # A filename's remaining column can be just a few pixels wide.
        # Give a failed backup a full row, independent of the normal status.
        self.backup_warning = tk.Label(top, bg="#FFF0D6", fg="#853500", anchor="w",
                                       justify="left", padx=8, pady=4, wraplength=self.px(540))
        self.backup_warning.grid(row=2, column=0, columnspan=len(self.actions) + 1,
                                 sticky="ew", pady=(self.px(6), 0))
        self.backup_warning.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 24)))
        self.backup_warning.grid_remove()

        footer = ttk.Frame(self.root, padding=(self.px(16), self.px(8)))
        footer.pack(side="bottom", fill="x")
        for label, direction in [("‹", -1), ("›", 1)]:
            arrow = ttk.Button(footer, text=label, width=2, style="Small.TButton",
                               command=lambda d=direction: self._scroll_to_page(d))
            arrow.pack(side="left")
            self.actions.append(arrow)
            if direction == -1:
                self.picker = PagePicker(footer, len(self.doc), self._go_to_page)
                self.picker.pack(side="left", padx=4)
                self.page_label = self.picker.display
                self.actions.append(self.page_label)
                self.root.bind("<Control-g>", self._choose_page)
        self.zoom_label = ttk.Button(footer, text="100%", width=6, style="Small.TButton",
                                     command=lambda: self._zoom_center(100))
        self.zoom_label.pack(side="left", padx=self.px(12))
        settings = self._backup_settings(footer)
        settings.pack(side="right", padx=(self.px(10), 0))
        self.actions.append(settings)
        # Only one footer message occupies this slot. Leave the canvas size
        # unchanged while an export runs or the completion actions are visible.
        slot = ttk.Frame(footer)
        slot.pack(side="right", fill="both", expand=True, padx=(10, 0))
        slot.columnconfigure(0, weight=1)
        slot.rowconfigure(0, weight=1)
        self.status = ttk.Label(slot, style="Muted.TLabel", width=1, anchor="e")
        self.status.grid(row=0, column=0, sticky="ew")
        slot.bind("<Configure>", self._fit_hint)
        self.export_status = ExportStatus(slot, self.UI_SCALE, self._cancel_export)
        self.export_status.grid(row=0, column=0, sticky="ew")
        self.export_status.grid_remove()
        self._hint()

        body = tk.Frame(self.root, background=style.CANVAS, padx=self.px(16), pady=self.px(10))
        self._body = body
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(body, bg=style.CANVAS, highlightthickness=0, cursor="arrow")
        self._preview = HoverPreview(self.canvas, self.UI_SCALE, self.editor.previews)
        self.root.bind("<FocusOut>", lambda _: self._preview.hide(), add="+")
        self.vsb = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.hsb = ttk.Scrollbar(body, orient="horizontal", command=self.canvas.xview)
        # Use pixel increments so zooming does not snap to a 20-pixel scroll grid.
        self.canvas.configure(yscrollcommand=self._on_canvas_yscroll,
                              xscrollcommand=self._on_canvas_xscroll,
                              xscrollincrement=1, yscrollincrement=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, sticky="ns", padx=(self.px(8), 0))
        self.canvas.bind("<ButtonPress-1>", self._on_canvas_button_press)
        self.canvas.bind("<B1-Motion>", self._on_canvas_b1_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_button_release)
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<Enter>", self._on_hover)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.canvas.bind("<Button-4>", self._on_mousewheel)
            self.canvas.bind("<Button-5>", self._on_mousewheel)
        self.root.bind("<Control-f>", lambda _: self._open_search())
        # Windows Tk can label a committed IME 'r' (U+0072) as VK_F3.
        # An actual function key, unlike that character, carries no text.
        self.root.bind("<F3>", lambda e: None if e.char else self._step_search(1))
        self.root.bind("<Shift-F3>", lambda e: None if e.char else self._step_search(-1))
        self.root.bind("<Escape>", self._escape, add="+")
        self.canvas.bind("<FocusOut>", self._cancel_gesture, add="+")
        self.root.bind("<Control-0>", lambda _: self._zoom_center(100))
        for key in ("plus", "equal", "KP_Add"):
            self.root.bind(f"<Control-{key}>", lambda _: self._zoom_center(self._next_zoom(1)))
        for key in ("minus", "KP_Subtract"):
            self.root.bind(f"<Control-{key}>", lambda _: self._zoom_center(self._next_zoom(-1)))
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        # A native Windows popup can replay the dismissing click to the canvas.
        # Keep this one-action menu inside Tk and own the entire outside press.
        self._selection_menu = ttk.Button(self.canvas, text="コメントをつける",
                                          cursor="arrow", command=self._comment_selection)
        self._selection_menu.bind("<ButtonPress>", self._on_menu_press)
        self._selection_menu.bind("<Escape>", self._escape)
        self._selection_menu.bind("<Return>", lambda _: self._comment_selection())
        self._selection_menu.bind("<Shift-Left>", lambda _: self._step_selection(-1))
        self._selection_menu.bind("<Shift-Right>", lambda _: self._step_selection(1))
        self._selection_menu.bind("<FocusOut>", lambda _: self._clear_selection())
        if self.root.tk.call("tk", "windowingsystem") == "win32":
            self.root.bind("<Unmap>", self._on_workspace_hidden, add="+")

    def _open_search(self) -> str:
        if self.search is None:
            self.search = SearchBar(self, self._body)
        return self.search.show()

    def _step_search(self, direction: int) -> str:
        return self.search.step(direction) if self.search else self._open_search()

    def _show_search_hit(self, hit: Match, *, jump: bool) -> None:
        # The find outline is strictly a canvas overlay. It never participates
        # in hit testing, comment numbering, backup, .rps or PDF generation.
        self.canvas.delete("search")
        page = hit.source.page
        if page >= len(self.page_layout):
            return
        layout = self.page_layout[page]
        color = "#006DB3"
        width = max(2, self.px(2))
        if hit.source.pin_id:
            self._place_page(page)
            center = self._pin_layout.centers.get(hit.source.pin_id)
            if center is None:
                return
            x = layout["x0"] + center[0] * self.zoom
            y = layout["y0"] + center[1] * self.zoom
            radius = self._pin_radius(hit.source.number) + self.px(4)
            self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                    outline=color, width=width, tags="search")
        else:
            rects = match_rects(self.doc[page], hit)
            if not rects:
                return
            for rect in rects:
                x0, y0, x1, y1 = (value * self.zoom for value in rect)
                self.canvas.create_rectangle(
                    layout["x0"] + x0 - 1, layout["y0"] + y0 - 1,
                    layout["x0"] + x1 + 1, layout["y0"] + y1 + 1,
                    outline=color, width=width, tags="search")
            x0, y0, x1, y1 = rects[0]
            # For a hit wider than the viewport, show the start of the phrase.
            x = layout["x0"] + x0 * self.zoom + min(
                (x1 - x0) * self.zoom / 2, self.canvas.winfo_width() * 0.42)
            y = layout["y0"] + (y0 + y1) * self.zoom / 2
        if jump:
            self._preview.hide()
            self._scroll_to_point(x, y)

    def _scroll_to_point(self, x: float, y: float, *, margin: int | None = None) -> None:
        width = self.canvas.winfo_width()
        extent = max(width, max(box["width"] for box in self.page_layout))
        total_height = self.page_layout[-1]["y0"] + self.page_layout[-1]["height"]
        above = self.canvas.winfo_height() / 2 if margin is None else margin
        self.canvas.xview_moveto((x - width / 2) / extent)
        self.canvas.yview_moveto((y - above) / total_height)
        self._update_current_page_label(self.canvas.yview()[0])
        # A search result must be clickable immediately, before Tk posts
        # the asynchronous scrollbar notifications for this jump.
        self._render_visible_pages()

    def _on_workspace_hidden(self, event: tk.Event) -> None:
        # A temporary selection button also uses a local grab. Dismiss it
        # when Windows minimizes the manuscript, even if FocusOut was missed.
        if event.widget is self.root:
            if self._selection_menu.winfo_manager():
                self._clear_selection()
            elif self._drag_start is not None:
                self._cancel_gesture()

    def _message(self, text: str) -> None:
        if self.export_status:
            self.export_status.grid_remove()
        self.status.configure(text=text)

    def _fit_hint(self, _event=None) -> None:
        if (not self.busy and not self._selection and not self._pin_drag
                and not self.export_status.winfo_manager()):
            self._hint()

    def _hint(self) -> None:
        if self.export_status and self.export_status.pdf:
            self.export_status.grid()
            return
        hint = "クリックで追加　ドラッグで選択"
        if self.export_status and self.status.master.winfo_width() >= self.px(515):
            hint += "　丸数字・色付き範囲で編集　Ctrl＋ホイールでズーム"
        self._message(hint)

    def _refresh(self) -> None:
        self.list_button.configure(text=f"コメント一覧  {len(self.record.comments)}")
        self.root.title(f"{'* ' if self.dirty else ''}{self.record.pdf_relpath}  —  {APP_TITLE}")
        self._save_indicator()
        self._refresh_comment_tree()

    def _save_indicator(self) -> None:
        if self.backup_failed:
            warning = ("古いバックアップを削除できません。次回起動時に内容をご確認ください。"
                       if self._cleanup_failed else "自動バックアップ失敗　コメントを確定し、［途中保存］で保存してください。")
            self.backup_warning.configure(text=warning)
            self.backup_warning.grid()
        else:
            self.backup_warning.grid_remove()
        if self.dirty:
            status = "未保存の変更があります"
        elif self.work_path:
            status = f"保存済み　{self.work_path.name}"
        else:
            status = "新規の添削"
        self.save_status.configure(text=status, foreground="#A04A0A"
                                   if self.dirty or self.backup_failed else style.MUTED)

    def _save(self, *, choose=False, close_after=False, copy_of: Path | None = None,
              targets: SaveTargets | None = None) -> None:
        if self.busy or self.editor.resume_if_open():
            return
        path = self.work_path
        if not path or choose:
            stem = copy_of.stem + "_別名" if copy_of else Path(self.record.pdf_relpath).stem
            if not copy_of and self.project.repaired:
                stem += "_補正"
            name = filedialog.asksaveasfilename(
                parent=self.root, title="原稿とコメントを途中保存", initialfile=stem + EXTENSION,
                defaultextension=EXTENSION, filetypes=[("ReviewPapers 作業ファイル", "*" + EXTENSION)])
            if not name:
                return
            path = Path(name)

        # Snapshot the actual Tk viewport here, before the worker starts.
        self.project.view = self._current_view()

        targets = targets or SaveTargets()

        def write():
            try:
                expected = self.project.save_baseline(path) or targets.baseline(path)
            except SaveConflict as exc:
                return exc
            except OSError:
                return SaveConflict("保存先の状態を確認できませんでした。")
            try:
                self.project.save(path, expected=expected)
            except (OSError, SaveConflict, ValueError) as exc:
                return exc

        def saved(conflict):
            if isinstance(conflict, ValueError):
                messagebox.showerror("作業ファイルを保存できませんでした",
                                     messages.save_notice(conflict, pdf=False).message, parent=self.root)
                return
            if isinstance(conflict, OSError):
                choice = self._decision(decisions.save_problem, messages.save_notice(conflict, pdf=False))
                if choice == "retry":
                    self._run("作業ファイルを保存中…", write, saved)
                elif choice == "copy":
                    self._save(choose=True, close_after=close_after, copy_of=path, targets=targets)
                return
            if isinstance(conflict, SaveConflict):
                if self._decision(decisions.save_copy, str(conflict)):
                    self._save(choose=True, close_after=close_after, copy_of=path, targets=targets)
                return
            self.work_path = path
            self._view_cache = cache_path(path)
            self.history.mark_saved()
            self._checkpoint()
            self._refresh()
            if close_after:
                self._close()

        self._run("作業ファイルを保存中…", write, saved)

    def _decision(self, ask, data):
        # Win+D may temporarily release the grab. No other edit, save or
        # taskbar close may invalidate the prepared comments during the choice.
        self.busy = True
        try:
            return ask(self.root, data)
        finally:
            self.busy = False

    def _cancel_export(self) -> None:
        if self._export is not None and self._export.request():
            self.export_status.cancelling()

    def _publish(self, *, two_up: bool = True, copy_of: Path | None = None,
                 prepared: PreparedComments | None = None, targets: SaveTargets | None = None) -> None:
        if self.busy or self.editor.resume_if_open():
            return
        if self.export_status:
            self.export_status.clear()
            self._hint()
        layout = "2アップ" if two_up else "従来形式"
        prefix = "添削結果_2アップ_" if two_up else "添削結果_"
        suggested = (copy_of.stem + "_別名.pdf" if copy_of else prefix + self.record.pdf_relpath)
        name = filedialog.asksaveasfilename(
            parent=self.root, title=f"コメント付きPDFの保存先を選択（{layout}）", defaultextension=".pdf",
            initialfile=suggested, initialdir=str(copy_of.parent) if copy_of else None,
            filetypes=[("PDF", "*.pdf")])
        if not name:
            return
        path = Path(name).absolute()
        targets = targets or SaveTargets()

        def start(approved=None, overwrite=None):
            # Reuse only an accepted typesetting plan. Permission to replace a
            # checked copy never carries over to another path or another retry.
            events = queue.SimpleQueue()
            control = ExportControl()

            def publish():
                try:
                    with control.active():
                        try:
                            expected = targets.baseline(path)
                        except OSError:
                            return SaveConflict("保存先の状態を確認できませんでした。")
                        return self.project.publish(path, two_up=two_up, approved=approved,
                                                    expected=expected, overwrite=overwrite, progress=events.put)
                except (OSError, SaveConflict, UnreadableOutput, UserError) as exc:
                    return exc
                except Exception as exc:
                    # Native MuPDF errors are not necessarily Python OSErrors.
                    if messages.space_error(exc):
                        return exc
                    raise

            self._run("PDFを発行中…", publish, lambda result: finish(result, approved),
                      progress=events, control=control)

        def finish(result, approved):
            if isinstance(result, CheckedOutput):
                choice = self._decision(decisions.checked_pdf, result.count)
                if choice == "copy":
                    self._publish(two_up=two_up, copy_of=path, prepared=result.prepared, targets=targets)
                elif choice == "overwrite":
                    start(result.prepared, result.revision)
                return
            if isinstance(result, (SaveConflict, AmbiguousChecks)):
                if self._decision(decisions.publish_copy, str(result)):
                    self._publish(two_up=two_up, copy_of=path, prepared=approved, targets=targets)
                return
            if isinstance(result, UserError):
                notice = messages.publish_notice(result)
                messagebox.showerror(notice.title, notice.message, parent=self.root)
                return
            if isinstance(result, Exception):
                choice = self._decision(decisions.save_problem, messages.save_notice(result, pdf=True))
                if choice == "copy":
                    self._publish(two_up=two_up, copy_of=path, prepared=approved, targets=targets)
                elif choice == "retry":
                    start(approved)
                return
            if isinstance(result, PreparedComments):
                action, pin_id = self._decision(decisions.check_math, result.issues)
                if action == "edit":
                    self._edit_pin(pin_id)
                elif action == "publish":
                    start(result)
                return
            # Only a completed atomic replacement makes this path actionable.
            if self.export_status:
                self.export_status.finished(path)
                self.export_status.grid()

        start(prepared)

    def _close(self) -> None:
        # Windows may send WM_CLOSE from the taskbar while the grab is released.
        if self.busy or self.editor.resume_if_open():
            return
        if self.dirty:
            choice = messagebox.askyesnocancel(
                "途中保存", "編集を再開できるように、作業ファイルを保存して終了しますか？\n"
                "「いいえ」を選ぶと、未保存の変更は失われます。発行済みのPDFは残ります。",
                parent=self.root)
            if choice is None:
                return
            if choice:
                self._save(close_after=True)
                return
        if self.doc is not None:
            if self.work_path and self._view_cache:
                remember_local(self._view_cache, self._current_view())
            self.doc.close()
        if self.backup:
            for timer in (self._backup_timer, self._backup_poll):
                if timer:
                    self.root.after_cancel(timer)
            try:
                self.backup.close()
            except OSError as exc:
                messagebox.showwarning("自動バックアップを削除できません", str(exc), parent=self.root)
        self.root.destroy()

    def _run(self, message: str, operation: Callable, on_success: Callable,
             *, on_error: Callable | None = None, reading_work: bool = False,
             progress: queue.SimpleQueue[ExportProgress] | None = None,
             control: ExportControl | None = None) -> None:
        """Pause edits while a worker owns the project. Only Tk polls the queue."""
        if self.busy:
            return
        if self.project is not None:
            self._cancel_gesture()
            self.picker.cancel()
        self.busy = True
        for button in self.actions:
            button.state(["disabled"])
        self._export = control
        if progress is not None:
            self._preview.hide()
            # Search may have scheduled a full layout just before Publish.
            # Do not let it starve the Cancel button while the worker runs.
            if self._resize_after_id is not None:
                self.root.after_cancel(self._resize_after_id)
                self._resize_after_id = None
                self._deferred_layout = True
            self.export_status.progress(ExportProgress(message))
            self.export_status.grid()
        else:
            self._message(message)
        self.root.configure(cursor="watch")
        results = queue.SimpleQueue()

        def worker():
            try:
                results.put((operation(), None))
            except Exception as exc:
                results.put((None, exc))

        def poll():
            if progress is not None:
                # Fast pages can finish between two frames. Paint the latest
                # status only; never hold back the real completion for animation.
                latest = None
                try:
                    while True:
                        latest = progress.get_nowait()
                except queue.Empty:
                    if latest is not None and not (control and control.cancelled):
                        self.export_status.progress(latest)
            try:
                result, error = results.get_nowait()
            except queue.Empty:
                self.root.after(60, poll)
                return
            self._export = None
            if progress is not None:
                self.export_status.clear()
                if self._deferred_layout:
                    self._deferred_layout = False
                    self._on_canvas_configure(None)
            self.busy = False
            self.root.configure(cursor="")
            for button in self.actions:
                button.state(["!disabled"])
            if self.project:
                self._hint()
            else:
                self.status.configure(text=HOME_VERSION)
            # Only restore editing once the worker has released the document
            # and its temporary file. A queued confirmation may now be stale.
            if control and control.cancelled:
                self._message("PDFの発行をキャンセルしました")
                return
            try:
                if error:
                    raise error
                on_success(result)
            except Exception as exc:
                if on_error:
                    on_error()
                notice = (messages.publish_notice(exc) if progress is not None
                          else messages.read_notice(exc, work=reading_work))
                messagebox.showerror(notice.title, notice.message, parent=self.root)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(60, poll)

    def _next_zoom(self, steps: int) -> int:
        index = ZOOM_LEVELS.index(self.zoom_percent) + steps
        return ZOOM_LEVELS[max(0, min(index, len(ZOOM_LEVELS) - 1))]

    def _current_view(self) -> ViewState | None:
        if not self.page_layout:
            return self._initial_view
        # The top edge stays stable when the horizontal scrollbar appears.
        # In a page gap use a small negative offset from the upcoming page.
        top = self.canvas.canvasy(0)
        page = next((i for i, box in enumerate(self.page_layout)
                     if box["y0"] + box["height"] > top), len(self.page_layout) - 1)
        x, y = self._page_point(self.canvas.winfo_width() // 2, 0, page)
        return ViewState(page, x, y, self.zoom_percent)

    def _zoom_center(self, percent: int) -> None:
        self._zoom_at(percent, self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2)

    def _zoom_at(self, percent: int, x: int, y: int) -> None:
        if (not self.page_layout or self._drag_start is not None
                or self._selection or self.busy or percent == self.zoom_percent):
            return
        self.zoom_percent = percent
        self._rebuild_page_layout((x, y))

    def _rebuild_page_layout(self, anchor: tuple[int, int] | None = None) -> None:
        width = self.canvas.winfo_width()
        if width <= 2:
            return
        # Preserve the actual page point under the mouse. Using a fraction of
        # the entire document would also scale the fixed gaps between pages.
        restoring = not self.page_layout and self._initial_view is not None
        if restoring:
            view = self._initial_view
            self._initial_view = None
            page, pdf_x, pdf_y = view.page, view.x, view.y
            x, y = width // 2, 0
        elif self.page_layout:
            x, y = anchor or (width // 2, self.canvas.winfo_height() // 2)
            page = self._page_at_canvas_y(self.canvas.canvasy(y))
            if page is None:
                page = self.page_index
            pdf_x, pdf_y = self._page_point(x, y, page)
        else:
            page = None

        self._layout_width = width
        self._clear_selection()
        if self._pin_drag:
            self._hint()
        self._drag_start = self._pin_drag = self._handles = None
        self._is_dragging = False
        gap = self.px(PAGE_GAP_PX)
        self.canvas.delete("all")
        self._photos.clear()
        self._rendered_bounds.clear()
        self._page_request = None
        self.page_layout.clear()
        sizes = [pdfview.page_size_pt(self.doc, i) for i in range(len(self.doc))]
        scaled_width = round((width - 2) * self.zoom_percent / 100)
        extent = max(width, scaled_width)
        self.zoom = scaled_width / max(w for w, h in sizes)
        top = 0
        for w, h in sizes:
            page_width, height = round(w * self.zoom), round(h * self.zoom)
            self.page_layout.append({"x0": (extent - page_width) // 2, "y0": top,
                                     "width": page_width, "height": height})
            top += height + gap
        total_height = top - gap
        self.zoom_label.configure(text=f"{self.zoom_percent}%")
        if extent > width:
            self.hsb.grid(row=1, column=0, sticky="ew", pady=(self.px(6), 0))
        else:
            self.hsb.grid_remove()
        self.canvas.configure(scrollregion=(0, 0, extent, total_height))
        if page is not None:
            box = self.page_layout[page]
            if restoring:
                # A negative offset represents the fixed gap above a page.
                # Only restore within this page, even for hand-edited metadata.
                pdf_y = max(-gap / self.zoom, min(pdf_y, box["height"] / self.zoom))
            self.canvas.xview_moveto((box["x0"] + pdf_x * self.zoom - x) / extent)
            self.canvas.yview_moveto((box["y0"] + pdf_y * self.zoom - y) / total_height)
        self._render_visible_pages(layout_changed=True)
        self._update_current_page_label(self.canvas.yview()[0])

    def _render_visible_pages(self, *, layout_changed: bool = False) -> None:
        if self._export is not None:
            self._deferred_layout = True
            return
        updated = set()
        # Bound the bitmap size in BOTH directions, including on a large
        # monitor at 400%. The margin lets small scrolls reuse the last crop.
        left, top = int(self.canvas.canvasx(0)), int(self.canvas.canvasy(0))
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        visible = {i for i, box in enumerate(self.page_layout)
                   if box["y0"] + box["height"] >= top - height / 2
                   and box["y0"] <= top + height * 1.5}
        for i in self._photos.keys() - visible:
            self.canvas.delete(f"page-{i}")
            del self._photos[i], self._rendered_bounds[i]
        for i in sorted(visible):
            box = self.page_layout[i]
            x, y = left - box["x0"], top - box["y0"]
            if i in self._rendered_bounds:
                x0, y0, x1, y1 = self._rendered_bounds[i]
                if (x0 <= max(0, x) and y0 <= max(0, y)
                        and x1 >= min(box["width"], x + width)
                        and y1 >= min(box["height"], y + height)):
                    continue
            clip = (max(0, x - width // 2), max(0, y - height // 2),
                    min(box["width"], x + width + width // 2),
                    min(box["height"], y + height + height // 2))
            if clip[2] <= clip[0] or clip[3] <= clip[1]:
                continue
            dx, dy, image = pdfview.render_region(self.doc, i, self.zoom, clip)
            self.canvas.delete(f"page-{i}")
            self._photos[i] = ImageTk.PhotoImage(image, master=self.canvas)
            self._rendered_bounds[i] = clip
            updated.add(i)
            item = self.canvas.create_image(box["x0"] + dx, box["y0"] + dy, anchor="nw",
                                            image=self._photos[i], tags=(f"page-{i}",))
            self.canvas.tag_lower(item)
        if layout_changed:
            self._draw_pins()
        else:
            self._sync_pin_pages(updated)
        self._update_cursor()

    def _on_canvas_configure(self, _event) -> None:
        if self._export is not None:
            self._deferred_layout = True
            return
        if self._resize_after_id is not None:
            self.root.after_cancel(self._resize_after_id)
        self._resize_after_id = self.root.after(RESIZE_DEBOUNCE_MS, self._on_resize_debounced)

    def _on_resize_debounced(self) -> None:
        self._resize_after_id = None
        if self._export is not None:
            self._deferred_layout = True
        elif self.doc is not None:
            # Opening search only changes the available height. The zoom
            # and page coordinates depend on width, so retain the layout.
            if self.page_layout and self.canvas.winfo_width() == self._layout_width:
                self._render_visible_pages()
            else:
                self._rebuild_page_layout()

    def _place_page(self, page: int) -> None:
        # Search and the comment list can jump to a page before it is drawn.
        rows = self._pin_layout.rows.get(page)
        if rows and rows[0][1].id not in self._pin_layout.centers:
            self._pin_layout.centers.update(pin_positions([pin for _, pin in rows], self.doc[page]))

    def _draw_pins(self, *, force: bool = True) -> None:
        self._preview.hide()
        self._hide_handles()
        changed = self._pin_layout.update(self.record.comments)
        self._sync_pin_pages(set(self._pin_items) if force else changed)
        if self.search and self.search.active:
            self._show_search_hit(self.search.active, jump=False)

    def _sync_pin_pages(self, changed: set[int]) -> None:
        # Keep overlay lifetimes tied to the same viewport crops as the
        # manuscript. Scrolling evicts both Tk images and hit-test entries.
        for page in (self._pin_items.keys() - self._photos.keys()) | (changed & self._pin_items.keys()):
            for item in self._pin_items.pop(page):
                self.canvas.delete(item)
                self._comment_items.pop(item)
            self._highlight_photos.pop(page, None)

        added = (self._photos.keys() & self._pin_layout.rows.keys()) - self._pin_items.keys()
        for page in sorted(added):
            self._place_page(page)
            self._pin_items[page] = []
            rows = self._pin_layout.rows[page]
            for _, pin in rows:
                if pin.selection:
                    self._draw_range(page, pin.selection, pin=pin)
            box = self.page_layout[page]
            for number, pin in rows:
                x, y = pdfview.pdf_point_to_canvas(*self._pin_layout.centers[pin.id], self.zoom)
                self._draw_number(pin, number, box["x0"] + x, box["y0"] + y)
        if added:
            for tag in ("search", "selection", "grip"):
                self.canvas.tag_raise(tag)

    def _draw_number(self, pin: CommentPin, number: int, x: float, y: float, *,
                     preview: bool = False) -> None:
        radius = self._pin_radius(number)
        tag = "selection" if preview else "pin"
        circle = self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                         fill=COLORS[pin.color][1], outline=BLUE if preview else style.INK,
                                         width=2 if preview else 1, tags=tag)
        font_px = min(self.px(12), int(radius * min(1.25, 2.4 / len(str(number)))))
        label = self.canvas.create_text(x, y, text=str(number), fill=style.INK,
                                        font=(style.FAMILY, -max(1, font_px), "bold"), tags=tag)
        if not preview:
            self._comment_items[circle] = self._comment_items[label] = pin
            self._pin_items[pin.page].extend((circle, label))

    def _pin_radius(self, number: int) -> int:
        # Respect the same spacing as the PDF, even when the view is zoomed out.
        return min(self.px(PIN_RADIUS + 2 * (len(str(number)) - 1)),
                   max(1, round(PIN_RADIUS_PT * self.zoom)))

    def _draw_range(self, page: int, selection: TextSelection, *,
                    pin: CommentPin | None = None) -> None:
        # Canvas rectangles have no alpha channel. Use small RGBA overlays so
        # dragging never requires rendering the PDF or copying a whole page.
        preview = pin is None
        photos = self._selection_photos if preview else self._highlight_photos.setdefault(page, [])
        clip = None if preview else self._rendered_bounds.get(page)
        tag = "selection" if preview else "highlight"
        color = (60, 145, 255, 85) if pin is None else (*pin.rgb, 90)
        for rect in selection.rects:
            x0, y0, x1, y1 = (round(value * self.zoom) for value in rect)
            # Preserve subpixel-width selections at low zoom, then clip.
            x1, y1 = max(x0 + 1, x1), max(y0 + 1, y1)
            if clip:
                x0, y0 = max(x0, clip[0]), max(y0, clip[1])
                x1, y1 = min(x1, clip[2]), min(y1, clip[3])
                if x1 <= x0 or y1 <= y0:
                    continue
            size = x1 - x0, y1 - y0
            photo = ImageTk.PhotoImage(Image.new("RGBA", size, color), master=self.canvas)
            photos.append(photo)
            item = self.canvas.create_image(self.page_layout[page]["x0"] + x0,
                                            self.page_layout[page]["y0"] + y0,
                                            anchor="nw", image=photo, tags=(tag,))
            if pin is not None:
                self._comment_items[item] = pin
                self._pin_items[page].append(item)

    def _show_selection_menu(self, x: int, y: int, *, clearance: int = 0) -> None:
        menu = self._selection_menu
        width, height = menu.winfo_reqwidth(), menu.winfo_reqheight()
        offset = max(self.px(12), clearance + self.px(3))
        if y + offset + height > self.canvas.winfo_height():
            y -= height + offset
        else:
            y += offset
        menu.place(x=max(0, min(x, self.canvas.winfo_width() - width)), y=max(0, y))
        menu.lift()
        if menu.grab_current() != menu:
            menu.grab_set()
            menu.focus_set()
            self._message("Shift＋←／→ で選択の終点を調整　Enter でコメント　Esc で解除")

    def _on_menu_press(self, event) -> str | None:
        # A local grab redirects presses outside the button to this widget.
        # Consume the press before Tk's default button handling sees it.
        menu = self._selection_menu
        if not (0 <= event.x < menu.winfo_width() and 0 <= event.y < menu.winfo_height()):
            self._clear_selection()
            return "break"
        return None

    def _clear_selection(self) -> None:
        menu = self._selection_menu
        if menu.winfo_manager():
            menu.grab_release()
            menu.place_forget()
            self._hint()
            if menu.focus_get() == menu:
                self.canvas.focus_set()
        self.canvas.delete("selection")
        self._selection_photos.clear()
        self._selection_start = self._selection_end = None
        self._selection = None

    def _page_at_canvas_y(self, canvas_y: float) -> int | None:
        for index, layout in enumerate(self.page_layout):
            if layout["y0"] <= canvas_y < layout["y0"] + layout["height"]:
                return index
        return None

    def _choose_page(self, _event=None) -> str:
        if not self.busy and self._drag_start is None and not self._selection:
            return self.picker.begin()
        return "break"

    def _scroll_to_page(self, delta: int) -> None:
        if self.page_layout:
            target = max(0, min(len(self.page_layout) - 1, self.page_index + delta))
            self._go_to_page(target)

    def _go_to_page(self, target: int) -> None:
        if self.busy or not 0 <= target < len(self.page_layout):
            return
        self.canvas.focus_set()
        self._preview.hide()
        total_height = self.page_layout[-1]["y0"] + self.page_layout[-1]["height"]
        box = self.page_layout[target]
        width = self.canvas.winfo_width()
        extent = max(width, max(b["width"] for b in self.page_layout))
        # Keep the zoom. With mixed sizes, a narrow target may otherwise be
        # completely outside a horizontally scrolled, magnified viewport.
        left = self.canvas.canvasx(0)
        if box["width"] < width:
            left = box["x0"] - (width - box["width"]) / 2
        else:
            left = max(box["x0"], min(left, box["x0"] + box["width"] - width))
        self.canvas.xview_moveto(left / extent)
        self.canvas.yview_moveto(box["y0"] / max(1, total_height))
        # A short last page cannot always reach the top. Hold its number until
        # the user scrolls, even if the viewport centre is still on a prior page.
        self._page_request = (self.canvas.canvasy(0), target)
        self._update_current_page_label(self.canvas.yview()[0])

    def _on_canvas_xscroll(self, first: str, last: str) -> None:
        self.hsb.set(first, last)
        if self.page_layout:
            self._preview.check_scroll()
            self._render_visible_pages()

    def _on_canvas_yscroll(self, first: str, last: str) -> None:
        self.vsb.set(first, last)
        self._update_current_page_label(float(first))
        if self.page_layout:
            self._preview.check_scroll()
            self._render_visible_pages()

    def _update_current_page_label(self, top_fraction: float) -> None:
        if self.doc is None or not self.page_layout:
            self.page_label.configure(text="- / -")
            return
        total_height = self.page_layout[-1]["y0"] + self.page_layout[-1]["height"]
        center_y = top_fraction * total_height + self.canvas.winfo_height() / 2
        page = self._page_at_canvas_y(center_y)
        if page is None:
            page = next((i for i, box in enumerate(self.page_layout)
                         if box["y0"] > center_y), len(self.page_layout) - 1)
        if self._page_request and self._page_request[0] == self.canvas.canvasy(0):
            page = self._page_request[1]
        else:
            self._page_request = None
        self.page_index = page
        self.page_label.configure(text=f"{page + 1} / {len(self.page_layout)}")

    def _on_canvas_button_press(self, event) -> None:
        self._preview.hide()
        if self.busy:
            return
        if self._selection:
            # Also handle a press already queued before the popup took the grab.
            self._clear_selection()
            self._drag_start = None
            return
        self._clear_selection()
        self.canvas.focus_set()
        self._drag_start = (event.x, event.y)
        self._pin_drag = None
        side = self._handle_at(event.x, event.y)
        if side is not None:
            self._pin_drag = PinDrag.resize(self._handles, side)
        else:
            self._hide_handles()
            pin = self._comment_at(event.x, event.y)
            if pin and pin.selection is None:
                self._pin_drag = PinDrag(pin, self._pin_layout.centers[pin.id])
        self._is_dragging = False
        self.canvas.scan_mark(event.x, event.y)

    def _page_point(self, x: int, y: int, page: int) -> tuple[float, float]:
        return pdfview.canvas_to_pdf_point(
            self.canvas.canvasx(x) - self.page_layout[page]["x0"],
            self.canvas.canvasy(y) - self.page_layout[page]["y0"],
            self.zoom)

    def _on_hover(self, event) -> None:
        self._pointer = (event.x, event.y)
        pin = self._update_cursor()
        if not self.busy and self.editor.read_input is None:
            self._preview.hover(pin, event.x, event.y)

    def _on_leave(self, _event) -> None:
        self._preview.hide()
        self._pointer = None
        if self._drag_start is None:
            self._hide_handles()
            self.canvas.configure(cursor="arrow")

    def _update_cursor(self) -> CommentPin | None:
        # A drag owns its starting page until selection or panning ends.
        if (self._export is not None or self._pointer is None
                or self._drag_start is not None or self._selection):
            return
        pin = self._comment_at(*self._pointer)
        if self._handle_at(*self._pointer) is not None:
            # Do not let the tooltip cover the active handle.
            cursor, pin = "sb_h_double_arrow", None
        elif pin is not None and pin.selection:
            self._show_handles(pin)
            cursor = "hand2"
        else:
            if pin is not None or (self._handles and not self._handles.nearby(
                    self.canvas.canvasx(self._pointer[0]), self.canvas.canvasy(self._pointer[1]))):
                self._hide_handles()
            if pin is not None:
                cursor = "fleur"
            else:
                cursor = "xterm" if self._text_at(*self._pointer) is not None else "arrow"
        if self.canvas.cget("cursor") != cursor:
            self.canvas.configure(cursor=cursor)
        return pin

    def _comment_at(self, x: int, y: int) -> CommentPin | None:
        """Pick the topmost mark at a viewport point, using its drawn geometry."""
        if not self._comment_items:
            return None
        cx, cy = self.canvas.canvasx(x), self.canvas.canvasy(y)
        # Tk returns items from back to front. Circles sit above highlights,
        # and each highlighted line is separate so gaps stay clickable.
        for item in reversed(self.canvas.find_overlapping(cx, cy, cx, cy)):
            if item in self._comment_items:
                return self._comment_items[item]
        return None

    def _text_at(self, x: int, y: int) -> Position | None:
        page = self._page_at_canvas_y(self.canvas.canvasy(y))
        if page is None or self.doc is None:
            return None
        return self._text_for(page).locate(*self._page_point(x, y, page))

    def _text_for(self, page: int) -> PageText:
        if self._text_page != page or self._page_text is None:
            self._page_text = PageText(self.doc[page])
            self._text_page = page
        return self._page_text

    def _hide_handles(self) -> None:
        if self._handles is not None:
            self.canvas.delete("grip")
            self._handles = None

    def _show_handles(self, pin: CommentPin) -> None:
        if self._handles and self._handles.pin is pin:
            return
        self._hide_handles()
        text = self._text_for(pin.page)
        ends = text.endpoints(pin.selection)
        # Cache a failed match for this hover too. The comment can still be
        # clicked and edited safely even if its PDF text cannot be recovered.
        self._handles = RangeHandles(pin, text, ends, max(4, self.px(6)))
        if ends:
            self._handles.draw(self.canvas, pin.selection, self.page_layout[pin.page], self.zoom)

    def _handle_at(self, x: int, y: int) -> int | None:
        if self._handles is None:
            return None
        return self._handles.hit(self.canvas.canvasx(x), self.canvas.canvasy(y))

    def _escape(self, _event) -> str | None:
        if self._export is not None:
            self._cancel_export()
        elif self._drag_start is not None:
            self._cancel_gesture()
        elif self._selection:
            self._clear_selection()
        else:
            return self.search.hide() if self.search else None
        return "break"

    def _cancel_gesture(self, _event=None) -> None:
        if self._drag_start is None:
            return
        self._drag_start = None
        self._is_dragging = False
        if self._pin_drag:
            self._finish_pin_drag(commit=False)
        else:
            self._clear_selection()

    def _preview_pin_drag(self, x: int, y: int) -> None:
        drag = self._pin_drag
        page = drag.pin.page
        bounds = self.doc[page].rect
        px, py = self._page_point(x, y, page)
        candidate = None
        if (0 <= px <= bounds.width and 0 <= py <= bounds.height
                and 0 <= x < self.canvas.winfo_width() and 0 <= y < self.canvas.winfo_height()):
            start_x, start_y = self._page_point(*self._drag_start, page)
            candidate = drag.target(px - start_x, py - start_y, bounds)
        if candidate is not None and candidate == drag.candidate:
            return
        drag.candidate = candidate
        self.canvas.delete("selection")
        self._selection_photos.clear()
        self.canvas.delete("grip")
        if candidate is None:
            self._message("ページ外です　このまま離すと変更を取り消します")
            return
        self._message("マウスを離して確定　Esc で中止")
        layout = self.page_layout[page]
        if candidate.selection:
            self._draw_range(page, candidate.selection)
            drag.handles.draw(self.canvas, candidate.selection, layout, self.zoom)
        # Resolve collisions once on commit, never extract page words per frame.
        self._draw_number(candidate, drag.number,
                          layout["x0"] + candidate.pdf_x * self.zoom,
                          layout["y0"] + candidate.pdf_y * self.zoom, preview=True)

    def _finish_pin_drag(self, *, commit: bool) -> None:
        drag, self._pin_drag = self._pin_drag, None
        self._clear_selection()
        if (commit and drag.candidate is not None
                and self.history.change(self.record.comments, drag.pin, drag.candidate)):
            self._changed()
            self._checkpoint()
        else:
            self._draw_pins()
            self._update_cursor()
            self._hint()

    def _update_selection(self, event) -> None:
        if self._page_text is None or self._text_page is None or self._selection_start is None:
            return
        point = self._page_point(event.x, event.y, self._text_page)
        end = self._page_text.locate(*point, nearest=True)
        if end is None or end == self._selection_end:
            return
        # Match the visible edge when the pointer lands on trailing space.
        # The first arrow press can then move the highlight immediately.
        row, index = end
        if not self._page_text.lines[row].chars[index].text.strip():
            end = self._page_text.step(end, -1 if end > self._selection_start else 1)
        self._select_to(end)

    def _select_to(self, end: Position) -> None:
        self._selection_end = end
        self._selection = self._page_text.select(self._selection_start, end)
        self.canvas.delete("selection")
        self._selection_photos.clear()
        self._draw_range(self._text_page, self._selection)

    def _step_selection(self, direction: int) -> str:
        # Only the focused action button owns Shift+arrows. Selection in
        # search fields and comment editors keeps the native Tk bindings.
        if self._selection is None or self._selection_end is None:
            return "break"
        end = self._page_text.step(self._selection_end, direction)
        if end == self._selection_end:
            return "break"
        self._select_to(end)
        row, column = end
        glyph = self._page_text.lines[row].chars[column].box
        layout = self.page_layout[self._text_page]
        x = layout["x0"] + (glyph.x0 + glyph.x1) * self.zoom / 2
        y = layout["y0"] + (glyph.y0 + glyph.y1) * self.zoom / 2
        canvas = self.canvas
        dx, dy = x - canvas.canvasx(0), y - canvas.canvasy(0)
        margin = max(self.px(12), round(glyph.height * self.zoom / 2))
        if not (margin <= dx < canvas.winfo_width() - margin
                and margin <= dy < canvas.winfo_height() - margin):
            self._scroll_to_point(x, y)
        # Show which edge is moving even for a backwards drag or a line wrap.
        left = end < self._selection_start or (end == self._selection_start and direction < 0)
        edge = layout["x0"] + (glyph.x0 if left else glyph.x1) * self.zoom
        self.canvas.create_line(edge, layout["y0"] + glyph.y0 * self.zoom,
                                edge, layout["y0"] + glyph.y1 * self.zoom,
                                width=self.px(2), fill=BLUE, tags="selection")
        self._show_selection_menu(round(x - canvas.canvasx(0)), round(y - canvas.canvasy(0)),
                                  clearance=margin)
        return "break"

    def _comment_selection(self) -> None:
        if (self.record is None or self._selection is None or
                self._page_text is None or self._text_page is None):
            return
        selection, page = self._selection, self._text_page
        # Store an on-page reference. The actual center depends on other pins.
        x, y = selection_anchor(selection)
        x, y = max(0, x), max(0, y)
        self._clear_selection()
        self._open_comment_dialog(page, x, y, selection=selection)

    def _on_canvas_b1_motion(self, event) -> None:
        if self._drag_start is None:
            return
        start_x, start_y = self._drag_start
        if not self._is_dragging:
            if abs(event.x - start_x) + abs(event.y - start_y) <= DRAG_THRESHOLD_PX * self.UI_SCALE:
                return
            self._is_dragging = True
            if self._pin_drag:
                # Keep the record and the PDF rendering untouched until drop.
                drag = self._pin_drag
                drag.number = record_mod.sorted_pins(self.record.comments).index(drag.pin) + 1
                for item, owner in self._comment_items.items():
                    if owner is drag.pin:
                        self.canvas.itemconfigure(item, state="hidden")
                self.canvas.delete("search")
                self.canvas.configure(cursor="sb_h_double_arrow" if drag.handles else "fleur")
            else:
                self._selection_start = self._text_at(start_x, start_y)
        if self._pin_drag:
            self._preview_pin_drag(event.x, event.y)
        elif self._selection_start is not None:
            self._update_selection(event)
        else:
            self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_canvas_button_release(self, event) -> None:
        if self._drag_start is None:
            return
        # A quick drag may only deliver a press and a release.
        start = self._drag_start
        self._on_canvas_b1_motion(event)
        was_dragging = self._is_dragging
        self._drag_start = None
        self._is_dragging = False
        if self._pin_drag:
            if was_dragging:
                self._pointer = (event.x, event.y)
                self._finish_pin_drag(commit=True)
                return
            # A click on a grip must never create or open a comment.
            drag, self._pin_drag = self._pin_drag, None
            if drag.handles:
                return
        if self._selection:
            self._show_selection_menu(event.x, event.y)
            return
        if was_dragging:
            self._on_hover(event)
            return
        if self.doc is None or self.record is None:
            return
        # Resolve the press only after ruling out a drag. A small movement on
        # release must not turn a click near a highlight edge into a new note.
        pin = self._comment_at(*start)
        if pin is not None:
            self._open_comment_dialog(pin.page, pin.pdf_x, pin.pdf_y, pin)
            return
        page = self._page_at_canvas_y(self.canvas.canvasy(event.y))
        if page is None:
            return
        pdf_x, pdf_y = self._page_point(event.x, event.y, page)
        bounds = self.doc[page].rect
        if not (0 <= pdf_x <= bounds.width and 0 <= pdf_y <= bounds.height):
            return
        self._open_comment_dialog(page, pdf_x, pdf_y)

    def _on_mousewheel(self, event) -> str:
        self._preview.hide()
        if self._drag_start is not None:
            return "break"
        if event.num in (4, 5):
            steps = 1 if event.num == 4 else -1
        elif event.delta:
            steps = int(event.delta / 120) or (1 if event.delta > 0 else -1)
        else:
            return "break"
        self._pointer = (event.x, event.y)
        if event.state & CONTROL_MASK:
            self._zoom_at(self._next_zoom(steps), event.x, event.y)
        else:
            self.canvas.yview_scroll(-steps * self.px(60), "units")
        return "break"

    def _open_comment_dialog(self, page: int, pdf_x: float, pdf_y: float,
                             existing: CommentPin | None = None, *,
                             selection: TextSelection | None = None,
                             draft: CommentPin | None = None) -> None:
        if self.busy or self.editor.resume_if_open():
            return

        # A pending hover timer must not supersede the editor preview.
        self._preview.hide()
        # The editor is modal. Keep its uncommitted input out of the record,
        # even when the periodic backup includes it.
        base = existing or record_mod.new_comment_pin(page, pdf_x, pdf_y, "", selection, self.color)
        self._editing_pin = base
        self._editing_existing = existing is not None

        def commit(text: str, color: str) -> None:
            updated = replace(base, text=text, color=color)
            if self.history.change(self.record.comments, existing, updated):
                if existing is None:
                    self.color = color
                self._changed()

        def remove() -> None:
            if existing and self.history.change(self.record.comments, existing, None):
                self._changed()

        # Checkpoint after the editor has gone away, including on Cancel.
        # Otherwise the last periodic draft could reappear after a crash.
        self.editor.open(page, existing, selection, self.color, commit, remove,
                         draft=draft, on_close=self._checkpoint)

    def _changed(self) -> None:
        if self.export_status:
            self.export_status.clear()
        if self.search:
            self.search.comments_changed()
        self._draw_pins(force=False)
        self._update_cursor()
        self._refresh()
        self._hint()

    def _show_comment_window(self) -> None:
        if self.comment_window is None:
            self._build_comment_window()
            self._refresh_comment_tree()
        self.comment_window.deiconify()
        self.comment_window.lift()
        self.comment_tree.focus_set()

    def _build_comment_window(self) -> None:
        window = tk.Toplevel(self.root)
        window.transient(self.root)
        window.configure(bg=style.PAPER)
        window.title("コメント一覧")
        window.geometry(f"{int(650 * self.UI_SCALE)}x{int(480 * self.UI_SCALE)}")
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        ttk.Label(window, text="コメント一覧（ダブルクリックで編集）",
                  style="Heading.TLabel").pack(anchor="w", padx=8, pady=(8, 0))
        frame = ttk.Frame(window, padding=8)
        frame.pack(fill="both", expand=True)
        columns = ("no", "page", "color", "text")
        self.comment_tree = ttk.Treeview(frame, columns=columns, show="headings", height=15)
        self.comment_tree.heading("no", text="番号")
        self.comment_tree.heading("page", text="頁")
        self.comment_tree.heading("color", text="色")
        self.comment_tree.column("color", width=self.px(95), anchor="center", stretch=False)
        self.comment_tree.heading("text", text="コメント")
        self.comment_tree.column("no", width=self.px(60), anchor="center", stretch=False)
        self.comment_tree.column("page", width=self.px(60), anchor="center", stretch=False)
        self.comment_tree.column("text", width=self.px(320))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.comment_tree.yview)
        self.comment_tree.configure(yscrollcommand=scrollbar.set)
        self.comment_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.comment_tree.bind("<Double-1>", self._on_comment_double_click)
        self.comment_tree.bind("<Return>", self._on_comment_double_click)
        window.bind("<Escape>", lambda _: window.withdraw())
        window.bind("<Control-f>", lambda _: (window.withdraw(), self._open_search())[1])
        self._bind_history(window)
        self.comment_window = window

    def _refresh_comment_tree(self) -> None:
        if self.comment_window is None:
            return
        self.comment_tree.delete(*self.comment_tree.get_children())
        if self.record is None:
            return
        for number, pin in enumerate(record_mod.sorted_pins(self.record.comments), start=1):
            snippet = pin.text if len(pin.text) <= 60 else pin.text[:60] + "…"
            self.comment_tree.insert("", "end", iid=pin.id,
                                     values=(number, pin.page + 1, COLORS[pin.color][0],
                                             snippet.replace("\n", " ")))

    def _on_comment_double_click(self, _event) -> None:
        if self.busy:
            return
        selection = self.comment_tree.selection()
        if not selection or self.record is None:
            return
        self.comment_window.withdraw()
        self._edit_pin(selection[0])

    def _edit_pin(self, pin_id: str) -> None:
        pin = next((pin for pin in self.record.comments if pin.id == pin_id), None)
        if pin is None or self.busy:
            return
        if pin.page < len(self.page_layout):
            self._place_page(pin.page)
            cx, cy = self._pin_layout.centers[pin.id]
            box = self.page_layout[pin.page]
            self._scroll_to_point(box["x0"] + cx * self.zoom, box["y0"] + cy * self.zoom,
                                  margin=self.px(16))
        self._open_comment_dialog(pin.page, pin.pdf_x, pin.pdf_y, pin)
