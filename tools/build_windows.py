"""Build and verify a local Windows x64 ZIP. See docs/windows_portable.md."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from math_bundle import build_bundle

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from packages.review import APP_ICON, APP_NAME as NAME, APP_TITLE, __version__

PREFIX = Path(sys.base_prefix)
TOOLS = ROOT / "tools"
JAPANESE_FONT = "HaranoAjiGothic-Regular.otf"
MINCHO_FONT = "HaranoAjiMincho-Regular.otf"


def version_file(work: Path) -> Path:
    """Windows stores four 16-bit components alongside localized display strings."""
    from PyInstaller.utils.win32 import versioninfo as vi

    parts = tuple(map(int, __version__.split(".")))
    if len(parts) != 3 or any(not 0 <= n <= 65535 for n in parts):
        raise ValueError(f"Invalid Windows version: {__version__}")
    numeric = (*parts, 0)
    fields = {
        "FileDescription": NAME,
        "FileVersion": __version__,
        "InternalName": NAME,
        "OriginalFilename": f"{NAME}.exe",
        "ProductName": NAME,
        "ProductVersion": __version__,
    }
    # Japanese (0x0411), Unicode (0x04B0). Keep the translation and table in sync.
    strings = [vi.StringStruct(key, value) for key, value in fields.items()]
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numeric, prodvers=numeric),
        kids=[vi.StringFileInfo([vi.StringTable("041104B0", strings)]),
              vi.VarFileInfo([vi.VarStruct("Translation", [1041, 1200])])],
    )
    path = work / "version.txt"
    path.write_text(str(info), encoding="utf-8")
    return path


def build_app(work: Path, tl: Path) -> Path:
    # This script runs inside a venv layered over the locked Pixi interpreter.
    # Limit DLL discovery to that environment and the Windows system directories.
    env = os.environ.copy()
    windows = Path(os.environ["SystemRoot"])
    library = PREFIX / "Library"
    env.update(
        PATH=os.pathsep.join(map(str, [PREFIX, library / "bin", PREFIX / "DLLs",
                                       windows / "System32", windows])),
        TCL_LIBRARY=str(library / "lib/tcl8.6"),
        TK_LIBRARY=str(library / "lib/tk8.6"),
        PYTHONNOUSERSITE="1", PYTHONUTF8="1",
    )
    env.pop("PYTHONPATH", None)
    bundle = work / "review-math.zip"
    build_bundle(tl, bundle)
    font = tl / "texmf-dist/fonts/opentype/public/haranoaji" / JAPANESE_FONT
    # Treat Tectonic as a binary so PyInstaller follows its DLL imports.
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
        "--icon", APP_ICON, "--version-file", version_file(work),
        "--add-data", f"{APP_ICON};packages/review",
        "--name", NAME, "--specpath", work, "--workpath", work / "build",
        "--distpath", work / "dist", "--add-binary", f"{library / 'bin/tectonic.exe'};.",
        "--add-data", f"{bundle};.", "--add-data", f"{TOOLS / 'fonts.conf'};.",
        "--add-data", f"{font};.", "--add-data", f"{font.with_name(MINCHO_FONT)};.",
        ROOT / "review_app.py",
    ], check=True, cwd=ROOT, env=env)
    return work / "dist" / NAME


def add_notices(app: Path, tl: Path) -> None:
    """Collect notices for native binaries from their matching conda packages."""
    # Keep the app license next to the executable, separate from dependency notices.
    shutil.copyfile(ROOT / "LICENSE", app / "LICENSE.txt")
    shutil.copyfile(ROOT / "NOTICE.md", app / "NOTICE.md")
    dest = app / "licenses"
    dest.mkdir()
    names = {p.name.lower() for p in (app / "_internal").rglob("*")
             if p.suffix.lower() in (".dll", ".pyd", ".exe")}
    inventory = []
    covered = set()
    for meta in sorted((PREFIX / "conda-meta").glob("*.json")):
        package = json.loads(meta.read_text(encoding="utf-8"))
        used = names.intersection(Path(f).name.lower() for f in package["files"])
        if not used:
            continue
        covered.update(used)
        source = Path(package["link"]["source"]) / "info/licenses"
        # In conda-forge this DLL and the upstream notices are split.
        if package["name"] == "libfreetype6" and not source.is_dir():
            companion, = (PREFIX / "conda-meta").glob(f"freetype-{package['version']}-*.json")
            source = Path(json.loads(companion.read_text(encoding="utf-8"))["link"]["source"]) / "info/licenses"
        if not source.is_dir():
            raise FileNotFoundError(f"Restore the Pixi package cache for {meta.stem}")
        shutil.copytree(source, dest / package["name"])
        inventory.append(f"{meta.stem}  {package['license']}")
    if names - covered:
        raise ValueError(f"Missing license metadata: {names - covered}")
    pi = importlib.metadata.distribution("pyinstaller")
    license_file = next(f for f in pi.files if f.name == "COPYING.txt")
    shutil.copy2(license_file.locate(), dest / "PyInstaller.txt")
    inventory.append(f"PyInstaller {pi.version}")
    (dest / "versions.txt").write_text("\n".join(inventory) + "\n", encoding="utf-8")

    # Keep the TeX distribution's notices, sources and font license files
    # separate from the executable bundle and its flat file lookup namespace.
    with ZipFile(dest / "TeX-Live.zip", "w", ZIP_DEFLATED) as archive:
        for name in ["LICENSE.TL", "LICENSE.CTAN"]:
            archive.write(tl / name, name)
        tree = tl / "texmf-dist"
        for name in ("base", "amsmath", "amsfonts", "tools", "standalone", "preview",
                     "l3kernel", "l3backend", "l3packages", "firstaid", "babel",
                     "atveryend", "xkeyval"):
            for path in sorted((tree / "source/latex" / name).rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(tree))
        for name in ("fonts/amsfonts", "fonts/lm", "fonts/haranoaji", "latex/base",
                     "latex/tools", "latex/amsmath", "latex/standalone", "latex/preview",
                     "latex/l3kernel", "latex/l3backend", "latex/xkeyval",
                     "generic/iftex", "generic/unicode-data"):
            for path in sorted((tree / "doc" / name).iterdir()):
                if path.is_file() and path.suffix.lower() in ("", ".md", ".txt"):
                    archive.write(path, path.relative_to(tree))
    shutil.copytree(tl / "texmf-dist/doc/fonts/haranoaji", dest / "HaranoAji")
    readme = (TOOLS / "portable_readme.txt").read_text(encoding="utf-8")
    # Only expand these markers. The TeX examples also contain literal braces.
    readme = readme.replace("{APP_TITLE}", APP_TITLE).replace("{VERSION}", __version__)
    (app / "はじめに.txt").write_text(readme, encoding="utf-8")


def verify_package(app: Path, work: Path) -> None:
    """Exercise the files actually extracted from the ZIP, without a developer PATH."""
    runtime = app / "_internal"
    for name in ("tectonic.exe", "review-math.zip", "fonts.conf", JAPANESE_FONT, MINCHO_FONT,
                 "_tcl_data/init.tcl", "_tk_data/tk.tcl", "mupdfcpp64.dll"):
        if not (runtime / name).is_file():
            raise FileNotFoundError(name)
    # The verifier imports the application via the build interpreter, then
    # tests the extracted TeX executable and resources in an isolated profile.
    subprocess.run([sys.executable, "-I", TOOLS / "verify_windows.py", app, work],
                   check=True, cwd=work)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--texlive", type=Path, required=True,
                        help="TeX Live root containing texmf-dist and texmf-var")
    options = parser.parse_args()
    if sys.platform != "win32" or sys.maxsize <= 2**32 or not (PREFIX / "conda-meta").is_dir():
        parser.error("Use a 64-bit Windows venv created from the ReviewPapers Pixi environment.")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    target = out / f"{NAME}-v{__version__}-Windows-x64.zip"
    # Publish only a complete, re-opened ZIP. Never clean a user's dist folder.
    with tempfile.TemporaryDirectory(dir=out, prefix="rp-") as temp:
        work = Path(temp)
        tl = options.texlive.resolve()
        app = build_app(work, tl)
        add_notices(app, tl)
        archive_path = work / target.name
        with ZipFile(archive_path, "w", ZIP_DEFLATED) as archive:
            for path in sorted(app.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(app.parent))
        extracted = work / "展開 確認"
        with ZipFile(archive_path) as archive:
            archive.extractall(extracted)
        verify_package(extracted / NAME, work)
        archive_path.replace(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".zip.sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
    print(f"{target}  ({target.stat().st_size:,} bytes)\nSHA256 {digest}")


if __name__ == "__main__":
    main()
