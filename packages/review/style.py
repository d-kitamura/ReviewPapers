"""Shared typography and colors. A theme belongs to one Tk application."""

from __future__ import annotations

from dataclasses import dataclass
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageDraw, ImageTk

from packages.review import APP_ICON
from packages.review.record import COLORS

# Drawn over the unmodified manuscript and the color swatches in both modes.
INK = "#172B42"
FAMILY = "Yu Gothic UI"
PRIMARY = "#006F68"


@dataclass(frozen=True)
class Palette:
    ink: str
    muted: str
    accent: str
    line: str
    panel: str
    desk: str
    canvas: str
    field: str
    hover: str
    pressed: str
    selected: str
    thumb: str
    disabled: str
    warning: str
    warning_bg: str
    error: str
    invalid: str


LIGHT = Palette(
    ink=INK, muted="#53677C", accent=PRIMARY, line="#D4DFE6",
    panel="#FFFFFF", desk="#E9F0F4", canvas="#DBE5EB", field="#FFFFFF",
    hover="#EFF6F9", pressed="#D3E6EA", selected="#DCF2EF",
    thumb="#93A9B7", disabled="#8294A4", warning="#954507",
    warning_bg="#FFF0D6", error="#AB2A45", invalid="#FFE4E0",
)
DARK = Palette(
    ink="#E6EDF4", muted="#A7B9CA", accent="#5CDACA", line="#415366",
    panel="#1C2836", desk="#101923", canvas="#0D141D", field="#14202D",
    hover="#2B3D50", pressed="#354E60", selected="#204E53",
    thumb="#657E92", disabled="#8497AA", warning="#FFBF76",
    warning_bg="#4A3222", error="#FFA5B4", invalid="#582D39",
)


def colors(widget: tk.Misc) -> Palette:
    # All children (including Toplevels) use the same Tcl interpreter.
    return getattr(widget._root(), "review_palette", LIGHT)


def setup(root: tk.Tk, scale: float, *, dark: bool = False) -> None:
    global FAMILY
    with Image.open(APP_ICON) as icon:
        photos = [ImageTk.PhotoImage(icon.ico.getimage(size), master=root)
                  for size in sorted(icon.ico.sizes())]
        root.iconphoto(True, *photos)
    if FAMILY not in font.families(root):
        FAMILY = font.nametofont("TkDefaultFont").actual("family")
    root.option_add("*Font", (FAMILY, 10))
    ttk.Style(root).theme_use("clam")
    apply_theme(root, scale, dark)


def apply_theme(root: tk.Tk, scale: float, dark: bool) -> None:
    """Repaint the welcome screen in place, preserving the drop target."""
    p = root.review_palette = DARK if dark else LIGHT
    root.configure(bg=p.desk)
    # Classic Tk widgets do not inherit ttk colors. Set their defaults
    # before creating the review window, including the search popup list.
    for cls in ("Text", "Listbox", "Menu"):
        for option, value in (("background", p.field), ("foreground", p.ink),
                              ("selectBackground", PRIMARY), ("selectForeground", "white"),
                              ("insertBackground", p.ink), ("activeBackground", p.selected),
                              ("activeForeground", p.ink), ("highlightBackground", p.line)):
            root.option_add(f"*{cls}.{option}", value)
    s = ttk.Style(root)
    s.configure(".", background=p.panel, foreground=p.ink, font=(FAMILY, 10),
                bordercolor=p.line, lightcolor=p.panel, darkcolor=p.panel,
                troughcolor=p.desk, focuscolor=p.accent, arrowcolor=p.ink,
                selectbackground=PRIMARY, selectforeground="white")
    s.configure("Muted.TLabel", foreground=p.muted)
    s.configure("Heading.TLabel", font=(FAMILY, 12, "bold"))
    s.configure("TEntry", fieldbackground=p.field, insertcolor=p.ink)
    s.map("TEntry", bordercolor=[("focus", p.accent)], lightcolor=[("focus", p.accent)],
          darkcolor=[("focus", p.accent)], background=[("readonly", p.field)])
    s.map("Page.TEntry", fieldbackground=[("invalid", p.invalid)])
    s.configure("TCombobox", fieldbackground=p.field)
    s.map("TCombobox", foreground=[("readonly", p.ink)], arrowcolor=[("!disabled", p.ink)],
          fieldbackground=[("readonly", "focus", p.selected), ("readonly", p.field)],
          background=[("active", p.hover), ("pressed", p.pressed)])
    s.configure("Export.Horizontal.TProgressbar", background=p.accent, troughcolor=p.desk,
                bordercolor=p.line, lightcolor=p.accent, darkcolor=p.accent)
    s.configure("TButton", padding=(round(13 * scale), round(7 * scale)),
                font=(FAMILY, 10, "bold"), relief="raised", borderwidth=1, anchor="center")
    normal = [("pressed", p.pressed), ("active", p.hover)]
    for name in ("TButton", "TMenubutton"):
        s.map(name, background=normal, foreground=[("disabled", p.disabled)],
              bordercolor=[("focus", p.accent)], lightcolor=normal, darkcolor=normal)
    states = [("disabled", "#536F72" if dark else "#88ABA9"),
              ("pressed", "#004F4A"), ("active", "#00847B")]
    for name in ("Primary.TButton", "Publish.TMenubutton"):
        # Explicit normal states prevent the platform button map winning
        # over the primary fill when the control has keyboard focus.
        s.configure(name, background=PRIMARY, foreground="white", focuscolor="white",
                    bordercolor=PRIMARY, lightcolor=PRIMARY, darkcolor=PRIMARY)
        s.map(name, background=states, bordercolor=states, lightcolor=states,
              darkcolor=states, foreground=[("disabled", "white")])
    # The default clam indicator reserves a text column on the left.
    # Use one centered image, keeping the native Menubutton key bindings.
    s.layout("Publish.TMenubutton", [
        ("Menubutton.border", {"sticky": "nswe", "children": [
            ("Menubutton.focus", {"sticky": "nswe", "children": [
                ("Menubutton.label", {"sticky": ""})]})]})])
    s.configure("Publish.TMenubutton", anchor="center", padding=0)
    for name in ("Toolbar.TButton", "Toolbar.Primary.TButton"):
        s.configure(name, padding=(round(10 * scale), round(5 * scale)))
    # Only this transient single-action popup omits the dashed focus box.
    s.layout("Selection.Primary.TButton", [
        ("Button.border", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"})]})]})])
    s.configure("Selection.Primary.TButton", font=(FAMILY, 12, "bold"),
                padding=(round(17 * scale), round(10 * scale)))
    s.layout("Mode.TRadiobutton", s.layout("TButton"))
    s.configure("Mode.TRadiobutton", anchor="center", padding=(6, round(4 * scale)),
                font=(FAMILY, 10, "bold"))
    s.map("Mode.TRadiobutton", foreground=[("selected", p.accent), ("!selected", p.muted)],
          background=[("selected", p.selected), ("active", p.hover)],
          bordercolor=[("selected", p.accent), ("focus", p.accent)])
    s.configure("Delete.TButton", foreground=p.error)
    s.configure("Small.TButton", padding=(round(9 * scale), round(3 * scale)))
    s.configure("Treeview", rowheight=round(36 * scale), fieldbackground=p.field,
                background=p.field, foreground=p.ink)
    s.configure("Treeview.Heading", background=p.panel, padding=6, font=(FAMILY, 10, "bold"))
    s.map("Treeview.Heading", background=normal)
    s.map("Treeview", background=[("selected", p.selected)], foreground=[("selected", p.ink)])
    s.configure("TPanedwindow", background=p.line)
    s.configure("Sash", sashthickness=round(6 * scale), gripcount=0)
    # In clam, arrowsize sets both the shaft width and minimum thumb size.
    # Keep scrolling proportional, with a 21px grip even on long papers.
    s.configure("TScrollbar", background=p.thumb, troughcolor=p.desk, bordercolor=p.desk,
                arrowcolor=p.desk, lightcolor=p.thumb, darkcolor=p.thumb)
    grip = [("pressed", p.accent), ("active", p.muted)]
    s.map("TScrollbar", background=grip, lightcolor=grip, darkcolor=grip)
    s.configure("Paper.Vertical.TScrollbar", arrowsize=max(21, round(14 * scale)))


def publish_arrow(button: ttk.Menubutton, scale: float) -> None:
    """Use odd dimensions for an exactly centered triangle and hit area."""
    half = round(12 * scale)
    radius = round(4 * scale)
    image = Image.new("RGBA", (2 * half + 1, 2 * radius + 1))
    top = radius // 2
    ImageDraw.Draw(image).polygon([(half - radius, top), (half + radius, top),
                                   (half, top + radius)], fill="white")
    button.arrow = ImageTk.PhotoImage(image, master=button)
    button.configure(image=button.arrow)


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
    p = colors(parent)
    frame = ttk.Frame(parent)
    ttk.Label(frame, text="コメント色", style="Muted.TLabel").pack(side="left", padx=(0, 8))
    for key, (name, color) in COLORS.items():
        size = round(22 * scale)
        swatches = (_swatch(frame, color, size, False), _swatch(frame, color, size, True))
        button = tk.Radiobutton(
            frame, variable=selected, value=key, text=" " + name, indicatoron=False,
            image=swatches[0], selectimage=swatches[1], compound="left",
            bg=p.panel, fg=p.ink, activebackground=p.hover, activeforeground=p.ink, selectcolor=p.panel,
            highlightbackground=p.panel, highlightcolor=p.accent, highlightthickness=1,
            relief="flat", offrelief="flat", borderwidth=0, cursor="hand2",
            padx=round(4 * scale), pady=round(3 * scale),
        )
        button.swatches = swatches  # Keep Tk's named images alive with the widget.
        button.pack(side="left", padx=1)
    return frame
