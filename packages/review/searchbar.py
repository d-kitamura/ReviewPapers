"""Non-modal find bar for the single-document review workspace."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import threading
from time import monotonic
import tkinter as tk
from tkinter import ttk

from packages.review import style
from packages.review.tkinput import bind_ime_text
from packages.review.search import Match, Source, find_all


SCOPES = ("本文とコメント", "本文", "コメント")


@dataclass(frozen=True)
class SearchActions:
    """Only the UI thread calls these hooks, including the page reader."""
    page_count: int
    read_page: Callable[[int], Source]
    comments: Callable[[], list[Source]]
    can_search: Callable[[], bool]
    focus: Callable[[], None]
    before_jump: Callable[[], None]
    paused: Callable[[], bool]
    ready: Callable[[], bool]
    display: Callable[[Match, bool], None]
    edit: Callable[[str], None]
    end_search: Callable[[], None]


class SearchBar(ttk.Frame):
    """Keep the original PDF and editor usable while the bar is open."""

    def __init__(self, root: tk.Tk, body: tk.Frame, canvas: tk.Canvas,
                 px: Callable[[int], int], actions: SearchActions):
        super().__init__(root, padding=(px(16), 2, px(16), px(8)))
        self.canvas = canvas
        self.actions = actions
        self.body = body
        self.pages: list[Source] = []
        self.hits: list[Match] = []
        self.index = 0
        self._timer = None
        self._future: Future | None = None
        self._cancel = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="find")
        self._previous: Match | None = None
        self._direction = 1
        self._auto_jump = True
        self.columnconfigure(0, weight=1)
        self.query = tk.StringVar(self)
        self.entry = ttk.Entry(self, textvariable=self.query, width=10)
        self.entry.grid(row=0, column=0, sticky="ew", ipady=px(4))
        bind_ime_text(self.entry)
        self.scope = ttk.Combobox(self, state="readonly", values=SCOPES, width=14)
        self.scope.current(0)
        self.scope.grid(row=0, column=1, padx=px(8))
        self.count = ttk.Label(self, text="", anchor="center", width=13)
        self.count.grid(row=0, column=2)
        self.prev = ttk.Button(self, text="前へ", command=lambda: self.step(-1),
                               style="Small.TButton", width=5)
        self.next = ttk.Button(self, text="次へ", command=lambda: self.step(1),
                               style="Small.TButton", width=5)
        close = ttk.Button(self, text="閉じる", command=self.hide, style="Small.TButton", width=6)
        for col, button in enumerate((self.prev, self.next, close), start=3):
            button.grid(row=0, column=col, padx=(px(5), 0))

        detail = ttk.Frame(self)
        detail.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(px(4), 0))
        detail.columnconfigure(1, weight=1)
        p = style.colors(detail)
        self.location = ttk.Label(detail, foreground=p.accent)
        self.location.grid(row=0, column=0, sticky="w")
        self.snippet = tk.Text(detail, height=1, width=1, borderwidth=0, highlightthickness=0,
                               wrap="none", bg=p.panel, fg=p.ink, state="disabled",
                               font=(style.FAMILY, 10), takefocus=False, exportselection=False)
        self.snippet.tag_configure("match", foreground="#103D63", background="#A8DEFF")
        self.snippet.grid(row=0, column=1, sticky="ew", padx=px(8))
        self.edit = ttk.Button(detail, text="コメントを編集", command=self.edit_comment,
                               style="Small.TButton")
        self.edit.grid(row=0, column=2, sticky="e")
        # Reserve the same row height for PDF and comment matches. Otherwise
        # each step would resize the canvas and disturb the scroll position.
        detail.rowconfigure(0, minsize=self.edit.winfo_reqheight())
        self.query.trace_add("write", lambda *_: self.restart())
        self.scope.bind("<<ComboboxSelected>>", lambda _: self.restart(delay=0))
        self.entry.bind("<Return>", lambda _: self.step(1))
        self.entry.bind("<Shift-Return>", lambda _: self.step(-1))
        # A search keystroke must never undo a review operation.
        for key in ("<Control-z>", "<Control-y>", "<Control-Shift-Z>"):
            self.entry.bind(key, lambda _: "break")
        self.bind("<Destroy>", self._destroyed)
        self._reset()

    @property
    def active(self) -> Match | None:
        return self.hits[self.index] if self.hits else None

    def show(self, selection: str = "") -> str:
        if not self.actions.can_search():
            return "break"
        self.actions.focus()
        opening = not self.winfo_manager()
        if opening:
            self.pack(fill="x", before=self.body)
        if selection:
            self.actions.end_search()
            # A manuscript selection should always find the manuscript,
            # even if the last manual query was restricted to comments.
            if self.scope.current() == 2:
                self.scope.current(0)
            self.query.set(selection)  # The write trace starts the search.
        elif opening:
            self.restart(delay=0)
        self.entry.focus_set()
        self.entry.selection_range(0, "end")
        return "break"

    def hide(self) -> str | None:
        if not self.winfo_manager():
            return None
        self._stop()
        self._reset()
        self.pack_forget()
        self.actions.end_search()
        self.canvas.focus_set()
        return "break"

    def _destroyed(self, event) -> None:
        if event.widget is self:
            self._stop()
            self._pool.shutdown(wait=False, cancel_futures=True)

    def _stop(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self._cancel.set()
        if self._future is not None:
            self._future.cancel()
            self._future = None

    def _reset(self) -> None:
        self.hits = []
        self.index = 0
        self.count.configure(text="")
        self.prev.state(["disabled"])
        self.next.state(["disabled"])
        self.edit.grid_remove()
        self.location.configure(text="検索する文字列を入力してください")
        self._snippet()
        self.canvas.delete("search")

    def comments_changed(self) -> None:
        if self.winfo_manager() and self.scope.current() != 1 and self.query.get().strip():
            self.restart(delay=0, preserve=True)

    def stay_here(self) -> None:
        # A later page/list/history jump wins against an unfinished search.
        # Still populate the results, so Enter and F3 remain available.
        self._auto_jump = False

    def restart(self, *, delay: int = 220, preserve: bool = False) -> None:
        self._auto_jump = True
        self._stop()
        self._previous = self.active if preserve else None
        self._direction = 1
        self._reset()
        if not self.winfo_manager() or not self.query.get().strip():
            return
        self._cancel = threading.Event()
        self.location.configure(text="検索中…")
        self._timer = self.after(delay, self._advance)

    def _advance(self) -> None:
        self._timer = None
        if self.actions.paused():
            self._timer = self.after(80, self._advance)
            return
        scope = self.scope.current()
        try:
            if self._future is None:
                # The displayed MuPDF document belongs to the Tk thread. Read
                # short batches between events, once per manuscript, then pass
                # immutable strings only to the worker. No second PDF is opened.
                if scope != 2:
                    deadline = monotonic() + 0.010
                    while len(self.pages) < self.actions.page_count:
                        self.pages.append(self.actions.read_page(len(self.pages)))
                        if monotonic() >= deadline:
                            self.location.configure(text=f"本文を読み込み中　{len(self.pages)} / {self.actions.page_count} 頁")
                            self._timer = self.after(1, self._advance)
                            return
                sources = list(self.pages) if scope != 2 else []
                if scope != 1:
                    sources.extend(self.actions.comments())
                self.location.configure(text="検索中…")
                self._future = self._pool.submit(find_all, self.query.get(), sources, self._cancel)
            if not self._future.done() or not self.actions.ready():
                self._timer = self.after(20, self._advance)
                return
            self.hits = self._future.result()
            self._future = None
            if not self.hits:
                self.count.configure(text="0 件")
                empty = scope != 2 and not any(p.text.strip() for p in self.pages)
                message = "PDFに検索可能な文字がありません" if empty else "一致する文字列がありません"
                self.location.configure(text=message)
                return
            self.prev.state(["!disabled"])
            self.next.state(["!disabled"])
            self.index = 0 if self._direction > 0 else len(self.hits) - 1
            retained = False
            if self._previous:
                old = self._previous
                for i, hit in enumerate(self.hits):
                    if (hit.source.page == old.source.page and hit.source.pin_id == old.source.pin_id
                            and hit.start == old.start):
                        self.index = i
                        retained = True
                        break
            self._display(jump=self._auto_jump and not retained)
            self._previous = None
        except Exception as exc:
            self._stop()
            self._reset()
            self.location.configure(text="検索できませんでした")
            hint = ("メモリが不足しています。他のアプリケーションを閉じてください。"
                    if isinstance(exc, MemoryError) else "検索範囲や検索語を変えて、もう一度お試しください。")
            self._snippet(("", "", hint))

    def step(self, direction: int) -> str:
        if not self.winfo_manager():
            return self.show()
        if not self.actions.can_search():
            return "break"
        if self.hits:
            self.actions.before_jump()
            self.index = (self.index + direction) % len(self.hits)
            self._display(jump=True)
        elif self._timer is not None:
            # Enter immediately after typing requests the first hit, not the
            # second. A pending debounce must not advance the selection twice.
            self._direction = direction
            self.after_cancel(self._timer)
            self._advance()
        return "break"

    def _display(self, *, jump: bool) -> None:
        hit = self.active
        source = hit.source
        self.count.configure(text=f"{self.index + 1} / {len(self.hits)}")
        if source.pin_id is None:
            kind = "本文"
            self.edit.grid_remove()
        else:
            kind = f"コメント {source.number}"
            self.edit.grid()
        self.location.configure(text=f"{source.page + 1} 頁　{kind}")
        self._snippet(hit.excerpt())
        self.actions.display(hit, jump)

    def _snippet(self, parts: tuple[str, str, str] = ("", "", "")) -> None:
        widget = self.snippet
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        for value, tag in zip(parts, ("", "match", "")):
            widget.insert("end", value.replace("\n", " ").replace("\r", " ").replace("\t", " "), tag)
        widget.configure(state="disabled")
        if parts[1]:
            widget.see("match.first")

    def edit_comment(self) -> None:
        hit = self.active
        if hit and hit.source.pin_id:
            self.actions.edit(hit.source.pin_id)
