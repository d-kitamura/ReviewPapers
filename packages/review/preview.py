"""Comment previews shared by the editor and the non-modal canvas tooltip."""

from __future__ import annotations

from dataclasses import dataclass
import queue
import threading
import tkinter as tk
from tkinter import font

from PIL import Image, ImageTk

from packages.review import style, texrender
from packages.review.errors import space_error
from packages.review.record import COLORS, CommentPin

HOVER_MS = 500


@dataclass
class Part:
    segment: texrender.CommentSegment
    image: Image.Image | None = None
    error: str | None = None


def render_parts(text: str, scale: float, cancel: threading.Event | None = None) -> list[Part]:
    """Worker only. Keep valid formulas visible when another one fails."""
    parts = []
    for segment in texrender.parse_comment(text):
        if cancel is not None and cancel.is_set():
            break
        part = Part(segment)
        if segment.kind != "text":
            try:
                part.image = texrender.render_formula_image(segment.source, scale=scale)
            except OSError as exc:
                part.error = ("数式用の一時フォルダの空き容量が不足しています。" if space_error(exc)
                              else "数式のプレビューを作成できません。一時フォルダの書き込み権限をご確認ください。")
            except Exception as exc:
                part.error = str(exc)
        parts.append(part)
    return parts


def insert_parts(widget: tk.Text, parts: list[Part], width: int, *,
                 show_source_on_error: bool = False) -> list[ImageTk.PhotoImage]:
    """Main thread only. The caller owns the images until the next redraw."""
    photos = []
    for part in parts:
        segment = part.segment
        if segment.kind == "text":
            widget.insert("end", segment.source.replace(r"\$", "$"))
        elif part.image is None:
            message = segment.source if show_source_on_error else f"[TeXエラー: {part.error}]"
            widget.insert("end", message, "error")
        else:
            image = part.image
            if image.width > width:
                height = max(1, round(image.height * width / image.width))
                image = image.resize((width, height), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(image, master=widget)
            photos.append(photo)
            if segment.kind == "display_math":
                widget.insert("end", "\n")
            widget.image_create("end", image=photo, padx=2, pady=2)
            if segment.kind == "display_math":
                widget.insert("end", "\n")
    return photos


class HoverPreview:
    """A canvas child cannot steal focus or outlive its manuscript window."""

    def __init__(self, canvas: tk.Canvas, scale: float):
        self.canvas = canvas
        self.scale = scale
        self.pin: CommentPin | None = None
        self._timer = None
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._box: tk.Frame | None = None
        self._photos = []
        canvas.bind("<Unmap>", lambda _: self.hide(), add="+")
        canvas.bind("<Escape>", lambda _: self.hide(), add="+")

    def hide(self) -> None:
        self.pin = None
        self._cancel.set()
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
            segments = texrender.parse_comment(pin.text)
        except texrender.TeXSyntaxError:
            # A saved, incomplete formula must still be readable.
            self._display(pin.text, None)
            return
        if all(s.kind == "text" for s in segments):
            self._display(pin.text.replace(r"\$", "$"), None)
            return

        self._display(pin.text, None, pending=True)
        if self.pin is not pin:
            return
        self._cancel = threading.Event()
        self._start_math(pin.text, self._cancel)

    def _start_math(self, text: str, cancel: threading.Event) -> None:
        # Keep at most one tooltip typesetter running. Only the latest request
        # can update Tk, even if a previous Tectonic invocation is still busy.
        self._timer = None
        if cancel.is_set():
            return
        if self._worker is not None and self._worker.is_alive():
            self._timer = self.canvas.after(60, self._start_math, text, cancel)
            return
        result = queue.SimpleQueue()
        scale = 2.0 * self.scale

        def worker():
            try:
                result.put(render_parts(text, scale, cancel))
            except Exception:
                result.put(None)

        def poll():
            self._timer = None
            if cancel.is_set():
                return
            try:
                parts = result.get_nowait()
            except queue.Empty:
                self._timer = self.canvas.after(40, poll)
                return
            self._display(text, parts)

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()
        self._timer = self.canvas.after(40, poll)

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
        box = self._box = tk.Frame(canvas, bg="white", highlightthickness=1,
                                   highlightbackground="#AABBC2", takefocus=False)
        accent = COLORS[self.pin.color][1]
        tk.Frame(box, bg=accent, width=px(4)).pack(side="left", fill="y")
        hint = "クリックで編集"
        if not self.pin.selection:
            hint += "　ドラッグで移動"
        elif canvas.find_withtag("grip"):
            hint += "　青いつまみで範囲を調整"
        caption = tk.Label(box, text="数式を準備中…" if pending else hint,
                           bg="white", fg=style.MUTED, anchor="w",
                           font=(style.FAMILY, 9), padx=0, pady=0)
        caption.pack(side="bottom", fill="x", padx=pad, pady=(0, pad))
        face = font.Font(root=canvas, family=style.FAMILY, size=11)
        width = min(cw - 10, px(430), max(caption.winfo_reqwidth() + 3 * pad, px(170), max(
            (face.measure(line[:80]) for line in text.splitlines()[:12]), default=0
        ) + 3 * pad, px(340) if parts or pending else 0))
        body = tk.Text(box, bg="white", fg=style.INK, bd=0, highlightthickness=0,
                       wrap="char", takefocus=False, font=(style.FAMILY, 11), width=1, height=1,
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
