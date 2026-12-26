"""Create private-data-free sample papers for exercising the GUI."""

from __future__ import annotations

import os

import fitz

DEV_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dev_root")
PAPERS = [
    "架空太郎_卒業論文_v1.pdf",
    "架空太郎_卒業論文_v2.pdf",
    "架空花子_学会原稿.pdf",
]


def _make_pdf(path: str) -> None:
    document = fitz.open()
    for page_number in range(3):
        page = document.new_page(width=595, height=842)
        page.insert_text((60, 80), os.path.basename(path), fontname="japan", fontsize=14)
        page.insert_text((60, 115), f"Section {page_number + 1}", fontsize=12)
        page.insert_text((60, 150), "ということが予想される．", fontname="japan", fontsize=12)
        for line in range(1, 22):
            page.insert_text((60, 150 + line * 24),
                             f"This is dummy manuscript text ({page_number + 1}-{line}).",
                             fontsize=10)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    document.save(path)
    document.close()


def main() -> str:
    os.makedirs(DEV_ROOT, exist_ok=True)
    for filename in PAPERS:
        _make_pdf(os.path.join(DEV_ROOT, filename))
    print(f"ダミー原稿を作成しました: {DEV_ROOT}")
    print("pixi run gui で起動し、「PDFを開く」で原稿を1件選んでください。")
    return DEV_ROOT


if __name__ == "__main__":
    main()
