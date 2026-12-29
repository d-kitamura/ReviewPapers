"""Shared typography, drawing primitives and colors for the desktop UI."""

from __future__ import annotations

import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageDraw, ImageTk

from packages.review import APP_ICON
from packages.review.record import COLORS

INK = "#172B42"
MUTED = "#53677C"
TEAL = "#006F68"
LINE = "#D4DFE6"
PAPER = "#FFFFFF"
DESK = "#E9F0F4"
CANVAS = "#DBE5EB"
FAMILY = "Yu Gothic UI"


def setup(root: tk.Tk, scale: float) -> None:
    global FAMILY
    # Tk snapshots the images and also applies this default to new dialogs.
    with Image.open(APP_ICON) as icon:
        photos = [ImageTk.PhotoImage(icon.ico.getimage(size), master=root)
                  for size in sorted(icon.ico.sizes())]
        root.iconphoto(True, *photos)
    if FAMILY not in font.families(root):
        FAMILY = font.nametofont("TkDefaultFont").actual("family")
    root.configure(bg=DESK)
    root.option_add("*Font", (FAMILY, 10))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=PAPER, foreground=INK, font=(FAMILY, 10),
                    bordercolor=LINE, lightcolor=PAPER, darkcolor=PAPER,
                    troughcolor=DESK, focuscolor=TEAL)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Heading.TLabel", font=(FAMILY, 12, "bold"))
    style.map("Page.TEntry", fieldbackground=[("invalid", "#FFE4E0")])
    style.configure("Export.Horizontal.TProgressbar", background=TEAL, troughcolor=DESK,
                    bordercolor=LINE, lightcolor=TEAL, darkcolor=TEAL)
    style.configure("TButton", padding=(round(13 * scale), round(7 * scale)),
                    font=(FAMILY, 10, "bold"), relief="raised", borderwidth=1, anchor="center")
    style.map("TButton", background=[("pressed", "#D3E6EA"), ("active", "#EFF6F9")],
              foreground=[("disabled", "#8294A4")], bordercolor=[("focus", TEAL)])
    style.configure("Primary.TButton", background=TEAL, foreground=PAPER,
                    focuscolor=PAPER, bordercolor=TEAL, lightcolor=TEAL, darkcolor=TEAL)
    states = [("disabled", "#88ABA9"), ("pressed", "#004F4A"), ("active", "#00847B")]
    style.map("Primary.TButton", background=states, bordercolor=states,
              lightcolor=states, darkcolor=states, foreground=[("disabled", PAPER)])
    style.configure("Publish.TMenubutton", background=TEAL, foreground=PAPER, arrowcolor=PAPER,
                    bordercolor=TEAL, lightcolor=TEAL, darkcolor=TEAL,
                    padding=(round(5 * scale), 0), arrowsize=round(13 * scale))
    style.map("Publish.TMenubutton", background=states, bordercolor=states,
              lightcolor=states, darkcolor=states, arrowcolor=[("disabled", PAPER)])
    for name in ("Toolbar.TButton", "Toolbar.Primary.TButton"):
        style.configure(name, padding=(round(10 * scale), round(7 * scale)))
    style.configure("Delete.TButton", foreground="#AB2A45")
    style.configure("Small.TButton", padding=(round(9 * scale), round(3 * scale)))
    style.configure("Treeview", rowheight=round(36 * scale), fieldbackground=PAPER)
    style.configure("Treeview.Heading", background=DESK, padding=6, font=(FAMILY, 10, "bold"))
    style.map("Treeview", background=[("selected", "#DCF2EF")], foreground=[("selected", INK)])
    style.configure("TPanedwindow", background=LINE)
    style.configure("Sash", sashthickness=round(6 * scale), gripcount=0)


def paper_icon(parent: tk.Widget, scale: float) -> ttk.Label:
    """Show the same artwork as the executable, at the current display DPI."""
    size = round(96 * scale)
    with Image.open(APP_ICON) as icon:
        photo = ImageTk.PhotoImage(icon.resize((size, size), Image.Resampling.LANCZOS), master=parent)
    label = ttk.Label(parent, image=photo)
    label.image = photo  # A label, unlike wm iconphoto, needs a live Tk image.
    return label


def _swatch(parent: tk.Widget, color: str, size: int, checked: bool) -> ImageTk.PhotoImage:
    # Draw at high resolution so the circles and ticks stay crisp on high DPI.
    image = Image.new("RGBA", (96, 96))
    draw = ImageDraw.Draw(image)
    draw.ellipse((6, 6, 89, 89), fill=color)
    if checked:
        draw.ellipse((3, 3, 92, 92), outline=INK, width=6)
        draw.line([(25, 47), (42, 63), (71, 32)], fill=INK, width=9, joint="curve")
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=parent)


def color_picker(parent: tk.Widget, selected: tk.StringVar, scale: float) -> ttk.Frame:
    """Use native radio buttons so Tab and Space also work without a mouse."""
    frame = ttk.Frame(parent)
    ttk.Label(frame, text="コメント色", style="Muted.TLabel").pack(side="left", padx=(0, 8))
    for key, (name, color) in COLORS.items():
        size = round(22 * scale)
        swatches = (_swatch(frame, color, size, False), _swatch(frame, color, size, True))
        button = tk.Radiobutton(
            frame, variable=selected, value=key, text=" " + name, indicatoron=False,
            image=swatches[0], selectimage=swatches[1], compound="left",
            bg=PAPER, fg=INK, activebackground=DESK, selectcolor=PAPER,
            highlightbackground=PAPER, highlightcolor=TEAL, highlightthickness=1,
            relief="flat", offrelief="flat", borderwidth=0, cursor="hand2",
            padx=round(4 * scale), pady=round(3 * scale),
        )
        button.swatches = swatches  # Keep Tk's named images alive with the widget.
        button.pack(side="left", padx=1)
    return frame
