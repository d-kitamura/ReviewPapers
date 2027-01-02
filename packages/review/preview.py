"""Comment previews shared by the editor and the non-modal canvas tooltip."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import queue
import threading
import tkinter as tk
from tkinter import font

from PIL import Image, ImageOps, ImageTk

from packages.review import pdfworker, style, texrender, textstyle
from packages.review.cancellation import ExportCancelled, ExportControl, checkpoint
from packages.review.errors import UserError, space_error
from packages.review.record import COLORS, CommentPin

HOVER_MS = 250
COMMENT_SIZE = 11
_IMAGE_PAD_Y = 2


@dataclass
class Part:
    segment: texrender.CommentSegment
    image: Image.Image | None = None
    error: str | None = None
    # Physical pixels below the image center, before fitting to the widget.
    baseline: int | None = None
    environment_error: bool = False


def _preview_error(exc: Exception) -> str:
    if isinstance(exc, (UserError, texrender.TeXSyntaxError, texrender.TeXRenderError)):
        return str(exc)
    if isinstance(exc, MemoryError):
        return "メモリが不足しています。他のアプリケーションを閉じて再表示してください。"
    return "プレビューを作成できませんでした。もう一度「再表示」をお試しください。"


def _trim_display(image: Image.Image) -> Image.Image:
    """Fit the ink, not the entire TeX page. Leave a small antialiasing margin."""
    bounds = ImageOps.invert(image.convert("L")).getbbox()
    if not bounds:
        return image
    left, top, right, bottom = bounds
    return image.crop((max(0, left - 2), max(0, top - 2),
                       min(image.width, right + 2), min(image.height, bottom + 2)))


def render_parts(text: str, scale: float, inline_scale: float | None = None,
                 compact: bool = False, formatted: bool = True) -> list[Part]:
    """Worker only. Keep valid formulas visible when another one fails."""
    parts = []
    counter = texrender.EquationCounter()
    for segment in textstyle.parse(text, formatted):
        checkpoint()
        part = Part(segment)
        if segment.kind != "text":
            try:
                factor = inline_scale if segment.kind == "inline_math" and inline_scale is not None else scale
                part.image = texrender.render_formula_image(segment.source, scale=factor, counter=counter)
                if segment.kind == "inline_math":
                    part.baseline = round(texrender.inline_baseline(factor))
                elif compact:
                    part.image = _trim_display(part.image)
            except ExportCancelled:
                raise
            except OSError as exc:
                part.environment_error = True
                part.error = ("数式用の一時フォルダの空き容量が不足しています。" if space_error(exc)
                              else "数式のプレビューを作成できません。一時フォルダの書き込み権限をご確認ください。")
            except Exception as exc:
                part.environment_error = isinstance(exc, (texrender.TeXEnvironmentError, MemoryError))
                part.error = _preview_error(exc)
        parts.append(part)
    return parts


def _shift_inline(image: Image.Image, shift: int, min_height: int) -> Image.Image:
    """Move the math inside Tk's centered image, preserving every inked row."""
    # With an odd font line height, a short image would otherwise round
    # differently from a tall one. Both the original and target are even.
    width, height = image.size
    extra = max(0, (min_height - height + 1) // 2)
    if shift == extra == 0:
        return image
    # Only discard white border. Grow both sides if a deep subscript or
    # a formula shrunk to the widget width would lose ink.
    if abs(shift) > extra:
        rows = min(height, abs(shift) - extra)
        top = height - rows if shift > 0 else 0
        edge = image.crop((0, top, width, top + rows))
        if any(low < 255 for low, _ in edge.getextrema()):
            extra = abs(shift)
    result = Image.new("RGB", (width, height + 2 * extra), "white")
    result.paste(image, (0, extra + shift))
    return result


def _insert_text(widget: tk.Text, source: str, face: textstyle.Face) -> None:
    text = source.replace(r"\$", "$")
    if face == textstyle.BODY:
        widget.insert("end", text, ())
        return
    tag = f"rp_{face.family}_{face.shape}_{int(face.bold)}_{int(face.reduced)}"
    if tag not in widget.tag_names():
        family = {"rm": "Times New Roman", "mincho": "Yu Mincho", "sf": "Arial",
                  "tt": "Consolas", "fixed": "MS Gothic", "gothic": style.FAMILY}.get(face.family, style.FAMILY)
        if face.family == "body" and face.shape == "it":
            family = "Times New Roman"
        size = round(COMMENT_SIZE * .8) if face.reduced else COMMENT_SIZE
        options = (family, size, "bold" if face.bold else "normal",
                   "italic" if face.shape in ("sl", "it") else "roman")
        widget.tag_configure(tag, font=options)
    widget.insert("end", face.visible(text), (tag,))


def insert_parts(widget: tk.Text, parts: list[Part], width: int, *,
                 show_source_on_error: bool = False, compact: bool = False,
                 source_ranges: dict[str, tuple[int, int]] | None = None) -> list[ImageTk.PhotoImage]:
    """Return image references and optionally map their Tk indices to raw source spans."""
    photos = []
    # Tk centers the font's line box and embedded images independently.
    # Read the actual preview font once on the UI thread, including DPI.
    metrics = None
    offset = 0
    if compact:
        widget.tag_configure("display_math", justify="center")
    for i, part in enumerate(parts):
        segment = part.segment
        # Count the original strings, including escaped dollars and failed
        # formulas. Rendered characters and line breaks can differ from TeX.
        raw_start = getattr(segment, "start", None)
        start = raw_start if raw_start is not None else offset
        offset = start + len(segment.source)
        if segment.kind == "text":
            _insert_text(widget, segment.source, getattr(segment, "face", textstyle.BODY))
        elif part.image is None:
            label = "数式処理の環境エラー" if part.environment_error else "TeXエラー"
            message = segment.source if show_source_on_error else f"[{label}: {part.error}]"
            widget.insert("end", message, "error")
        else:
            image = part.image
            if image.width > width:
                height = max(1, round(image.height * width / image.width))
                if part.baseline is not None:
                    height += height % 2
                image = image.resize((width, height), Image.Resampling.LANCZOS)
            if part.baseline is not None:
                if metrics is None:
                    metrics = font.Font(root=widget, font=widget["font"]).metrics()
                body_baseline = (metrics["ascent"] - metrics["descent"]) // 2
                baseline = round(part.baseline * image.height / part.image.height)
                image = _shift_inline(image, body_baseline - baseline,
                                      metrics["linespace"] - 2 * _IMAGE_PAD_Y)
            # Only the preview copy is recolored. Never change cached TeX,
            # manuscript pixels, or the vector formulas sent to the PDF.
            palette = style.colors(widget)
            if palette is style.DARK:
                image = ImageOps.colorize(image.convert("L"), palette.ink, palette.field)
            photo = ImageTk.PhotoImage(image, master=widget)
            photos.append(photo)
            block = segment.kind == "display_math"
            # Count existing line breaks only in the view. Never change the
            # raw source, offsets, or intentional extra paragraph breaks.
            if block and (not compact or widget.compare("end-1c", "!=", "end-1c linestart")):
                widget.insert("end", "\n")
            name = widget.image_create("end", image=photo, padx=2, pady=_IMAGE_PAD_Y)
            if source_ranges is not None:
                source_ranges[widget.index(name)] = (start, offset)
            if block:
                if compact:
                    widget.tag_add("display_math", name, f"{name}+1c")
                if not compact or (i + 1 < len(parts) and not parts[i + 1].segment.source.startswith("\n")):
                    widget.insert("end", "\n")
    return photos


class PreviewRunner:
    """One active render and at most one pending input per runner.

    Only Tk schedules and delivers work. The worker owns plain data and an
    independent cancellation scope, never a dialog or a Tk callback.
    """

    def __init__(self):
        self._owner: tk.Widget | None = None
        self._timer: str | None = None
        self._control: ExportControl | None = None
        self.thread: threading.Thread | None = None

    def cancel(self, owner: tk.Widget) -> None:
        # Hiding an old tooltip must not cancel the newly opened editor.
        if self._owner is not owner:
            return
        if self._timer is not None:
            owner.after_cancel(self._timer)
        if self._control is not None:
            self._control.request()
        self._owner = self._timer = self._control = None

    def request(self, owner: tk.Widget, text: str, scale: float | None,
                done: Callable[[list[Part], str | None], None], *, delay: int = 0,
                formatted: bool = True) -> None:
        if self._owner is not None:
            self.cancel(self._owner)
        self._owner = owner
        control = self._control = ExportControl()
        # Read the actual Tk points-to-pixels conversion on the UI thread.
        # Only the numeric scales cross the worker boundary.
        inline_scale = texrender.inline_scale(owner.winfo_fpixels(f"{COMMENT_SIZE}p"))
        # The editor requests body-size display math with no paper margins.
        compact = scale is None
        display_scale = inline_scale if scale is None else scale
        result = queue.SimpleQueue()

        def render() -> None:
            try:
                # Tectonic's communicate loop checks this scope as well as
                # the boundaries between formulas. It reaps a stopped child.
                with control.active():
                    # Parsing needs no MuPDF and keeps ordinary typing fast.
                    if texrender.math_sources(text):
                        parts = pdfworker.run(render_parts, text, display_scale, inline_scale, compact, formatted)
                    elif formatted:
                        parts = render_parts(text, display_scale)
                    else:
                        parts = render_parts(text, display_scale, formatted=False)
                result.put((parts, None))
            except ExportCancelled:
                return
            except Exception as exc:
                result.put(([], _preview_error(exc)))

        def poll() -> None:
            if control is not self._control:
                return
            try:
                parts, error = result.get_nowait()
            except queue.Empty:
                self._timer = owner.after(40, poll)
                return
            self._owner = self._timer = self._control = None
            done(parts, error)

        def start() -> None:
            if control is not self._control:
                return
            if self.thread is not None and self.thread.is_alive():
                self._timer = owner.after(40, start)
                return
            # Let the worker finish child cleanup even if the user immediately
            # exits the app. Never join a running compiler on the Tk thread.
            self.thread = threading.Thread(target=render, name="review-preview", daemon=False)
            self.thread.start()
            self._timer = owner.after(40, poll)

        self._timer = owner.after(delay, start)


class HoverPreview:
    """A canvas child cannot steal focus or outlive its manuscript window."""

    def __init__(self, canvas: tk.Canvas, scale: float, previews: PreviewRunner):
        self.canvas = canvas
        self.scale = scale
        self.pin: CommentPin | None = None
        self._timer = None
        self.previews = previews
        self._box: tk.Frame | None = None
        self._photos = []
        canvas.bind("<Destroy>", lambda _: previews.cancel(canvas), add="+")
        canvas.bind("<Unmap>", lambda _: self.hide(), add="+")
        canvas.bind("<Escape>", lambda _: self.hide(), add="+")

    def hide(self) -> None:
        self.pin = None
        self.previews.cancel(self.canvas)
        if self._timer is not None:
            self.canvas.after_cancel(self._timer)
            self._timer = None
        if self._box is not None:
            self._box.destroy()
            self._box = None
        self._photos.clear()

    def hover(self, pin: CommentPin | None, x: int, y: int) -> None:
        if pin is None:
            if self.pin is not None:
                self.hide()
            return
        if self.pin is pin and self._box is not None:
            return
        self.hide()
        self.pin = pin
        self._origin = self.canvas.canvasx(0), self.canvas.canvasy(0)
        self._timer = self.canvas.after(HOVER_MS, self._show, pin, x, y)

    def check_scroll(self) -> None:
        # Tk may notify both scrollbars just because the cursor changed.
        # Cancel the timer only when the manuscript really moved.
        if self.pin and self._origin != (self.canvas.canvasx(0), self.canvas.canvasy(0)):
            self.hide()

    def _show(self, pin: CommentPin, x: int, y: int) -> None:
        self._timer = None
        if self.pin is not pin:
            return
        self._x, self._y = x, y
        try:
            segments = textstyle.parse(pin.text, pin.formatted)
        except texrender.TeXSyntaxError:
            # A saved, incomplete formula must still be readable.
            self._display(pin.text, None)
            return
        if all(s.kind == "text" for s in segments):
            if pin.formatted and textstyle.has_markup(pin.text):
                self._display(pin.text, [Part(s) for s in segments])
            else:
                self._display(pin.text.replace(r"\$", "$"), None)
            return

        self._display(pin.text, None, pending=True)
        if self.pin is not pin:
            return
        self.previews.request(self.canvas, pin.text, 2.0 * self.scale,
                              lambda parts, error: self._display(pin.text, parts), formatted=pin.formatted)

    def _display(self, text: str, parts: list[Part] | None, *, pending=False) -> None:
        """Fit the tooltip inside the canvas, always clear of the pointer."""
        canvas = self.canvas
        if self.pin is None:
            return
        if self._box is not None:
            self._box.destroy()
        self._photos.clear()

        def px(value):
            return round(value * self.scale)

        # Leave room for the grips just outside a selected line.
        gap, pad = px(32 if self.pin.selection else 14), px(10)
        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        room = max(self._y, ch - self._y) - gap - 4
        if room < px(68) or cw < px(130):
            self.hide()
            return
        p = style.colors(canvas)
        box = self._box = tk.Frame(canvas, bg=p.field, highlightthickness=1,
                                   highlightbackground=p.line, takefocus=False)
        accent = COLORS[self.pin.color][1]
        tk.Frame(box, bg=accent, width=px(4)).pack(side="left", fill="y")
        hint = "クリックで編集"
        if not self.pin.selection:
            hint += "　ドラッグで移動"
        elif canvas.find_withtag("grip"):
            hint += "　青いつまみで範囲を調整"
        caption = tk.Label(box, text="数式を準備中…" if pending else hint,
                           bg=p.field, fg=p.muted, anchor="w",
                           font=(style.FAMILY, 9), padx=0, pady=0)
        caption.pack(side="bottom", fill="x", padx=pad, pady=(0, pad))
        face = font.Font(root=canvas, family=style.FAMILY, size=COMMENT_SIZE)
        width = min(cw - 10, px(430), max(caption.winfo_reqwidth() + 3 * pad, px(170), max(
            (face.measure(line[:80]) for line in text.splitlines()[:12]), default=0
        ) + 3 * pad, px(340) if parts or pending else 0))
        body = tk.Text(box, bg=p.field, fg=p.ink, bd=0, highlightthickness=0,
                       wrap="char", takefocus=False, font=(style.FAMILY, COMMENT_SIZE), width=1, height=1,
                       padx=0, pady=0, spacing3=px(2))
        body.pack(fill="both", expand=True, padx=pad, pady=(pad, px(5)))
        # Allocate the final width first so Tk measures wrapped lines and
        # embedded formula heights. Keep the temporary geometry off-canvas.
        box.place(x=cw, y=ch, width=width, height=room)
        box.update_idletasks()
        if self._box is not box:
            return
        if parts:
            self._photos = insert_parts(body, parts, max(1, body.winfo_width() - 6),
                                        show_source_on_error=True)
        else:
            body.insert("end", text)
        body.configure(state="disabled")
        pixels = int(body.tk.call(body, "count", "-update", "-ypixels", "1.0", "end"))
        desired = pixels + caption.winfo_reqheight() + 2 * pad + px(5) + 4
        height = min(desired, room, px(270))
        if desired > height and not pending:
            caption.configure(text="続きはクリックして表示")
        left = min(max(4, self._x - pad), cw - width - 4)
        top = self._y + gap if self._y + gap + height <= ch - 4 else self._y - gap - height
        box.place_configure(x=left, y=top, height=height)
        box.lift()
