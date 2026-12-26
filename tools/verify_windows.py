"""Offline integration check for the extracted Windows application resources."""

import os
from pathlib import Path
import sys
from unittest.mock import patch

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

INLINE = r"$\bm{x}_{ij}=\bm{A}_i\bm{s}_{ij}$"
ALIGN = r"""\begin{align*}
\mathbb{E}[\bm{x}] &= \bm{0},\\
y_{12} &= \sum_{i=1}^{N}\frac{\sqrt{2\pi}}{\sigma_i^2}
\end{align*}"""
NUMBERED = r"\begin{align}z &= \bm{\theta}_7 + \alpha \leq \infty\end{align}"


def verify(app: Path, work: Path) -> None:
    runtime = app / "_internal"
    home = work / "初回 利用"
    local = home / "AppData/Local"
    roaming = home / "AppData/Roaming"
    # Tectonic resolves the Windows known folders during startup.
    local.mkdir(parents=True)
    roaming.mkdir()
    windows = Path(os.environ["SystemRoot"])
    # Disallow PATH fallback, external proxies and the build machine's caches.
    for key in list(os.environ):
        if key.upper().startswith(("PYTHON", "PIXI", "TECTONIC", "TEX", "CONDA", "FONTCONFIG")):
            os.environ.pop(key)
    os.environ.update(
        PATH=os.pathsep.join(map(str, [windows / "System32", windows])),
        LOCALAPPDATA=str(local), APPDATA=str(roaming), USERPROFILE=str(home),
        TEMP=str(home), TMP=str(home), NO_PROXY="", HTTP_PROXY="http://127.0.0.1:1",
        HTTPS_PROXY="http://127.0.0.1:1", ALL_PROXY="http://127.0.0.1:1",
    )
    with patch.object(sys, "frozen", True, create=True), \
            patch.object(sys, "_MEIPASS", str(runtime), create=True):
        from packages.review import reportpdf, texrender
        from packages.review.project import Project
        from packages.review.record import new_comment_pin

        assert Path(reportpdf._FONT_FILE).parent == runtime
        pdf = home / "原稿.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((60, 80), "Sample 1")
            doc.new_page().insert_text((60, 80), "Sample 2")
            doc.save(pdf)
        project = Project.from_pdf(pdf)
        for i, formula in enumerate((INLINE, ALIGN, NUMBERED)):
            image = texrender.render_formula_image(formula)
            assert image.width > 20 and image.height > 10
            project.record.comments.append(
                new_comment_pin(i // 2, 100, 120 + i * 30, "数式を確認 " + formula))
        project.save(home / "添削.rps")
        reopened = Project.load(home / "添削.rps")
        # A formula not yet previewed must compile during publication too.
        reopened.record.comments.append(new_comment_pin(1, 80, 230, r"別の式 $\mathbb{C}^{3\times 2}$"))
        output = home / "添削結果.pdf"
        reopened.publish(output)
        with fitz.open(output) as doc:
            assert len(doc) == 4
            for index in (1, 3):
                text = doc[index].get_text()
                assert "数式を確認" in text and "エラー" not in text, text
                assert len(doc[index].get_xobjects()) >= 2
                assert all(link["page"] == index - 1 for link in doc[index].get_links())
                assert len(doc[index].get_links()) == len(doc[index - 1].get_links()) == 2
                assert all(link["page"] == index for link in doc[index - 1].get_links())
            assert INLINE in doc[1].get_text()
        assert list(home.rglob("*.fmt")), "No fresh Tectonic format"
        assert len(list((local / "ReviewPapers/tex-cache/offline-v1").glob("*.pdf"))) == 4
        print("Offline resources OK: 4 formulas, RPS round trip, 4 pages and 8 links.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
