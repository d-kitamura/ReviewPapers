"""Portable builds must never silently fall back to the machine's TeX."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from packages.review import reportpdf, texrender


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
                patch.object(texrender.subprocess, "run") as launch:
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
        self.assertEqual(reportpdf._find_japanese_font(), str(font))

    def test_pixi_keeps_original_compiler(self):
        with patch.object(sys, "frozen", False), patch.object(
                texrender.shutil, "which", return_value="dev-tectonic"):
            self.assertEqual(texrender._compiler(self.cache),
                             (["dev-tectonic", "-X", "compile", "--untrusted"], None))
