"""Antialiased marker sprites. Cache pixels, never a Tk interpreter or document."""

from functools import lru_cache

from PIL import Image, ImageColor, ImageDraw, ImageFont

from packages.review.markers import INK, digit_scale
from packages.review.record import COLORS

_SAMPLE = 5


@lru_cache(maxsize=24)
def _bold(size: int):
    for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow 10.0 has only a fixed-size fallback.
        return ImageFont.load_default()


@lru_cache(maxsize=48)
def _face(color: str, side: int, outline: str | None) -> Image.Image:
    # Mask a vertical tint ramp at high resolution. Keep the rim and the
    # short shadow inside the hit box, including at the edge of the page.
    face = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(face)
    edge = max(1, round(side * 0.03))
    rim = max(1, round(side * 0.065))
    last = side - 1
    draw.ellipse((edge, edge * 2, last - edge, last), fill=(*INK, 85))
    circle = (edge, 0, last - edge, last - edge * 2)
    draw.ellipse(circle, fill=outline or (*INK, 155))
    inset = (2 * edge, edge, last - 2 * edge, last - 3 * edge)
    draw.ellipse(inset, fill=outline or "#fffffc")
    x, y, right, bottom = inset
    box = x + rim, y + rim, right - rim, bottom - rim
    if box[0] >= box[2]:
        return face
    mask = Image.new("L", face.size)
    ImageDraw.Draw(mask).ellipse(box, fill=255)
    rgb = ImageColor.getrgb(COLORS[color][1])
    ramp = Image.new("RGB", (1, side))
    # Lighter at the top, with a warm lower edge on yellow badges.
    shade, strength = ((255, 126, 0), 0.48) if color == "yellow" else (INK, 0.17)
    for row in range(box[1], box[3] + 1):
        t = (row - box[1]) / (box[3] - box[1])
        target, amount = ((255, 255, 255), 0.5 - t) if t < 0.5 else (shade, (2 * t - 1) * strength)
        ramp.putpixel((0, row), tuple(round(a + (b - a) * amount) for a, b in zip(rgb, target)))
    face.paste(ramp.resize(face.size), mask=mask)
    return face


@lru_cache(maxsize=256)
def marker_image(number: int, color: str, radius: int, outline: str | None = None) -> Image.Image:
    """Fit the actual glyphs and downsample the circle and ink together."""
    diameter = 2 * radius
    side = diameter * _SAMPLE
    face = _face(color, side, outline).copy()
    draw = ImageDraw.Draw(face)
    digits = str(number)
    size = max(1, round(side * digit_scale(number)))
    font = _bold(size)
    left, top, right, bottom = font.getbbox(digits)
    if right - left > 0.70 * side:
        font = _bold(max(1, int(size * 0.70 * side / (right - left))))
        left, top, right, bottom = font.getbbox(digits)
    center_y = side / 2 - max(1, round(side * 0.03))
    draw.text(((side - left - right) / 2, center_y - (top + bottom) / 2),
              digits, font=font, fill=INK)
    return face.resize((diameter, diameter), Image.Resampling.LANCZOS)
