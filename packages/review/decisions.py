"""Modal decisions for exceptional saves and exports. Invoke only on Tk's thread."""

import tkinter as tk
from tkinter import ttk

from packages.review import style
from packages.review.messages import Notice
from packages.review.tkinput import modal_while_visible
from packages.review.reportpdf import FormulaIssue, number_label


def _show(dialog: tk.Toplevel, focus: tk.Widget) -> None:
    parent = dialog.master
    dialog.transient(parent)
    dialog.configure(bg=style.colors(dialog).panel)
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    modal_while_visible(dialog, focus)
    dialog.update_idletasks()
    width, height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
    # Keep dialog controls visible when the parent touches a screen edge.
    dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
    dialog.minsize(min(width, dialog.winfo_screenwidth()), min(height, dialog.winfo_screenheight()))
    dialog.wait_window()


def save_copy(root: tk.Tk, reason: str) -> bool:
    return _offer_copy(root, "作業ファイルの保存", reason)


def publish_copy(root: tk.Tk, reason: str) -> bool:
    return _offer_copy(root, "PDFの発行", reason)


def _offer_copy(root: tk.Tk, title: str, reason: str) -> bool:
    dialog = tk.Toplevel(root)
    dialog.title(title)
    frame = ttk.Frame(dialog, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="上書きを中止しました", style="Heading.TLabel").pack(anchor="w")
    ttk.Label(frame, text=reason + "\n編集中の内容はこの画面に残っています。別名で保存してください。",
              wraplength=440).pack(anchor="w", pady=14)
    confirmed = False

    def accept():
        nonlocal confirmed
        confirmed = True
        dialog.destroy()

    ttk.Button(frame, text="キャンセル", command=dialog.destroy).pack(side="right")
    save = ttk.Button(frame, text="別名で保存", style="Primary.TButton", command=accept)
    save.pack(side="right", padx=8)
    _show(dialog, save)
    return confirmed


def file_choice(root: tk.Tk, notice: Notice, *, action: str, button: str,
                prefer_copy: bool = False) -> str:
    """Esc, the window close button and an unconfirmed dialog always cancel."""
    dialog = tk.Toplevel(root)
    dialog.title(notice.title)
    frame = ttk.Frame(dialog, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=notice.title, style="Heading.TLabel").pack(anchor="w")
    ttk.Label(frame, text=notice.message, wraplength=460, justify="left").pack(anchor="w", pady=14)
    choice = "cancel"

    def accept(value):
        nonlocal choice
        choice = value
        dialog.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e")
    primary, secondary = (action, button), ("copy", "別名で保存")
    if prefer_copy:
        primary, secondary = secondary, primary
    initial = ttk.Button(buttons, text=primary[1], command=lambda: accept(primary[0]),
                         style="Primary.TButton")
    initial.pack(side="left", padx=(0, 8))
    ttk.Button(buttons, text=secondary[1], command=lambda: accept(secondary[0])).pack(
        side="left", padx=(0, 8))
    ttk.Button(buttons, text="キャンセル", command=dialog.destroy).pack(side="left")
    _show(dialog, initial)
    return choice


def checked_pdf(root: tk.Tk, count: int, *, two_up: bool, same_name: bool) -> str:
    # Destination checks and fields carried by the source are independent.
    # Their numbers are local to each review and cannot measure lost progress.
    title = "原稿と同じ名前のPDFです" if same_name else "修正済みの記録が含まれています"
    lines = []
    if same_name:
        lines.append("保存先のPDFは原稿と同じファイル名です。改訂した原稿の可能性があります。"
                     "上書きすると、保存先のPDFが添削結果に置き換わります。")
    if count:
        lines.append(f"保存先のPDFで修正済みのチェックを{count}件検出しました。"
                     "今回のコメントのチェック欄はすべて未チェックで発行します。")
        if two_up:
            lines.append("原稿に含まれる以前のチェック欄は、原稿を開いたときの状態で固定されます。")
        else:
            lines.append("原稿に含まれる以前のチェック欄は、原稿を開いたときの状態で残り、操作できます。")
    lines.append("保存先のPDFを残すには「別名で保存」を選んでください。")
    notice = Notice(title, "\n\n".join(lines))
    return file_choice(root, notice, action="overwrite", button="上書きする", prefer_copy=True)


def save_problem(root: tk.Tk, notice: Notice) -> str:
    return file_choice(root, notice, action="retry", button="再試行")


def check_math(root: tk.Tk, issues: list[FormulaIssue]) -> tuple[str, str | None]:
    dialog = tk.Toplevel(root)
    dialog.title("発行前の数式確認")
    frame = ttk.Frame(dialog, padding=18)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(2, weight=1)
    ttk.Label(frame, text=f"数式を表示できないコメントが{len(issues)}件あります",
              style="Heading.TLabel").grid(row=0, column=0, sticky="w")
    ttk.Label(frame, text="指摘を選んで修正できます。原文で発行すると、エラーの詳細はPDFに載りません。",
              style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 10))

    rows = ttk.Treeview(frame, columns=("location", "message"), show="headings",
                        selectmode="browse", height=min(5, len(issues)))
    rows.heading("location", text="原稿・番号")
    rows.heading("message", text="エラー内容")
    rows.column("location", width=114, stretch=False, anchor="center")
    rows.column("message", width=370)
    rows.grid(row=2, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(frame, command=rows.yview)
    scroll.grid(row=2, column=1, sticky="ns")
    rows.configure(yscrollcommand=scroll.set)
    for i, issue in enumerate(issues):
        number = number_label(issue.number)
        summary = issue.detail.strip().partition("\n")[0] or "数式を確認してください。"
        if "Undefined control sequence" in issue.detail:
            summary = "未定義のTeXコマンドがあります。"
        rows.insert("", "end", iid=str(i), values=(f"p. {issue.page + 1}   {number}", summary))

    panel = ttk.Frame(frame)
    panel.grid(row=3, column=0, columnspan=2, sticky="ew", pady=12)
    detail = tk.Text(panel, wrap="char", width=56, height=4, relief="flat", padx=7, pady=5,
                     background=style.colors(panel).desk, foreground=style.colors(panel).ink, font=(style.FAMILY, 10))
    bar = ttk.Scrollbar(panel, command=detail.yview)
    bar.pack(side="right", fill="y")
    detail.configure(yscrollcommand=bar.set)
    detail.pack(fill="both", expand=True)

    def selected():
        return issues[int(rows.selection()[0])] if rows.selection() else issues[0]

    def update(_event=None):
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        detail.insert("1.0", selected().detail)
        detail.configure(state="disabled")

    choice = ("cancel", None)

    def finish(action):
        nonlocal choice
        choice = (action, selected().pin_id if action == "edit" else None)
        dialog.destroy()

    actions = ttk.Frame(frame)
    actions.grid(row=4, column=0, columnspan=2, sticky="e")
    ttk.Button(actions, text="修正する", style="Primary.TButton",
               command=lambda: finish("edit")).pack(side="left")
    ttk.Button(actions, text="原文のまま発行",
               command=lambda: finish("publish")).pack(side="left", padx=8)
    ttk.Button(actions, text="キャンセル", command=dialog.destroy).pack(side="left")
    rows.selection_set("0")
    rows.focus("0")
    update()
    rows.bind("<<TreeviewSelect>>", update)
    rows.bind("<Return>", lambda _: finish("edit"))
    rows.bind("<Double-1>", lambda e: finish("edit") if rows.identify_row(e.y) else None)
    _show(dialog, rows)
    return choice
