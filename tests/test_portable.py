"""Portable builds must never silently fall back to the machine's TeX."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from packages.review import APP_ICON, APP_TITLE, __version__, pdftext, texrender


class AppIdentityTests(unittest.TestCase):
    def test_app_version_agrees_with_pixi(self):
        manifest = Path(__file__).resolve().parents[1] / "pixi.toml"
        # Keep this check usable on Python 3.10, before tomllib.
        workspace = manifest.read_text(encoding="utf-8").split("[workspace]", 1)[1].split("\n[", 1)[0]
        self.assertIn(f'version = "{__version__}"', workspace.splitlines())
        self.assertRegex(__version__, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(APP_TITLE, f"ReviewPapers v{__version__}")

    def test_public_download_and_source_links_match_version(self):
        root = Path(__file__).resolve().parents[1]
        tag = f"v{__version__}"
        # Only the current distribution moves. Historical notes and sample PDFs
        # intentionally refer to the releases in which they were published.
        repo = "https://github.com/d-kitamura/ReviewPapers"
        for name, link in (
            ("README.md", f"releases/download/{tag}/ReviewPapers-{tag}-Windows-x64.zip"),
            ("README.md", f"releases/tag/{tag}"),
            ("docs/user_guide.md", f"releases/tag/{tag}"),
            ("NOTICE.md", f"archive/refs/tags/{tag}.zip"),
            ("NOTICE.md", f"blob/{tag}/docs/windows_portable.md"),
        ):
            with self.subTest(name=name):
                self.assertIn(f"({repo}/{link})", (root / name).read_text(encoding="utf-8"))
        notes = (root / "UPDATE_NOTES.md").read_text(encoding="utf-8")
        first_release = notes.partition("\n## ")[2]
        self.assertTrue(first_release.startswith(f"[{tag}]({repo}/releases/tag/{tag})"))

    def test_icon_contains_transparent_shell_and_home_sizes(self):
        with Image.open(APP_ICON) as icon:
            for size in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256):
                with self.subTest(size=size):
                    self.assertIn((size, size), icon.ico.sizes())
                    frame = icon.ico.getimage((size, size))
                    # Allow the faint antialiasing fringe in the smallest frames.
                    self.assertLess(frame.getpixel((0, 0))[3], 5)
                    self.assertEqual(frame.getpixel((size // 2, size // 2))[3], 255)


class PortableTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime = Path(temp.name) / "日本語 のパス" / "_internal"
        self.runtime.mkdir(parents=True)
        self.cache = Path(temp.name) / "cache"
        self.resources = ("tectonic.exe", "review-math.zip", "fonts.conf")
        for name in self.resources:
            (self.runtime / name).touch()
        for name, value in [("frozen", True), ("_MEIPASS", str(self.runtime))]:
            replacement = patch.object(sys, name, value, create=True)
            replacement.start()
            self.addCleanup(replacement.stop)

    def test_explicit_local_bundle_and_private_cache(self):
        with patch.dict(os.environ, {"TECTONIC_CACHE_DIR": "foreign", "FONTCONFIG_PATH": "foreign"}):
            command, env = texrender._compiler(self.cache)
            self.assertEqual(command, [
                str(self.runtime / "tectonic.exe"), "-X", "compile", "--untrusted",
                "--only-cached", "--bundle", (self.runtime / "review-math.zip").as_uri()])
            self.assertEqual(env["TECTONIC_CACHE_DIR"], str((self.cache / "tectonic").resolve()))
            self.assertEqual(env["FONTCONFIG_FILE"], str(self.runtime / "fonts.conf"))
            self.assertNotIn("FONTCONFIG_PATH", env)
            self.assertEqual(os.environ["TECTONIC_CACHE_DIR"], "foreign")

    def test_missing_file_does_not_use_path_or_network(self):
        with patch.object(texrender.shutil, "which") as search, \
                patch.object(texrender.subprocess, "Popen") as launch:
            for name in self.resources:
                with self.subTest(missing=name):
                    resource = self.runtime / name
                    resource.unlink()
                    with self.assertRaisesRegex(texrender.TeXRenderError, name):
                        texrender.render_formula(r"$\bm{x}_{12}$", self.cache)
                    resource.touch()
            search.assert_not_called()
            launch.assert_not_called()

    def test_bundled_japanese_font(self):
        font = self.runtime / "HaranoAjiGothic-Regular.otf"
        font.touch()
        self.assertEqual(pdftext.find_japanese_font(), str(font))

    def test_pixi_keeps_original_compiler(self):
        with patch.object(sys, "frozen", False), patch.object(
                texrender.shutil, "which", return_value="dev-tectonic"):
            self.assertEqual(texrender._compiler(self.cache),
                             (["dev-tectonic", "-X", "compile", "--untrusted"], None))
