"""The application palette is local. Paper and shared TeX images stay intact."""

from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

import fitz
from PIL import Image, ImageColor, ImageTk

from packages.review import preview, recovery, style, texrender
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord
from review_support import descendants


class AppearanceTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.root.attributes("-alpha", 0)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.app = ReviewApp(self.root, recovery_folder=self.folder)
        self.root.update()

    def choose(self, label):
        next(w for w in descendants(self.app.home)
             if isinstance(w, ttk.Radiobutton) and w["text"] == label).invoke()
        self.root.update()

    def open_paper(self):
        with fitz.open() as doc:
            doc.new_page().draw_rect((10, 10, 200, 300), fill=(1, 0, 0))
            project = Project(doc.tobytes(), ReviewRecord("paper", "paper", "paper.pdf"))
        self.app._start(project)
        self.addCleanup(self.app.backups.close)
        self.addCleanup(self.app.doc.close)
        self.addCleanup(self.app._cancel_resize)
        self.root.update()
        self.app._rebuild_page_layout()
        self.root.update()

    def test_default_persistence_and_bad_preference(self):
        self.assertFalse(self.app.dark.get())
        self.assertIs(style.colors(self.app.home), style.LIGHT)
        self.choose("ダーク")
        self.assertTrue(recovery.dark_mode(self.folder))
        self.assertIs(style.colors(self.app.home), style.DARK)
        self.choose("ライト")
        self.assertFalse(recovery.dark_mode(self.folder))
        (self.folder / "appearance.txt").write_bytes(b"\xff")
        self.assertFalse(recovery.dark_mode(self.folder))

    @patch("packages.review.app.messagebox.showwarning")
    @patch("packages.review.app.recovery.set_dark_mode", side_effect=PermissionError)
    def test_readonly_folder_allows_current_session(self, save, warning):
        self.choose("ダーク")
        warning.assert_called_once()
        self.assertIs(style.colors(self.root), style.DARK)
        self.assertFalse(recovery.dark_mode(self.folder))

    def test_dark_controls_preserve_manuscript_color(self):
        self.choose("ダーク")
        self.open_paper()
        app = self.app
        app._open_search()
        self.assertEqual(tuple(app.search.scope["values"]), ("本文とコメント", "本文", "コメント"))
        self.assertEqual(app.search.snippet["bg"], style.DARK.panel)
        self.assertEqual(app.canvas["bg"], style.DARK.canvas)
        paper = ImageTk.getimage(app._pages.photos[0])
        self.assertEqual(paper.getpixel((round(50 * app.zoom), round(50 * app.zoom)))[:3],
                         (255, 0, 0))
        self.assertFalse(app.dirty)

    def test_formula_preview_uses_copy(self):
        self.choose("ダーク")
        field = tk.Text(self.root)
        self.assertEqual(field["insertbackground"], style.DARK.ink)
        image = Image.new("RGB", (2, 1), "white")
        image.putpixel((0, 0), (0, 0, 0))
        part = preview.Part(texrender.parse_comment("$x$")[0], image)
        photo, = preview.insert_parts(field, [part], 40)
        rendered = ImageTk.getimage(photo).convert("RGB")
        self.assertEqual(rendered.getpixel((0, 0)), ImageColor.getrgb(style.DARK.ink))
        self.assertEqual(rendered.getpixel((1, 0)), ImageColor.getrgb(style.DARK.field))
        self.assertEqual(image.tobytes(), b"\x00\x00\x00\xff\xff\xff")

    def test_menu_arrow_is_centered_and_selection_keeps_keyboard_binding(self):
        self.open_paper()
        menu = next(w for w in self.app.actions if isinstance(w, ttk.Menubutton))
        arrow = ImageTk.getimage(menu.arrow)
        left, _, right, _ = arrow.getbbox()
        self.assertEqual(left + right, arrow.width)
        self.assertLess(right - left, arrow.width / 2)
        button = self.app._selection_menu
        theme = ttk.Style(self.root)
        self.assertEqual(theme.lookup(button["style"], "background"), style.PRIMARY)
        self.assertNotIn("Button.focus", str(theme.layout(button["style"])))
        self.assertTrue(button.bind("<Return>"))

    def test_long_manuscript_scrollbar_grip(self):
        self.open_paper()
        bar = self.app.vsb
        bar.set(0, .0001)
        self.root.update_idletasks()
        self.assertGreaterEqual(bar.winfo_width(), 21)
        elements = [bar.identify(bar.winfo_width() // 2, y) for y in range(bar.winfo_height())]
        self.assertGreaterEqual(elements.count("thumb"), 21)
        self.assertGreaterEqual(elements.count("uparrow"), 21)
