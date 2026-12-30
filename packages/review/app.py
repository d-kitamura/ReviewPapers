"""Tkinter GUI for placing, editing, and publishing comments on PDF pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk

from PIL import Image, ImageTk

from packages.review import APP_NAME, APP_TITLE, __version__, pdfview, style
from packages.review import messages, recovery
from packages.review.backupui import BackupController
from packages.review.commentlist import CommentList
from packages.review.session import EditSession
from packages.review.cancellation import ExportControl
from packages.review.filedrop import WelcomeDrop
from packages.review.reportpdf import ExportProgress
from packages.review.saveflow import SaveFlow
from packages.review.delivery import ExportStatus
from packages.review.pager import PagePicker
from packages.review.markerimage import marker_image
from packages.review.markers import PIN_RADIUS_PT, pin_radius_pt
from packages.review.pinlayout import PinLayout
from packages.review.editor import CommentEditor
from packages.review.history import CommentHistory
from packages.review.manipulation import BLUE, PinDrag, PointerGesture, RangeHandles, TextDrag
from packages.review.preview import HoverPreview
from packages.review.project import EXTENSION, Project
from packages.review.record import CommentPin, ReviewRecord, TextSelection
from packages.review.search import Match, comment_sources, match_rects, page_source, selection_query
from packages.review.searchbar import SearchActions, SearchBar
from packages.review.selection import (
    PageText, PageTextCache, Position, join_original, pin_positions, selection_anchor,
)
from packages.review.viewport import PageBox, arrange, crop
from packages.review.viewstate import ZOOM_LEVELS, ViewState, Visit, cache_path, load_local, remember_local

PAGE_GAP_PX = 16
RESIZE_DEBOUNCE_MS = 150
WHEEL_ZOOM_MS = 35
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
    _edit_preview: CommentPin | None = None
    _history_buttons: tuple[ttk.Button, ...] = ()
    _gesture: PointerGesture | None = None
    _pending_range: TextDrag | None = None
    _page_request: tuple[int, int] | None = None
    _listed_pin: str | None = None
    _wheel_zoom: tuple[int, int, int] | None = None
    _zoom_after_id: str | None = None
    export_status: ExportStatus | None = None
    _export: ExportControl | None = None
    _marks_hidden = False
    _hover_action = ""
    _copy_feedback = ""
    _hint_after_id: str | None = None

    def __init__(self, root: tk.Tk, *, recovery_folder: Path | None = None):
        self.root = root
        root.title(APP_TITLE)
        self.UI_SCALE = detect_os_scale_factor()
        self.dark = tk.BooleanVar(root, value=recovery.dark_mode(recovery_folder))
        style.setup(root, self.UI_SCALE, dark=self.dark.get())
        width = min(self.px(1040), int(root.winfo_screenwidth() * 0.92))
        height = min(self.px(800), int(root.winfo_screenheight() * 0.86))
        root.geometry(f"{width}x{height}")
        root.minsize(min(self.px(720), width), min(self.px(460), height))
        root.protocol("WM_DELETE_WINDOW", self._close)
        self.session: EditSession | None = None
        self.work_path: Path | None = None
        self._view_cache: Path | None = None
        self._initial_view: ViewState | None = None
        self.busy = False
        self.backups = BackupController(root, recovery_folder, on_tick=self._periodic_backup,
                                        on_status=self._save_indicator)
        self.editor = CommentEditor(root, self.UI_SCALE)
        self.doc = None
        self.page_index = 0
        self.zoom_percent = 100  # Relative to fit-to-width, not the PDF's physical size.
        self.zoom = 1.0
        self.page_layout: list[PageBox] = []
        self._photos: dict[int, ImageTk.PhotoImage] = {}
        self._rendered_bounds: dict[int, tuple[int, int, int, int]] = {}
        self._pointer: tuple[int, int] | None = None
        self._resize_after_id: str | None = None
        self._deferred_layout = False
        self._layout_width = 0
        self._text_page: int | None = None
        self._page_text: PageText | None = None
        self._highlight_photos: dict[int, list[ImageTk.PhotoImage]] = {}
        self._pin_layout = PinLayout()
        self._pin_items: dict[int, list[int]] = {}
        # Canvas IDs are local to the current drawing, never part of the .rps.
        self._comment_items: dict[int, CommentPin] = {}
        self._selection_photos: list[ImageTk.PhotoImage] = []
        self.comment_list: CommentList | None = None
        self._welcome()

    @property
    def project(self) -> Project | None:
        return self.session.project if self.session else None

    @property
    def record(self) -> ReviewRecord | None:
        return self.project.record if self.project else None

    @property
    def history(self) -> CommentHistory:
        return self.session.history

    @property
    def dirty(self) -> bool:
        return self.session is not None and self.history.dirty

    def px(self, value: int) -> int:
        return round(value * self.UI_SCALE)

    def _welcome(self) -> None:
        self.home = ttk.Frame(self.root, padding=(self.px(42), self.px(21)))
        self.home.place(relx=0.5, rely=0.5, anchor="center")
        style.paper_icon(self.home, self.UI_SCALE).pack()
        ttk.Label(self.home, text=APP_NAME, font=("Segoe UI", 24, "bold")).pack(pady=(6, self.px(15)))
        self.open_button = ttk.Button(self.home, text="PDFを開く", width=30,
                                      style="Primary.TButton", command=self._open)
        self.open_button.pack(fill="x")
        self.resume_button = ttk.Button(self.home, text="途中から再開", command=self._resume)
        self.resume_button.pack(fill="x", pady=(self.px(10), 0))
        modes = ttk.Frame(self.home)
        modes.pack(fill="x", pady=(self.px(16), 0))
        for value, label in ((False, "ライト"), (True, "ダーク")):
            ttk.Radiobutton(modes, text=label, value=value, variable=self.dark,
                            style="Mode.TRadiobutton", command=self._change_theme,
                            cursor="hand2").pack(side="left", expand=True, fill="x")
        self.status = ttk.Label(self.home, text=HOME_VERSION, style="Muted.TLabel", anchor="center")
        self.status.pack(pady=(self.px(10), 0))
        self.actions = [self.open_button, self.resume_button]
        self.root.bind("<Control-o>", lambda _: self._open())
        self.drop = WelcomeDrop(self.home, self._drop)
        self.open_button.focus_set()

    def _change_theme(self) -> None:
        dark = self.dark.get()
        style.apply_theme(self.root, self.UI_SCALE, dark)
        if self.backups.folder:
            try:
                recovery.set_dark_mode(self.backups.folder, dark)
            except OSError:
                messagebox.showwarning("配色の設定", "設定を保存できなかったため、今回だけ配色を変更します。",
                                       parent=self.root)

    def offer_recovery(self) -> None:
        if self.project or self.busy:
            return
        session = self.backups.choose()
        if session is None:
            return

        # Keep the original backup locked through the read and the entire
        # recovered session. A failed restore remains available for retry.
        def restore(snapshot: recovery.Snapshot) -> None:
            self._start(snapshot.project, recovered=session)
            if session.fell_back:
                messagebox.showwarning("前回分を復元しました",
                                       "最新の記録が不完全なため、その前の記録を復元しました。"
                                       "コメントと下書きをご確認ください。", parent=self.root)
            draft = snapshot.draft
            if draft:
                pin = next((p for p in self.record.comments if p.id == draft.id), None)
                self._open_comment_dialog(draft.page, draft.pdf_x, draft.pdf_y, pin,
                                          selection=draft.selection, draft=draft)

        self._run("バックアップを復元中…", session.read, restore, task="recover", on_error=session.release)

    def _periodic_backup(self) -> None:
        if not self.busy:
            self._checkpoint()

    def _checkpoint(self) -> None:
        if self.backups.writer is not None:
            draft = self.session.draft(self.editor.read_input)
            snapshot = (recovery.Snapshot.capture(self.project, self._current_view(), draft)
                        if self.dirty or draft else None)
            self.backups.submit(snapshot)

    def _bind_history(self, window: tk.Toplevel | tk.Tk) -> None:
        # Each toplevel has its own bind tag. Text widgets in the modal editor
        # keep Tk's native text-level Undo and Redo bindings.
        window.bind("<Control-z>", lambda _: self._move_history(False))
        window.bind("<Control-y>", lambda _: self._move_history(True))
        window.bind("<Control-Shift-Z>", lambda _: self._move_history(True))
        window.bind("<Alt-Left>", lambda _: self._move_view(forward=False))
        window.bind("<Alt-Right>", lambda _: self._move_view(forward=True))

    def _move_history(self, redo: bool) -> str:
        if self.busy or self._gesture is not None or self.editor.resume_if_open():
            return "break"
        if self.session.replay(redo=redo):
            if self._selection:
                self._clear_selection()
            self._changed()
            self._checkpoint()
        return "break"

    def _update_history_buttons(self) -> None:
        for button, redo in zip(self._history_buttons, (False, True)):
            enabled = not self.busy and self.history.available(redo)
            button.state(["!disabled" if enabled else "disabled"])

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
            filetypes=[("ReviewPapers 作業ファイル", "*" + EXTENSION)])
        if not name:
            return
        path = Path(name)
        # A native file picker can also accept a manually entered file name.
        if path.suffix.lower() != EXTENSION:
            messagebox.showwarning("ファイルを開けません",
                                   "途中保存した .rps ファイルを選択してください。", parent=self.root)
            return
        self._read_work(path)

    def _read_work(self, path: Path) -> None:
        self._run("作業ファイルを読み込み中…", lambda: Project.load(path),
                  lambda project: self._start(project, project.work_path), task="work")

    def _start(self, project: Project, path: Path | None = None, *,
               recovered: recovery.Session | None = None) -> None:
        self.doc = project.open_document()
        self._page_cache = pdfview.PageCache(self.doc)
        self._text_cache = PageTextCache(self.doc)
        self.session = EditSession(project, unsaved=recovered is not None)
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
        self.backups.start(recovered)
        self.home.destroy()
        self.root.unbind("<Control-o>")
        self.root.bind("<Control-s>", lambda _: self._save())
        self.root.bind("<Control-Shift-S>", lambda _: self._save(choose=True))
        self._bind_history(self.root)
        self._workspace()
        self._refresh()

    def _workspace(self) -> None:
        p = style.colors(self.root)
        top = ttk.Frame(self.root, padding=(self.px(16), self.px(6)))
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        title = ttk.Label(top, text=self.record.pdf_relpath, width=1, style="Heading.TLabel")
        title.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.save_status = ttk.Label(top, width=1, style="Muted.TLabel")
        self.save_status.grid(row=1, column=0, sticky="ew", padx=(0, 10))
        toolbar = ttk.Frame(top)
        toolbar.grid(row=0, column=1, rowspan=2, sticky="e")

        def action(label, command, style="Toolbar.TButton"):
            # Natural text width keeps the same inset on short and long labels.
            return ttk.Button(toolbar, text=label, command=command, width=0, style=style)

        self._history_buttons = (
            action("元に戻す", lambda: self._move_history(False)),
            action("やり直し", lambda: self._move_history(True)),
        )
        find = action("検索", self._open_search)
        self.list_button = action("コメント一覧", self._show_comment_window)
        save = action("途中保存", self._save)
        publish = action("コメント付きPDFを発行", self._publish, "Toolbar.Primary.TButton")
        # Keep one-click publication. The adjacent menu changes only this
        # export, not the project or the next click on the primary button.
        options = ttk.Menubutton(toolbar, style="Publish.TMenubutton", width=0, takefocus=True)
        style.publish_arrow(options, self.UI_SCALE)
        menu = tk.Menu(options, tearoff=False)
        menu.add_command(label="2アップ（左に原稿・右にコメント）", command=self._publish)
        menu.add_command(label="従来形式（原稿の次にコメント）",
                         command=lambda: self._publish(two_up=False))
        options.configure(menu=menu)
        self.actions = [*self._history_buttons, find, self.list_button, save, publish, options]
        for column, button in enumerate(self.actions):
            gap = 1 if button is options else self.px(6) if column else 0
            button.grid(row=0, column=column, padx=(gap, 0), sticky="ns")

        # Preserve the filename and save status on smaller laptop windows.
        def fit_toolbar(_event):
            narrow = top.winfo_width() < toolbar.winfo_reqwidth() + self.px(210)
            if narrow != (int(toolbar.grid_info()["row"]) == 2):
                if narrow:
                    toolbar.grid_configure(row=2, column=0, columnspan=2, rowspan=1,
                                           pady=(self.px(6), 0))
                else:
                    toolbar.grid_configure(row=0, column=1, columnspan=1, rowspan=2, pady=0)

        top.bind("<Configure>", fit_toolbar)
        toolbar.bind("<Configure>", fit_toolbar)
        # Give a failed backup a full row, independent of the normal status.
        self.backup_warning = tk.Label(top, bg=p.warning_bg, fg=p.warning, anchor="w",
                                       justify="left", padx=8, pady=4, wraplength=self.px(540))
        self.backup_warning.grid(row=3, column=0, columnspan=2,
                                 sticky="ew", pady=(self.px(6), 0))
        self.backup_warning.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 24)))
        self.backup_warning.grid_remove()

        footer = ttk.Frame(self.root, padding=(self.px(16), self.px(5)))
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
        settings = self.backups.settings(footer)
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
        self._hint_font = font.Font(root=self.root, font=ttk.Style(self.root).lookup("Muted.TLabel", "font"))
        slot.bind("<Configure>", self._fit_hint)
        self.export_status = ExportStatus(slot, self.UI_SCALE, self._cancel_export)
        self.export_status.grid(row=0, column=0, sticky="ew")
        self.export_status.grid_remove()

        body = tk.Frame(self.root, background=p.canvas, padx=self.px(16), pady=self.px(10))
        self._body = body
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(body, bg=p.canvas, highlightthickness=0, cursor="arrow")
        self._preview = HoverPreview(self.canvas, self.UI_SCALE, self.editor.previews)
        self.root.bind("<FocusOut>", lambda _: self._preview.hide(), add="+")
        self.vsb = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview,
                                 style="Paper.Vertical.TScrollbar")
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
        self.canvas.bind("<KeyPress-space>", self._hide_marks)
        self.canvas.bind("<KeyRelease-space>", self._restore_marks)
        for event in ("<FocusOut>", "<Unmap>"):
            self.canvas.bind(event, self._restore_marks, add="+")
        self.root.bind("<Control-0>", lambda _: self._zoom_center(100))
        for key in ("plus", "equal", "KP_Add"):
            self.root.bind(f"<Control-{key}>", lambda _: self._zoom_center(self._next_zoom(1)))
        for key in ("minus", "KP_Subtract"):
            self.root.bind(f"<Control-{key}>", lambda _: self._zoom_center(self._next_zoom(-1)))
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        # A native Windows popup can replay the dismissing click to the canvas.
        # Keep this one-action menu inside Tk and own the entire outside press.
        self._selection_menu = ttk.Button(self.canvas, text="コメントをつける",
                                          style="Selection.Primary.TButton",
                                          cursor="hand2", command=self._comment_selection)
        self._selection_menu.bind("<ButtonPress>", self._on_menu_press)
        self._selection_menu.bind("<Escape>", self._escape)
        self._selection_menu.bind("<Return>", lambda _: self._comment_selection())
        self._selection_menu.bind("<Control-c>", self._copy_selection)
        self._selection_menu.bind("<Shift-Left>", lambda _: self._step_selection(-1))
        self._selection_menu.bind("<Shift-Right>", lambda _: self._step_selection(1))
        self._selection_menu.bind("<FocusOut>", lambda _: self._clear_selection())
        if self.root.tk.call("tk", "windowingsystem") == "win32":
            self.root.bind("<Unmap>", self._on_workspace_hidden, add="+")
        self.canvas.focus_set()
        self._hint()

    def _can_search(self) -> bool:
        return not (self.busy or self.editor.resume_if_open() or self._gesture)

    def _focus_search(self) -> None:
        self._clear_selection()
        self._preview.hide()

    def _open_search(self) -> str:
        if self.search is None:
            actions = SearchActions(
                page_count=len(self.doc), read_page=lambda i: page_source(self.doc[i]),
                comments=lambda: comment_sources(self.record.comments),
                can_search=self._can_search, focus=self._focus_search, before_jump=self._clear_selection,
                paused=lambda: bool(self.busy or self.editor.read_input or self._gesture or self._selection),
                ready=lambda: bool(self.page_layout),
                display=lambda hit, jump: self._show_search_hit(hit, jump=jump),
                edit=self._edit_pin, end_search=lambda: self.session.navigation.finish("search"))
            self.search = SearchBar(self.root, self._body, self.canvas, self.px, actions)
        # The focus handoff to the entry dismisses the selection popup.
        selected = self._selection
        return self.search.show(selection_query(selected.text) if selected else "")

    def _step_search(self, direction: int) -> str:
        return self.search.step(direction) if self.search else self._open_search()

    def _show_search_hit(self, hit: Match, *, jump: bool) -> None:
        # The find outline is strictly a canvas overlay. It never participates
        # in hit testing, comment numbering, backup, .rps or PDF generation.
        if jump:
            self._flush_wheel_zoom()
            self._clear_list_selection()
        elif self._listed_pin:
            return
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
                                    outline=color, width=width, tags=("search", "comment-ring"),
                                    state=self._mark_state())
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
            origin = self._visit()
            self._preview.hide()
            self._scroll_to_point(x, y)
            self.session.navigation.record(origin, self._visit(), "search")
            self._hint()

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
            self._restore_marks()
            if self._selection_menu.winfo_manager():
                self._clear_selection()
            elif self._gesture is not None:
                self._cancel_gesture()

    def _message(self, text: str) -> None:
        if self.export_status:
            self.export_status.grid_remove()
        self.status.configure(text=text)

    def _fit_hint(self, _event=None) -> None:
        if not self._pin_drag:
            self._hint()

    def _guide_parts(self) -> list[str]:
        if self._pending_range:
            return [self._copy_feedback or "Ctrl＋C でコピー", "Enter でコメント",
                    "Ctrl＋F で検索", "Shift＋←／→ で範囲調整", "Esc で解除"]
        if self._marks_hidden:
            return ["Space を離して指摘を表示"]
        if self._hover_action:
            return [*self._hover_action.split("　"), "Space 長押しで指摘を隠す"]

        parts = []
        # Reading the history must not flush a coalesced wheel zoom or
        # consume a visit. A short final page may have a distinct page label.
        if self.page_layout and self._zoom_after_id is None:
            here = self._visit()
            for forward, keys, verb in ((True, "Alt＋→", "に進む"), (False, "Alt＋←", "に戻る")):
                target = self.session.navigation.next_visit(here, forward=forward)
                if target is not None:
                    page = target.display_page if target.display_page is not None else target.view.page
                    parts.append(f"{keys} で p. {page + 1} {verb}")
        if self.zoom_percent != 100:
            parts.append("Ctrl＋0 で幅に合わせる")
        if not parts:
            parts.extend(("クリックで追加", "ドラッグで選択"))
        if self.record.comments:
            parts.append("Space 長押しで指摘を隠す")
        if self.zoom_percent == 100:
            parts.append("Ctrl＋ホイールでズーム")
        return parts

    def _hint(self) -> None:
        if self.busy or not self.export_status or self._hint_after_id is not None:
            return
        if self.export_status.pdf:
            self.export_status.grid()
            return
        # clear() resets the export buttons but their enclosing frame may
        # still cover this slot after an edit or a cancelled save dialog.
        if self.export_status.winfo_manager():
            self.export_status.grid_remove()
        width = self.status.master.winfo_width() - self.px(4)
        text = ""
        for part in self._guide_parts():
            candidate = f"{text}　{part}" if text else part
            if text and self._hint_font.measure(candidate) > width:
                continue
            text = candidate
        if self.status["text"] != text:
            self.status.configure(text=text)

    def _notice(self, message: str) -> None:
        """Keep a transient result visible across mouse and resize events."""
        if self._hint_after_id is not None:
            self.root.after_cancel(self._hint_after_id)
        self._message(message)

        def expire() -> None:
            self._hint_after_id = None
            self._fit_hint()

        self._hint_after_id = self.root.after(3000, expire)

    def _refresh(self) -> None:
        self._update_history_buttons()
        self.list_button.configure(text=f"コメント一覧  {len(self.record.comments)}")
        self.root.title(f"{'* ' if self.dirty else ''}{self.record.pdf_relpath}  —  {APP_TITLE}")
        self._save_indicator()
        if self.comment_list is not None:
            self.comment_list.comments_changed(self.record.comments)

    def _save_indicator(self) -> None:
        if self.backups.failed:
            warning = ("古いバックアップを削除できません。次回起動時に内容をご確認ください。"
                       if self.backups.cleanup_failed else "自動バックアップ失敗　コメントを確定し、［途中保存］で保存してください。")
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
        p = style.colors(self.root)
        self.save_status.configure(text=status, foreground=p.warning
                                   if self.dirty or self.backups.failed else p.muted)

    def _flow(self) -> SaveFlow:
        return SaveFlow(self.root, self.project, run=self._run, decide=self._decision,
                        current_view=self._current_view, on_saved=self._saved,
                        on_export=self._published, edit_pin=self._edit_pin)

    def _save(self, *, choose=False, close_after=False) -> None:
        if self.busy or self.editor.resume_if_open():
            return
        self._flow().save(None if choose else self.work_path, close_after=close_after)

    def _saved(self, path: Path, close_after: bool) -> None:
        self.work_path = path
        self.history.mark_saved()
        self._view_cache = cache_path(path)
        self._checkpoint()
        self._refresh()
        if close_after:
            self._close()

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

    def _publish(self, *, two_up: bool = True) -> None:
        if self.busy or self.editor.resume_if_open():
            return
        if self.export_status:
            self.export_status.clear()
            self._hint()
        self._flow().publish(two_up=two_up)

    def _published(self, path: Path) -> None:
        if self.export_status:
            self.export_status.finished(path)
            self.export_status.grid()

    def _close(self) -> None:
        # Windows may send WM_CLOSE from the taskbar while the grab is released.
        if self.busy or self.editor.resume_if_open():
            return
        self._flush_wheel_zoom()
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
            # A zoom can change scrollbar visibility just before closing.
            # Do not leave a pending resize callback on a destroyed window.
            self._cancel_resize()
            self._page_cache.clear()
            self._text_cache.clear()
            self._page_text = self._text_page = None
            self.doc.close()
        self.backups.close()
        self.root.destroy()

    def _run(self, message: str, operation: Callable, on_success: Callable,
             *, on_error: Callable | None = None, task: messages.Task = "open",
             progress: queue.SimpleQueue[ExportProgress] | None = None,
             control: ExportControl | None = None) -> None:
        """Pause edits while a worker owns the project. Only Tk polls the queue."""
        if self.busy:
            return
        if self.project is not None:
            self._restore_marks()
            self._flush_wheel_zoom()
            self._cancel_gesture()
            self.picker.cancel()
        if self._hint_after_id is not None:
            self.root.after_cancel(self._hint_after_id)
            self._hint_after_id = None
        self.busy = True
        for button in self.actions:
            button.state(["disabled"])
        self._export = control
        if progress is not None:
            self._preview.hide()
            # Search may have scheduled a full layout just before Publish.
            # Do not let it starve the Cancel button while the worker runs.
            if self._resize_after_id is not None:
                self._cancel_resize()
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
            self._update_history_buttons()
            if self.project:
                self._hint()
            else:
                self.status.configure(text=HOME_VERSION)
            # Only restore editing once the worker has released the document
            # and its temporary file. A queued confirmation may now be stale.
            if control and control.cancelled:
                self._notice("PDFの発行をキャンセルしました")
                return
            try:
                if error:
                    raise error
                on_success(result)
            except Exception as exc:
                if on_error:
                    on_error()
                # SaveFlow returns None only after a successful replacement.
                # A pending decision or a caught I/O error is not a commit.
                notice = messages.task_notice(task, exc, completed=error is None and result is None)
                messagebox.showerror(notice.title, notice.message, parent=self.root)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(60, poll)

    def _next_zoom(self, steps: int) -> int:
        # Clamp each step in input order, including reversals at 50% or 400%.
        current = self._wheel_zoom[0] if self._wheel_zoom else self.zoom_percent
        index = ZOOM_LEVELS.index(current) + steps
        return ZOOM_LEVELS[max(0, min(index, len(ZOOM_LEVELS) - 1))]

    def _current_view(self) -> ViewState | None:
        self._flush_wheel_zoom()
        if not self.page_layout:
            return self._initial_view
        # The top edge stays stable when the horizontal scrollbar appears.
        # In a page gap use a small negative offset from the upcoming page.
        top = self.canvas.canvasy(0)
        page = next((i for i, box in enumerate(self.page_layout)
                     if box["y0"] + box["height"] > top), len(self.page_layout) - 1)
        x, y = self._page_point(self.canvas.winfo_width() // 2, 0, page)
        return ViewState(page, x, y, self.zoom_percent)

    def _visit(self) -> Visit:
        # Only called with a laid-out document. A view is page-local and
        # remains useful after the user resizes the window.
        view = self._current_view()
        assert view is not None
        requested = self._page_request
        page = requested[1] if requested and requested[0] == self.canvas.canvasy(0) else None
        label = page if page is not None else self._center_page(self.canvas.canvasy(0))
        return Visit(view, page if page is not None and page != view.page else None, label)

    def _move_view(self, *, forward: bool) -> str:
        if not self._can_zoom() or self.editor.resume_if_open():
            return "break"
        target = self.session.navigation.move(self._visit(), forward=forward)
        if target is None:
            return "break"
        self._preview.hide()
        self.picker.cancel()
        if self.search:
            self.search.stay_here()
        self._clear_list_selection()
        self._page_request = None
        view = target.view
        if view.zoom != self.zoom_percent or self._layout_width != self.canvas.winfo_width():
            self.zoom_percent = view.zoom
            self._rebuild_page_layout(restore=view)
        else:
            box = self.page_layout[view.page]
            self._scroll_to_point(box["x0"] + self.zoom * view.x,
                                  box["y0"] + self.zoom * view.y, margin=0)
        if target.requested_page is not None:
            self._page_request = (self.canvas.canvasy(0), target.requested_page)
            self._update_current_page_label(self.canvas.yview()[0])
        self._hint()
        return "break"

    def _can_zoom(self) -> bool:
        return bool(self.page_layout and not self.busy and self._gesture is None
                    and not self._selection)

    def _queue_wheel_zoom(self, steps: int, x: int, y: int) -> None:
        if not self._can_zoom():
            return
        percent = self._next_zoom(steps)
        if self._wheel_zoom is None and percent == self.zoom_percent:
            return
        self._wheel_zoom = (percent, x, y)
        # A fixed window gives feedback even during a long wheel gesture.
        # Only the final level and most recent pointer need to be rendered.
        if self._zoom_after_id is None:
            self._zoom_after_id = self.canvas.after(WHEEL_ZOOM_MS, self._apply_wheel_zoom)

    def _apply_wheel_zoom(self) -> None:
        pending = self._wheel_zoom
        self._wheel_zoom = self._zoom_after_id = None
        if pending:
            self._zoom_at(*pending)

    def _flush_wheel_zoom(self) -> None:
        # Keep clicks, navigation and saved coordinates in event order.
        if self._zoom_after_id is not None:
            self.canvas.after_cancel(self._zoom_after_id)
            self._apply_wheel_zoom()

    def _zoom_center(self, percent: int) -> None:
        self._flush_wheel_zoom()
        self._zoom_at(percent, self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2)

    def _zoom_at(self, percent: int, x: int, y: int) -> None:
        if not self._can_zoom() or percent == self.zoom_percent:
            return
        self.zoom_percent = percent
        self._rebuild_page_layout((x, y))

    def _rebuild_page_layout(self, anchor: tuple[int, int] | None = None, *,
                             restore: ViewState | None = None) -> None:
        width = self.canvas.winfo_width()
        if width <= 2:
            return
        # Preserve the actual page point under the mouse. Using a fraction of
        # the entire document would also scale the fixed gaps between pages.
        if not self.page_layout:
            restore, self._initial_view = self._initial_view, None
        if restore is not None:
            page, pdf_x, pdf_y = restore.page, restore.x, restore.y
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
        self._gesture = self._handles = None
        gap = self.px(PAGE_GAP_PX)
        self.canvas.delete("all")
        self._photos.clear()
        self._rendered_bounds.clear()
        self._page_request = None
        # open_document already measured rotated and mixed-size pages.
        sizes = self.project.page_sizes
        self.page_layout, self.zoom, extent, total_height = arrange(sizes, width, self.zoom_percent, gap)
        self.zoom_label.configure(text=f"{self.zoom_percent}%")
        if extent > width:
            self.hsb.grid(row=1, column=0, sticky="ew", pady=(self.px(6), 0))
        else:
            self.hsb.grid_remove()
        self.canvas.configure(scrollregion=(0, 0, extent, total_height))
        if page is not None:
            box = self.page_layout[page]
            if restore is not None:
                # A negative offset represents the fixed gap above a page.
                # Only restore within this page, even for hand-edited metadata.
                pdf_y = max(-gap / self.zoom, min(pdf_y, box["height"] / self.zoom))
            self.canvas.xview_moveto((box["x0"] + pdf_x * self.zoom - x) / extent)
            self.canvas.yview_moveto((box["y0"] + pdf_y * self.zoom - y) / total_height)
        self._render_visible_pages(layout_changed=True)
        self._update_current_page_label(self.canvas.yview()[0])
        self._hint()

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
        self._page_cache.retain_visible(visible)
        for i in self._photos.keys() - visible:
            self.canvas.delete(f"page-{i}")
            del self._photos[i], self._rendered_bounds[i]
        for i in sorted(visible):
            box = self.page_layout[i]
            clip = crop(box, (left, top, width, height), self._rendered_bounds.get(i))
            if clip is None:
                continue
            bitmap = self._page_cache.render(i, box, clip, self.zoom, self.zoom_percent)
            self.canvas.delete(f"page-{i}")
            self._photos[i] = ImageTk.PhotoImage(bitmap.image(), master=self.canvas)
            self._rendered_bounds[i] = bitmap.bounds
            updated.add(i)
            item = self.canvas.create_image(box["x0"] + bitmap.x, box["y0"] + bitmap.y,
                                            anchor="nw", image=self._photos[i], tags=(f"page-{i}",))
            self.canvas.tag_lower(item)
        if layout_changed:
            self._draw_pins()
        else:
            self._sync_pin_pages(updated)
        self._update_cursor()

    def _cancel_resize(self) -> None:
        if self._resize_after_id is not None:
            self.root.after_cancel(self._resize_after_id)
            self._resize_after_id = None

    def _on_canvas_configure(self, _event) -> None:
        if self._export is not None:
            self._deferred_layout = True
            return
        self._cancel_resize()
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
            self._pin_layout.centers.update(pin_positions(
                [pin for _, pin in rows], self.doc[page], first_number=rows[0][0]))

    def _draw_pins(self, *, force: bool = True) -> None:
        self._preview.hide()
        self._hide_handles()
        comments = self.record.comments
        if self._edit_preview is not None:
            edit = self.session.pending
            if edit and edit.new_point:
                # Number and place the temporary row exactly as after Add.
                # Keep its identity stable while the preview colour changes.
                comments = [*comments, edit.base]
        changed = self._pin_layout.update(comments)
        self._sync_pin_pages(set(self._pin_items) if force else changed)
        if self._listed_pin:
            self._mark_listed_pin()
        elif self.search and self.search.active:
            self._show_search_hit(self.search.active, jump=False)

    def _sync_pin_pages(self, changed: set[int]) -> None:
        # Keep overlay lifetimes tied to the same viewport crops as the
        # manuscript. Scrolling evicts both Tk images and hit-test entries.
        for page in (self._pin_items.keys() - self._photos.keys()) | (changed & self._pin_items.keys()):
            for item in self._pin_items.pop(page):
                self.canvas.delete(item)
                # Draft highlights and numbers are visible but never clickable.
                self._comment_items.pop(item, None)
            self._highlight_photos.pop(page, None)

        added = (self._photos.keys() & self._pin_layout.rows.keys()) - self._pin_items.keys()
        # A new selection can be the only mark on the page. Keep it in this
        # overlay pass so it survives relayout, scrolling and draft recovery.
        draft = self._edit_preview
        if draft and draft.page in self._photos and draft.page not in self._pin_items:
            added.add(draft.page)
        for page in sorted(added):
            self._place_page(page)
            self._pin_items[page] = []
            rows = self._pin_layout.rows.get(page, ())
            for _, pin in rows:
                if pin.selection and not (draft and pin.id == draft.id):
                    self._draw_range(page, pin.selection, pin=pin)
            if draft and draft.page == page and draft.selection:
                self._draw_range(page, draft.selection, pin=draft)
            box = self.page_layout[page]
            for number, pin in rows:
                x, y = pdfview.pdf_point_to_canvas(*self._pin_layout.centers[pin.id], self.zoom)
                self._draw_number(pin, number, box["x0"] + x, box["y0"] + y)
        if added:
            for tag in ("search", "listed", "selection", "grip"):
                self.canvas.tag_raise(tag)

    def _draw_number(self, pin: CommentPin, number: int, x: float, y: float, *,
                     preview: bool = False) -> None:
        radius = self._pin_radius(number)
        tag = "selection" if preview else "pin"
        draft = self._edit_preview
        color = draft.color if draft and draft.id == pin.id else pin.color
        pixels = marker_image(number, color, radius, BLUE if preview else None)
        photo = ImageTk.PhotoImage(pixels, master=self.canvas)
        item = self.canvas.create_image(x, y, image=photo, tags=tag, state=self._mark_state())
        if preview:
            self._selection_photos.append(photo)
        else:
            self._highlight_photos.setdefault(pin.page, []).append(photo)
            if draft is None or draft.id != pin.id:
                self._comment_items[item] = pin
            self._pin_items[pin.page].append(item)

    def _pin_radius(self, number: int) -> int:
        # Scale with the manuscript until the comfortable screen size (30/34
        # px at 125% DPI). Never exceed the space reserved for the PDF circle.
        radius = pin_radius_pt(number)
        return max(1, round(radius * min(self.zoom, 12 * self.UI_SCALE / PIN_RADIUS_PT)))

    def _draw_range(self, page: int, selection: TextSelection, *,
                    pin: CommentPin | None = None) -> None:
        # Canvas rectangles have no alpha channel. Use small RGBA overlays so
        # dragging never requires rendering the PDF or copying a whole page.
        preview = pin is None
        photos = self._selection_photos if preview else self._highlight_photos.setdefault(page, [])
        clip = None if preview else self._rendered_bounds.get(page)
        tag = "selection" if preview else "highlight"
        if pin is not None and pin is self._edit_preview:
            tag = "draft"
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
                                            anchor="nw", image=photo, tags=(tag,), state=self._mark_state())
            if pin is not None:
                if pin is not self._edit_preview:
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
        self._copy_feedback = ""
        self._hint()

    def _copy_selection(self, _event=None) -> str:
        # This binding belongs to the focused selection button only. Leave
        # the grab and range intact for Shift+arrows, Enter, Ctrl+F or Esc.
        selection = self._selection
        if self.busy or not self._pending_range or not selection:
            return "break"
        text = join_original(selection.text)
        if text:
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
            except tk.TclError:
                self._copy_feedback = "コピーできませんでした"
            else:
                self._copy_feedback = "コピーしました"
            self._hint()
        return "break"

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
        was_open = menu.winfo_manager()
        if was_open:
            menu.grab_release()
            menu.place_forget()
            if menu.focus_get() == menu:
                self.canvas.focus_set()
        self.canvas.delete("selection")
        self._selection_photos.clear()
        self._pending_range = None
        if was_open:
            self._copy_feedback = ""
            self._hint()

    @property
    def _selection(self) -> TextSelection | None:
        target = self._gesture.target if self._gesture else self._pending_range
        return target.selection if isinstance(target, TextDrag) else None

    @property
    def _pin_drag(self) -> PinDrag | None:
        target = self._gesture.target if self._gesture else None
        return target if isinstance(target, PinDrag) else None

    def _page_at_canvas_y(self, canvas_y: float) -> int | None:
        for index, layout in enumerate(self.page_layout):
            if layout["y0"] <= canvas_y < layout["y0"] + layout["height"]:
                return index
        return None

    def _choose_page(self, _event=None) -> str:
        if not self.busy and self._gesture is None and not self._selection:
            return self.picker.begin()
        return "break"

    def _scroll_to_page(self, delta: int) -> None:
        if self.page_layout:
            target = max(0, min(len(self.page_layout) - 1, self.page_index + delta))
            self._go_to_page(target)

    def _go_to_page(self, target: int) -> None:
        if self.busy or not 0 <= target < len(self.page_layout):
            return
        origin = self._visit()
        if self.search:
            self.search.stay_here()
        self._clear_list_selection()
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
        self.session.navigation.record(origin, self._visit())
        self._hint()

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
        page = self._center_page(top_fraction * total_height)
        if self._page_request and self._page_request[0] == self.canvas.canvasy(0):
            page = self._page_request[1]
        else:
            self._page_request = None
        self.page_index = page
        self.page_label.configure(text=f"{page + 1} / {len(self.page_layout)}")

    def _center_page(self, top: float) -> int:
        center = top + self.canvas.winfo_height() / 2
        # When the centre is in a gap, use the following page.
        return next((i for i, box in enumerate(self.page_layout)
                     if box["y0"] + box["height"] > center), len(self.page_layout) - 1)

    def _mark_state(self) -> str:
        return "hidden" if self._marks_hidden else "normal"

    def _set_marks_hidden(self, hidden: bool) -> None:
        # Reuse the current bitmaps and hit targets. Newly scrolled pages
        # inherit the same state when their canvas items are created.
        self._marks_hidden = hidden
        for tag in ("pin", "highlight", "listed", "comment-ring"):
            self.canvas.itemconfigure(tag, state=self._mark_state())
        self._update_cursor()
        self._hint()

    def _hide_marks(self, event: tk.Event) -> str | None:
        if (event.state & CONTROL_MASK or self.busy or self._gesture or self._selection
                or self.editor.read_input is not None):
            return None
        if not self._marks_hidden:
            self._preview.hide()
            self._hide_handles()
            self._set_marks_hidden(True)
        return "break"

    def _restore_marks(self, _event=None) -> None:
        if self._marks_hidden:
            self._set_marks_hidden(False)

    def _on_canvas_button_press(self, event) -> None:
        self._preview.hide()
        if self.busy or self._marks_hidden:
            return
        if self._selection:
            # Also handle a press already queued before the popup took the grab.
            self._clear_selection()
            self._gesture = None
            return
        self._flush_wheel_zoom()
        self._clear_selection()
        self.canvas.focus_set()
        pin_drag = None
        side = self._handle_at(event.x, event.y)
        if side is not None:
            pin_drag = PinDrag.resize(self._handles, side)
        else:
            self._hide_handles()
            pin = self._comment_at(event.x, event.y)
            if pin and pin.selection is None:
                pin_drag = PinDrag(pin, self._pin_layout.centers[pin.id])
        self._gesture = PointerGesture((event.x, event.y), pin_drag)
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
        if self._gesture is None:
            self._hide_handles()
            self.canvas.configure(cursor="arrow")
            self._set_hover_action("")

    def _set_hover_action(self, action: str) -> None:
        # Motion events are frequent. Measure the footer only on transitions.
        if action != self._hover_action:
            self._hover_action = action
            self._hint()

    def _update_cursor(self) -> CommentPin | None:
        # A drag owns its starting page until selection or panning ends.
        if (self._export is not None or self._pointer is None
                or self._gesture is not None or self._selection):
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
        if cursor == "sb_h_double_arrow":
            action = "ドラッグで選択範囲を調整"
        elif pin is not None and pin.selection:
            action = "クリックで編集　両端をドラッグで範囲調整" if self._handles.ends else "クリックで編集"
        elif pin is not None:
            action = "クリックで編集　ドラッグで移動"
        else:
            action = ""
        self._set_hover_action(action)
        return pin

    def _comment_at(self, x: int, y: int) -> CommentPin | None:
        """Pick the topmost mark at a viewport point, using its drawn geometry."""
        if self._marks_hidden or not self._comment_items:
            return None
        cx, cy = self.canvas.canvasx(x), self.canvas.canvasy(y)
        # Tk returns items from back to front. Circles sit above highlights,
        # and each highlighted line is separate so gaps stay clickable.
        for item in reversed(self.canvas.find_overlapping(cx, cy, cx, cy)):
            if item not in self._comment_items:
                continue
            if "pin" in self.canvas.gettags(item):
                # The transparent corners of the square image must not steal
                # clicks from text or a highlight immediately underneath.
                x0, y0, x1, y1 = self.canvas.bbox(item)
                if (cx - (x0 + x1) / 2) ** 2 + (cy - (y0 + y1) / 2) ** 2 > ((x1 - x0) / 2) ** 2:
                    continue
            return self._comment_items[item]
        return None

    def _text_at(self, x: int, y: int) -> Position | None:
        page = self._page_at_canvas_y(self.canvas.canvasy(y))
        if page is None or self.doc is None:
            return None
        return self._text_for(page).locate(*self._page_point(x, y, page))

    def _text_for(self, page: int) -> PageText:
        if self._text_page != page or self._page_text is None:
            self._page_text = self._text_cache.get(page)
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
        elif self._gesture is not None:
            self._cancel_gesture()
        elif self._selection:
            self._clear_selection()
        else:
            return self.search.hide() if self.search else None
        return "break"

    def _cancel_gesture(self, _event=None) -> None:
        if self._gesture is None:
            return
        drag = self._pin_drag
        self._gesture = None
        if drag:
            self._finish_pin_drag(drag, commit=False)
        else:
            self._clear_selection()

    def _preview_pin_drag(self, drag: PinDrag, x: int, y: int) -> None:
        page = drag.pin.page
        bounds = self.doc[page].rect
        px, py = self._page_point(x, y, page)
        candidate = None
        if (0 <= px <= bounds.width and 0 <= py <= bounds.height
                and 0 <= x < self.canvas.winfo_width() and 0 <= y < self.canvas.winfo_height()):
            start_x, start_y = self._page_point(*self._gesture.start, page)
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

    def _finish_pin_drag(self, drag: PinDrag, *, commit: bool) -> None:
        self._clear_selection()
        if (commit and drag.candidate is not None
                and self.session.change(drag.pin, drag.candidate)):
            self._changed()
            self._checkpoint()
        else:
            self._draw_pins()
            self._update_cursor()
            self._hint()

    def _update_selection(self, event, drag: TextDrag) -> None:
        if self._page_text is None or self._text_page is None:
            return
        point = self._page_point(event.x, event.y, self._text_page)
        end = self._page_text.locate(*point, nearest=True)
        if end is None or end == drag.end:
            return
        # Match the visible edge when the pointer lands on trailing space.
        # The first arrow press can then move the highlight immediately.
        row, index = end
        if not self._page_text.lines[row].chars[index].text.strip():
            end = self._page_text.step(end, -1 if end > drag.start else 1)
        self._select_to(drag, end)

    def _select_to(self, drag: TextDrag, end: Position) -> None:
        drag.end = end
        drag.selection = self._page_text.select(drag.start, end)
        self.canvas.delete("selection")
        self._selection_photos.clear()
        self._draw_range(self._text_page, drag.selection)

    def _step_selection(self, direction: int) -> str:
        # Only the focused action button owns Shift+arrows. Selection in
        # search fields and comment editors keeps the native Tk bindings.
        drag = self._pending_range
        if drag is None or drag.selection is None or drag.end is None:
            return "break"
        end = self._page_text.step(drag.end, direction)
        if end == drag.end:
            return "break"
        self._select_to(drag, end)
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
        left = end < drag.start or (end == drag.start and direction < 0)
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
        gesture = self._gesture
        if gesture is None:
            return
        starting = not gesture.moved
        if not gesture.advance(event.x, event.y, DRAG_THRESHOLD_PX * self.UI_SCALE, self._text_at):
            return
        drag = gesture.target
        if isinstance(drag, PinDrag):
            if starting:
                # Keep the record and the PDF rendering untouched until drop.
                drag.number = self._pin_layout.number_for(drag.pin)
                for item, owner in self._comment_items.items():
                    if owner is drag.pin:
                        self.canvas.itemconfigure(item, state="hidden")
                self.canvas.delete("search")
                self.canvas.configure(cursor="sb_h_double_arrow" if drag.handles else "fleur")
            self._preview_pin_drag(drag, event.x, event.y)
        elif isinstance(drag, TextDrag):
            self._update_selection(event, drag)
        else:
            self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_canvas_button_release(self, event) -> None:
        gesture = self._gesture
        if gesture is None:
            return
        # A quick drag may only deliver a press and a release.
        start = gesture.start
        self._on_canvas_b1_motion(event)
        self._gesture = None
        drag = gesture.target
        if isinstance(drag, PinDrag):
            if gesture.moved:
                self._pointer = (event.x, event.y)
                self._finish_pin_drag(drag, commit=True)
                return
            # A click on a grip must never create or open a comment.
            if drag.handles:
                return
        if isinstance(drag, TextDrag) and drag.selection:
            self._pending_range = drag
            self._show_selection_menu(event.x, event.y)
            return
        if gesture.moved:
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
        if self._gesture is not None:
            return "break"
        if event.num in (4, 5):
            steps = 1 if event.num == 4 else -1
        elif event.delta:
            steps = int(event.delta / 120) or (1 if event.delta > 0 else -1)
        else:
            return "break"
        self._pointer = (event.x, event.y)
        if event.state & CONTROL_MASK:
            self._queue_wheel_zoom(steps, event.x, event.y)
        else:
            self._flush_wheel_zoom()
            self.canvas.yview_scroll(-steps * self.px(60), "units")
        return "break"

    def _open_comment_dialog(self, page: int, pdf_x: float, pdf_y: float,
                             existing: CommentPin | None = None, *,
                             selection: TextSelection | None = None,
                             draft: CommentPin | None = None,
                             after_edit: Callable[[], None] | None = None) -> None:
        if self.busy or self.editor.resume_if_open():
            return

        self._restore_marks()
        # A pending hover timer must not supersede the editor preview.
        self._preview.hide()
        edit = self.session.begin(page, pdf_x, pdf_y, existing, selection)

        def preview_color(color: str) -> None:
            current = self._edit_preview
            if current is not None and current.color == color:
                return
            self._edit_preview = replace(edit.base, color=color)
            if edit.new_point and current is None:
                self._draw_pins(force=False)
            else:
                # Recolour only this page, reusing the collision calculation.
                self._sync_pin_pages({page})

        def commit(text: str, color: str) -> None:
            if self.session.commit(edit, text, color):
                if edit.new_point:
                    # The committed row now has the same ID as the draft.
                    self._edit_preview = None
                self._changed()

        def remove() -> None:
            if existing and self.session.change(existing, None):
                self._changed()

        def closed() -> None:
            if self._edit_preview is not None:
                self._edit_preview = None
                if edit.new_point:
                    # Cancel also restores numbers on subsequent pages.
                    self._draw_pins(force=False)
                else:
                    # Even text-only edits must restore the original hit targets.
                    self._sync_pin_pages({page})
            self.session.pending = None
            self._checkpoint()
            if after_edit:
                after_edit()

        self.editor.open(page, existing, selection, self.session.color, commit, remove,
                         draft=draft, on_close=closed, on_color=preview_color)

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
        if self.comment_list is None:
            self.comment_list = CommentList(
                self.root, self.UI_SCALE, can_edit=self._can_search,
                edit=self._edit_pin, search=self._open_search, locate=self._locate_comment,
                end_browse=lambda: self.session.navigation.finish("list"))
            self._bind_history(self.comment_list.window)
        self.comment_list.show(self.record.comments)

    def _clear_list_selection(self) -> None:
        if self._listed_pin:
            self.comment_list.clear_selection()

    def _mark_listed_pin(self) -> tuple[float, float] | None:
        """The ring, like a search hit, is a non-interactive overlay."""
        self.canvas.delete("listed")
        pin = next((p for p in self.record.comments if p.id == self._listed_pin), None)
        if pin is None or pin.page >= len(self.page_layout):
            return None
        self._place_page(pin.page)
        cx, cy = self._pin_layout.centers[pin.id]
        box = self.page_layout[pin.page]
        x, y = box["x0"] + cx * self.zoom, box["y0"] + cy * self.zoom
        radius = self._pin_radius(self._pin_layout.number_for(pin)) + self.px(5)
        self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                outline=BLUE, width=max(2, self.px(2)), tags="listed",
                                state=self._mark_state())
        return x, y

    def _locate_comment(self, pin: CommentPin | None) -> None:
        if pin is None:
            self._listed_pin = None
            self.canvas.delete("listed")
            if self.search and self.search.active and not self.busy:
                self._show_search_hit(self.search.active, jump=False)
            return
        if not self.page_layout:
            return
        origin = self._visit()
        if self.search:
            self.search.stay_here()
        self._preview.hide()
        self.canvas.delete("search")
        self._listed_pin = pin.id
        point = self._mark_listed_pin()
        if point:
            self._scroll_to_point(*point, margin=self.comment_list.preview_margin(self.canvas))
            self.session.navigation.record(origin, self._visit(), "list")
            self._hint()

    def _edit_pin(self, pin_id: str, after_edit: Callable[[], None] | None = None) -> None:
        pin = next((pin for pin in self.record.comments if pin.id == pin_id), None)
        if pin is None or self.busy:
            return
        self._flush_wheel_zoom()
        if pin.page < len(self.page_layout):
            self._place_page(pin.page)
            cx, cy = self._pin_layout.centers[pin.id]
            box = self.page_layout[pin.page]
            self._scroll_to_point(box["x0"] + cx * self.zoom, box["y0"] + cy * self.zoom,
                                  margin=self.px(16))
        self._open_comment_dialog(pin.page, pin.pdf_x, pin.pdf_y, pin, after_edit=after_edit)
