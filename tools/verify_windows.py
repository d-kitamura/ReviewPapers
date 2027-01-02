"""Offline integration check for the extracted Windows application resources."""

from concurrent.futures import ThreadPoolExecutor
import multiprocessing as mp
import os
from pathlib import Path
import sys
from unittest.mock import patch

import fitz
import pefile
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from packages.review import APP_ICON, APP_NAME, APP_TITLE, __version__

INLINE = r"$\bm{x}_{ij}=\bm{A}_i\bm{s}_{ij}$"
ALIGN = r"""\begin{align*}
\mathbb{E}[\bm{x}] &= \bm{0},\\
A &= \begin{bmatrix}1 & 2\\3 & 4\end{bmatrix}\begin{pmatrix}x\\y\end{pmatrix},\\
f(x) &= \begin{cases}x & x \ge 0\\-x & x < 0\end{cases},\\
y_{12} &= \sum_{i=1}^{N}\frac{\sqrt{2\pi}}{\sigma_i^2}
\end{align*}"""
NUMBERED = r"\begin{align}z &= \bm{\theta}_7 + \alpha \leq \infty\end{align}"


def verify_identity(app: Path) -> None:
    """Check the shell resources separately from the file loaded by Tk."""
    icon = app / "_internal/packages/review" / APP_ICON.name
    artwork = icon.read_bytes()
    assert artwork == APP_ICON.read_bytes()
    readme = (app / "はじめに.txt").read_text(encoding="utf-8")
    assert readme.startswith(APP_TITLE)
    source = f"https://github.com/d-kitamura/ReviewPapers/archive/refs/tags/v{__version__}.zip"
    assert source in readme and "AGPL-3.0-only" in readme
    assert (app / "LICENSE.txt").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert (app / "NOTICE.md").read_bytes() == (ROOT / "NOTICE.md").read_bytes()
    assert source in (app / "NOTICE.md").read_text(encoding="utf-8")
    with pefile.PE(str(app / f"{APP_NAME}.exe"), fast_load=True) as exe:
        exe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        resources = {entry.id: entry.directory for entry in exe.DIRECTORY_ENTRY_RESOURCE.entries}
        assert pefile.RESOURCE_TYPE["RT_GROUP_ICON"] in resources
        # Each RT_ICON must match a PNG frame from the original multi-size ICO.
        frames = set()
        for entry in resources[pefile.RESOURCE_TYPE["RT_ICON"]].entries:
            data = entry.directory.entries[0].data.struct
            frames.add(exe.get_data(data.OffsetToData, data.Size))
        with Image.open(icon) as source:
            assert len(frames) == len(source.ico.sizes())
        assert all(frame in artwork for frame in frames)
        fields = exe.FileInfo[0][0].StringTable[0].entries
        assert fields[b"ProductName"].decode() == APP_NAME
        assert fields[b"ProductVersion"] == fields[b"FileVersion"] == __version__.encode()
    print(f"{APP_TITLE}: verified {len(frames)} embedded icons and Windows version information.")


def verify_checks(output: Path, sheets: tuple[int, int]) -> None:
    """Save a student's copy and reopen it independently of the project."""
    copy = output.with_name("修正状況.pdf")
    with fitz.open(output) as doc:
        assert doc.is_form_pdf == 4
        for index in sheets:
            page = doc[index]
            boxes = list(page.widgets())
            assert len(boxes) == 2 and all(box.field_value == "Off" for box in boxes)
            assert page.search_for("別名で保存")
            boxes[0].field_value = True
            boxes[0].update()
        doc.save(copy)
    with fitz.open(copy) as doc:
        assert [w.field_value for p in doc for w in p.widgets()] == ["Yes", "Off"] * 2
        assert INLINE in doc[sheets[0]].get_text()


def verify(app: Path, work: Path) -> None:
    verify_identity(app)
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
        from packages.review import pdftext, texrender
        from packages.review.project import Project
        from packages.review.record import new_comment_pin

        assert Path(pdftext.FONT_FILE).parent == runtime
        assert Path(pdftext.MINCHO_FILE).parent == runtime
        # Exercise the portable font and bundled MuPDF fallback, independent
        # of any Japanese or mathematical fonts installed on this PC.
        with fitz.open() as sample:
            page = sample.new_page()
            pdftext.draw_text(page, 50, 60, "集合ℝ⟹∑")
            assert "集合ℝ⟹∑" in page.get_text()
            assert "\x00" not in page.get_text()
        pdf = home / "原稿.pdf"
        with fitz.open() as doc:
            doc.new_page().insert_text((60, 80), "Sample 1")
            doc.new_page().insert_text((60, 80), "Sample 2")
            doc.save(pdf)
        # Reuse the build interpreter only as the parent. A real frozen
        # worker must divert before Tk startup and run using the ZIP alone.
        from multiprocessing import spawn
        from packages.review import pdfworker, preview, recovery

        mp.set_executable(str(app / "ReviewPapers.exe"))
        project = Project.from_pdf(pdf)
        # Suppress importing this verifier as __main__ in the frozen EXE.
        with patch.object(spawn, "WINEXE", True), ThreadPoolExecutor(1) as jobs:
            assert jobs.submit(pdfworker.run, os.getpid).result(30) != os.getpid()
            # Repeating the exact same source must not reuse the first tag.
            repeated = NUMBERED + " 続いて " + NUMBERED
            for i, formula in enumerate((INLINE, ALIGN, repeated)):
                parts = jobs.submit(pdfworker.run, preview.render_parts, formula, 2.5).result(60)
                image = parts[0].image
                assert image and image.width > 20 and image.height > 10, parts[0].error
                if formula == repeated:
                    assert parts[-1].image and image.tobytes() != parts[-1].image.tobytes()
                project.record.comments.append(
                    new_comment_pin(i // 2, 100, 120 + i * 30, "数式を確認 " + formula))
            styled = r"\textrm{明朝} \textbf{重要} \texttt{data.csv} \textsc{ReviewPapers}"
            project.record.comments[0].text += "\n" + styled
            parts = jobs.submit(pdfworker.run, preview.render_parts, styled, 2.5).result(30)
            assert all(not p.error and not p.image for p in parts)
            assert any(p.segment.face.bold for p in parts)
            session = recovery.Session(home / "backup")
            try:
                session.write(recovery.Snapshot.capture(project, None, project.record.comments[0]))
                assert jobs.submit(session.read).result(30).draft == project.record.comments[0]
            finally:
                session.release()
        project.save(home / "添削.rps")
        reopened = Project.load(home / "添削.rps")
        # A formula not yet previewed must compile during publication too.
        reopened.record.comments.append(new_comment_pin(1, 80, 230, r"別の式 $\mathbb{C}^{3\times 2}$"))
        output = home / "添削結果.pdf"
        with patch.object(spawn, "WINEXE", True), ThreadPoolExecutor(1) as jobs:
            assert jobs.submit(reopened.publish, output).result(60) is None
        assert not mp.active_children()
        print("Frozen workers: initial math preview, draft recovery, export and clean shutdown OK.")
        with fitz.open(output) as doc:
            assert len(doc) == 2
            assert doc.get_toc() == [[1, "p. 1（2件）", 1], [1, "p. 2（2件）", 2]]
            for index, sheet in enumerate(doc):
                assert sheet.rect.width > sheet.rect.height
                assert f"Sample {index + 1}" in sheet.get_text()
                assert "数式を確認" in sheet.get_text() and "エラー" not in sheet.get_text()
                assert f"p. {index + 1}" in sheet.get_text().replace("\xa0", " ")
                spans = [s for b in sheet.get_text("dict")["blocks"]
                         for line in b.get("lines", []) for s in line["spans"]]
                assert any("数式を確認" in s["text"] and s["size"] == 11 for s in spans)
                assert any("\\" in s["text"] and s["size"] == 9 for s in spans)
                # SetOCGState actions are not included in Page.get_links().
                nav, = sheet.get_links()
                assert nav["page"] == 1 - index and nav["to"] == fitz.Point(0, 0)
                links = [ref for ref, kind, _ in sheet.annot_xrefs() if kind == fitz.PDF_ANNOT_LINK]
                refs = [ref for ref in links if doc.xref_get_key(ref, "A/S")[1] == "/SetOCGState"]
                assert len(links) == 5 and len(refs) == 4
                actions = [doc.xref_get_key(ref, "A/State")[1] for ref in refs]
                assert len(set(actions)) == 2 and all(actions.count(a) == 2 for a in actions)
            first = doc[0].get_text()
            assert all(value in first for value in ("明朝", "重要", "data.csv", "ReviewPapers"))
            assert r"\textbf" not in first and r"\textrm" not in first
            # Font tables can contain spaces in the family name. Inspect
            # the span itself, so merely embedding an unused font cannot pass.
            assert any("明朝" in s["text"] and "HaranoAjiMincho" in s["font"].replace(" ", "")
                       for b in doc[0].get_text("dict")["blocks"]
                       for line in b.get("lines", []) for s in line["spans"])
            layers = list(doc.get_ocgs())
            assert len(layers) == 4 and doc.get_layer()["off"] == layers
            assert doc.get_layer()["rbgroups"] == [layers]
            assert INLINE in doc[0].get_text()
            assert r"\begin{bmatrix}" in doc[0].get_text()
            assert all(tag in doc[1].get_text() for tag in ("(1)", "(2)"))
        verify_checks(output, (0, 1))
        reopened.publish(output, two_up=False)
        with fitz.open(output) as doc:
            assert len(doc) == 4 and not doc.get_ocgs()
            assert doc.get_toc() == [[1, "p. 1（2件）", 2], [1, "p. 2（2件）", 4]]
            for index in (1, 3):
                text = doc[index].get_text()
                assert "数式を確認" in text and "エラー" not in text, text
                assert len(doc[index].get_xobjects()) >= 2
                assert sorted(link["page"] for link in doc[index].get_links()) == sorted(
                    [index - 1, index - 1, 4 - index])
                assert len(doc[index - 1].get_links()) == 2
                assert all(link["page"] == index for link in doc[index - 1].get_links())
            assert INLINE in doc[1].get_text()
            assert r"\begin{bmatrix}" in doc[1].get_text()
            assert all(tag in doc[3].get_text() for tag in ("(1)", "(2)"))
        verify_checks(output, (1, 3))
        assert list(home.rglob("*.fmt")), "No fresh Tectonic format"
        assert len(list((local / "ReviewPapers/tex-cache/offline-v1").glob("*.pdf"))) == 5
        # A long command crossed the old fixed-width boundary after "\mathb".
        # Recompile what a line-oriented PDF reader gives to a student.
        reopened.record.comments[0].text = r"$\widehat{\bm{s}}_{ij} = \bm{W}_{i}^{\mathsf{H}} \bm{x}_{ij}, \quad \bm{W}_{i} \in \mathbb{C}^{M \times N}$"
        reopened.record.comments[1].text = "Incomplete $x"
        for mode in (True, False):
            previous = output.read_bytes()
            plan = reopened.publish(output, two_up=mode)
            assert plan and [issue.number for issue in plan.issues] == [2]
            assert output.read_bytes() == previous
            reopened.publish(output, two_up=mode, approved=plan)
            with fitz.open(output) as doc:
                sheet = doc[0 if mode else 1]
                assert "エラー" not in sheet.get_text()
                # A malformed comment can use the same typeface as the code.
                # Copy only the grey source box, as a reader would.
                box, = (d["rect"] for d in sheet.get_drawings()
                        if d["fill"] and abs(d["fill"][0] - .95) < .001)
                copied = sheet.get_text(clip=box).strip()
                assert len(copied.splitlines()) > 1 and r"\mathbb{C}" in copied
                assert "".join(copied.split()) == "".join(reopened.record.comments[0].text.split())
                texrender.render_formula(copied)
        # Verify fallback fonts and the overwrite barrier with the actual ZIP.
        from packages.review.project import CheckedOutput
        protected = home / "修正状況.pdf"
        before = protected.read_bytes()
        reopened.record.comments[0].text = "$α + β = γ$"
        reopened.record.comments[1].text = r"$\text{平均}_i = \mu$"
        for mode in (True, False):
            plan = reopened.publish(protected, two_up=mode)
            assert [issue.number for issue in plan.issues] == [1, 2]
            assert r"\alpha" in plan.issues[0].detail
            warning = reopened.publish(protected, two_up=mode, approved=plan)
            assert isinstance(warning, CheckedOutput) and warning.count == 2
            assert protected.read_bytes() == before
            assert reopened.publish(output, two_up=mode, approved=plan) is None
            with fitz.open(output) as doc:
                page = doc[0 if mode else 1]
                for pin in reopened.record.comments[:2]:
                    assert page.get_text().count(pin.text) == 2
        print("Offline resources OK: RPS round trip, 2 layouts, 8 highlight actions, "
              "8 jumps, 4 navigation links, 8 checkboxes, error decisions, Unicode TeX copy and checked PDF protection.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
