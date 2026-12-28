"""Mouse input on a real PDF with a small, display-independent canvas model."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fitz

from packages.review import pdfview
from packages.review.app import ReviewApp
from review_support import canvas_session
from packages.review.record import ReviewRecord


class ViewportTests(unittest.TestCase):
    def setUp(self):
        self.app = app = ReviewApp.__new__(ReviewApp)
        app.doc = fitz.open()
        self.addCleanup(app.doc.close)
        app.doc.new_page(width=600, height=800)
        page = app.doc.new_page(width=600, height=800)
        page.insert_text((160, 280), "予想される", fontname="japan", fontsize=12)
        app.session = canvas_session(ReviewRecord("paper", "paper", "paper.pdf"))
        app.canvas = Mock()
        app.canvas.winfo_width.return_value = 602
        app.canvas.winfo_height.return_value = 400
        app.canvas.canvasx.side_effect = lambda x: self.left + x
        app.canvas.canvasy.side_effect = lambda y: self.top + y
        app.canvas.yview.return_value = (0, 0.25)
        app.canvas.xview_moveto.side_effect = self.move_x
        app.canvas.yview_moveto.side_effect = self.move_y
        app.canvas.cget.return_value = "arrow"
        self.left, self.top = 0, 0
        app.UI_SCALE = 1
        app.busy = False
        app.page_layout = []
        app.page_index = 0
        app.zoom_percent = 100
        app._gesture = app._pointer = None
        app._text_page = app._page_text = None
        app._page_cache = pdfview.PageCache(app.doc)
        app._photos = {}
        app._sync_pin_pages = Mock()
        app._rendered_bounds = {}
        app._selection_photos = []
        app._comment_items = {}
        app._preview = Mock()
        app.editor = Mock(read_input=None)
        app._initial_view = None
        app.status = Mock()
        app._selection_menu = Mock()
        app._selection_menu.winfo_reqwidth.return_value = 100
        app._selection_menu.winfo_reqheight.return_value = 32
        app._selection_menu.winfo_manager.return_value = ""
        app.zoom_label = Mock()
        app.page_label = Mock()
        app.hsb = Mock()
        app._open_comment_dialog = Mock()
        app._draw_pins = Mock()
        photo = patch("packages.review.app.ImageTk.PhotoImage")
        photo.start()
        self.addCleanup(photo.stop)
        app._rebuild_page_layout()
        self.top = app.page_layout[1]["y0"] + 100

    def move_x(self, fraction):
        width = self.app.canvas.configure.call_args.kwargs["scrollregion"][2]
        self.left = round(max(0, min(fraction * width, width - 602)))

    def move_y(self, fraction):
        height = self.app.canvas.configure.call_args.kwargs["scrollregion"][3]
        self.top = round(max(0, min(fraction * height, height - 400)))

    def wheel(self, delta, state=4, num="??"):
        event = SimpleNamespace(x=167, y=175, delta=delta, state=state, num=num)
        self.assertEqual(self.app._on_mousewheel(event), "break")

    def test_ctrl_wheel_preserves_second_page_glyph_and_scroll_direction(self):
        app = self.app
        for delta, expected in [(120, 110), (240, 150), (-240, 110), (-120, 100)]:
            self.wheel(delta)
            self.assertEqual(app.zoom_percent, expected)
            x, y = app._page_point(167, 175, 1)
            # Each canvas origin rounds to a whole device pixel.
            self.assertAlmostEqual(x, 166, delta=1)
            self.assertAlmostEqual(y, 275, delta=1)
            self.assertEqual(app._text_at(167, 175), (0, 0))
        app.canvas.yview_scroll.assert_not_called()
        self.wheel(-120, state=0)
        app.canvas.yview_scroll.assert_called_once_with(60, "units")
        self.assertEqual(app.zoom_percent, 100)

    def test_zoom_limits_and_bounded_bitmaps(self):
        self.wheel(12000)
        self.assertEqual(self.app.zoom_percent, 400)
        x0, y0, x1, y1 = self.app._rendered_bounds[1]
        self.assertLessEqual(x1 - x0, 2 * 602)
        self.assertLessEqual(y1 - y0, 2 * 400)
        self.wheel(-12000)
        self.assertEqual(self.app.zoom_percent, 50)
        self.app.hsb.grid_remove.assert_called()
        self.wheel(0, num=4)
        self.assertEqual(self.app.zoom_percent, 60)
        self.wheel(0, num=5)
        self.assertEqual(self.app.zoom_percent, 50)

    def test_hover_and_drag_use_same_glyphs_after_zoom(self):
        self.wheel(360)
        app = self.app
        app.canvas.configure.assert_called_with(cursor="xterm")
        app.canvas.cget.return_value = "xterm"
        app._on_hover(SimpleNamespace(x=30, y=43))
        app.canvas.configure.assert_called_with(cursor="arrow")
        app._on_canvas_button_press(SimpleNamespace(x=167, y=175))
        app._on_canvas_button_release(SimpleNamespace(x=239, y=175))
        self.assertEqual(app._selection.text, "予想される")
        app._comment_selection()
        self.assertEqual(app._open_comment_dialog.call_args.kwargs["selection"].text, "予想される")

    def test_menu_outside_press_does_not_create_a_comment_or_eat_next_click(self):
        app = self.app
        app._on_canvas_button_press(SimpleNamespace(x=167, y=175))
        app._on_canvas_button_release(SimpleNamespace(x=216, y=175))
        menu = app._selection_menu
        menu.winfo_manager.return_value = "place"
        menu.winfo_width.return_value = 100
        menu.winfo_height.return_value = 32
        self.assertEqual(app._on_menu_press(SimpleNamespace(x=-80, y=0)), "break")
        menu.grab_release.assert_called_once()
        menu.place_forget.assert_called_once()
        event = SimpleNamespace(x=90, y=190)
        app._on_canvas_button_release(event)
        self.assertIsNone(app._selection)
        app._open_comment_dialog.assert_not_called()
        app._on_canvas_button_press(event)
        app._on_canvas_button_release(event)
        app._open_comment_dialog.assert_called_once_with(1, 89, 290)

    def test_revisit_uses_cached_page_with_correct_overlay_bounds(self):
        app = self.app
        # Scroll past the extra half-screen margin so the original Tk
        # image is destroyed and returning must use the packed RGB copy.
        self.top = app.page_layout[1]["y0"] + 300
        app._render_visible_pages()
        self.assertNotIn(0, app._photos)
        self.top = 0
        with patch.object(pdfview, "_rasterize", side_effect=AssertionError("redraw")):
            app._render_visible_pages()
        self.assertEqual(app._rendered_bounds[0], (0, 0, 600, 800))
        app._sync_pin_pages.assert_called_with({0})

    def test_clipped_render_uses_zoomed_page_coordinates(self):
        # The crop covers the same text as the full page, including after rotation.
        for rotation in (0, 90, 180, 270):
            page = self.app.doc[1]
            page.set_rotation(rotation)
            rect = page.search_for("予想")[0] * page.rotation_matrix
            pixels = (rect * fitz.Matrix(2.5, 2.5)).irect
            x, y, image = pdfview.render_region(self.app.doc, 1, 2.5, tuple(pixels))
            self.assertEqual((x, y), (pixels.x0, pixels.y0))
            self.assertEqual(image.size, (pixels.width, pixels.height))
            self.assertLess(image.getextrema()[0][0], 100)
