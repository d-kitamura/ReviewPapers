"""Compile the source SVG after artwork changes. Not needed to run or package the app."""

from io import BytesIO
from pathlib import Path

from PIL import Image
from resvg_py import svg_to_bytes


def main() -> None:
    source = Path(__file__).resolve().parents[1] / "packages/review/ReviewPapers.svg"
    # Give Pillow a supersampled source for the small Windows shell sizes.
    raster = svg_to_bytes(svg_path=str(source), width=1024, skip_system_fonts=True)
    sizes = [(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)]
    with Image.open(BytesIO(raster)) as icon:
        icon.save(source.with_suffix(".ico"), sizes=sizes)


if __name__ == "__main__":
    main()
