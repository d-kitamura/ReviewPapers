"""Create a local Tectonic ZIP from a TeX Live installation on the build PC.

Only fixed macros, font maps and fonts are inputs. Never ship a user's cache,
formula PDFs, personal texmf tree, or generated machine-specific .fmt files.
"""

from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


# Resources for the preamble in packages/review/texrender.py. Use one TeX Live
# release for the kernel and all packages. Tectonic expects a flat namespace.
GROUPS = {
    "tex/generic/tex-ini-files": "xelatex.ini",
    "tex/latex/base": "*.fd *.cfg *.ltx *.def article.cls size10.clo atbegshi-ltx.sty atveryend-ltx.sty",
    "tex/latex/firstaid": "*.ltx",
    "tex/latex/l3kernel": "expl3.ltx expl3-code.tex expl3.sty *.def",
    "tex/latex/l3backend": "l3backend-xetex.def",
    "tex/latex/l3packages/xparse": "xparse.ltx xparse.sty xparse-generic.tex",
    "tex/generic/unicode-data": "load-unicode-data.tex CaseFolding.txt SpecialCasing.txt UnicodeData.txt",
    "tex/generic/hyphen": "hyphen.tex dumyhyph.tex zerohyph.tex",
    "tex/generic/babel": "hyphen.cfg xebabel.def",
    "tex/generic/iftex": "iftex.sty ifluatex.sty",
    "tex/generic/luatex85": "luatex85.sty",
    "tex/generic/atbegshi": "atbegshi.sty",
    "tex/latex/atveryend": "atveryend.sty",
    "tex/generic/xkeyval": "keyval.tex xkeyval.tex xkvutils.tex",
    "tex/latex/xkeyval": "xkeyval.sty",
    "tex/latex/standalone": "standalone.cfg standalone.cls",
    "tex/latex/preview": "preview.sty prtightpage.def",
    "tex/latex/tools": "bm.sty shellesc.sty",
    "tex/latex/amsmath": "amsbsy.sty amsgen.sty amsmath.sty amsopn.sty amstext.sty",
    "tex/latex/amsfonts": "amsfonts.sty amssymb.sty *.fd",
    "tex/latex/lm": "ts1*.fd",
    "fonts/tfm/public/cm": "*.tfm",
    "fonts/tfm/public/latex-fonts": "*.tfm",
    "fonts/tfm/public/amsfonts": "**/*.tfm",
    "fonts/type1/public/amsfonts": "**/*.pfb",
    "fonts/opentype/public/lm": "*.otf",
    "fonts/map/glyphlist": "glyphlist.txt pdfglyphlist.txt texglyphlist.txt",
    "fonts/map/dvipdfmx": "ckx.map",
    "fonts/misc/xetex/fontmapping/base": "tex-text.tec",
}


def build_bundle(texlive: Path, output: Path) -> None:
    files = {}
    for folder, patterns in GROUPS.items():
        directory = texlive / "texmf-dist" / folder
        for pattern in patterns.split():
            paths = list(directory.glob(pattern))
            if not paths:
                raise FileNotFoundError(f"TeX Live resource missing: {directory / pattern}")
            for path in paths:
                if path.name in files:
                    raise ValueError(f"Duplicate TeX resource: {path}")
                files[path.name] = path.read_bytes()

    # The editor only typesets math fragments. Avoid pulling in the full
    # multilingual hyphenation catalog when creating a fresh LaTeX format.
    files["language.dat"] = (
        b"english hyphen.tex\n=usenglish\n=USenglish\n=american\n"
        b"dumylang dumyhyph.tex\nnohyphenation zerohyph.tex\n"
    )
    files["tectonic-format-latex.tex"] = b"\\input xelatex.ini\n"
    font_maps = texlive / "texmf-var/fonts/map"
    for folder, name in [("pdftex", "pdftex.map"), ("dvipdfmx", "kanjix.map")]:
        lines = (font_maps / folder / "updmap" / name).read_bytes().splitlines()
        files[name] = b"".join(line + b"\n" for line in lines if not line.startswith(b"%"))

    # Bundle identity keys Tectonic's compiled format. Hash names and contents
    # so that a changed package or font always invalidates an older format.
    digest = sha256()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            digest.update(name.encode() + b"\0" + sha256(data).digest())
            archive.writestr(name, data)
        archive.writestr("SHA256SUM", digest.hexdigest())
