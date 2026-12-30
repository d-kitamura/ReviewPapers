"""Mouse input on a real PDF with a small, display-independent canvas model."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fitz

from packages.review import pdfview, viewport
from packages.review.app import ReviewApp
from packages.review.overlays import CommentOverlay
from packages.review.pagecanvas import PageCanvas
from packages.review.selection import PageTextCache
from packages.review.project import Project
from packages.review.session import EditSession
from packages.review.record import ReviewRecord


class LayoutTests(unittest.TestCase):
    def test_reading_a_gap_and_clicking_it_have_different_meanings(self):
        pages, *_ = viewport.arrange([(600, 800), (200, 75)], 602, 100, 16)
        for y in (800, 812, 815.9):
            self.assertEqual(viewport.reading_page(pages, y), 1)
            self.assertIsNone(viewport.page_at(pages, y))
        self.assertEqual(viewport.page_at(pages, 816), 1)
        self.assertIsNone(viewport.page_at(pages, 891))

    def test_jump_preserves_offset_or_centers_narrow_paper(self):
        pages, _, width, height = viewport.arrange([(600, 800), (200, 75)], 602, 200, 16)
        self.assertEqual(viewport.page_jump(pages, 0, 602, 250), (250 / width, 0))
        self.assertEqual(viewport.page_jump(pages, 1, 602, 550), (299 / width, 1616 / height))


class ViewportTests(unittest.TestCase):
    def setUp(self):
        self.app = app = ReviewApp.__new__(ReviewApp)
        with fitz.open() as doc:
            doc.new_page(width=600, height=800)
            page = doc.new_page(width=600, height=800)
            page.insert_text((160, 280), "予想される", fontname="japan", fontsize=12)
            project = Project(doc.tobytes(), ReviewRecord("paper", "paper", "paper.pdf"))
        app.doc = project.open_document()
        self.addCleanup(app.doc.close)
        app.session = EditSession(project)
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
        app._text_cache = PageTextCache(app.doc)
        app._pages = PageCanvas(app.canvas, app.doc)
        app._sync_pin_pages = Mock()
        app._marks = CommentOverlay(app.canvas, app.doc, app.UI_SCALE)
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
        photo = patch("packages.review.pagecanvas.ImageTk.PhotoImage")
        photo.start()
        self.addCleanup(photo.stop)
        app._rebuild_page_layout()
        self.top = app.page_layout[1]["y0"] + 100

    def scrollregion(self):
        # Cursor changes use configure too and must not replace the last region.
        return next(call.kwargs["scrollregion"] for call in reversed(
            self.app.canvas.configure.call_args_list) if "scrollregion" in call.kwargs)

    def move_x(self, fraction):
        width = self.scrollregion()[2]
        self.left = round(max(0, min(fraction * width, width - 602)))

    def move_y(self, fraction):
        height = self.scrollregion()[3]
        self.top = round(max(0, min(fraction * height, height - 400)))

    def wheel(self, delta, state=4, num="??", *, wait=True, x=167):
        event = SimpleNamespace(x=x, y=175, delta=delta, state=state, num=num)
        self.assertEqual(self.app._on_mousewheel(event), "break")
        if wait and self.app._zoom_after_id is not None:
            self.app.canvas.after.call_args.args[1]()

    def test_hundred_page_zoom_uses_validated_display_sizes_without_page_reads(self):
        app = self.app
        with fitz.open() as original:
            for i in range(100):
                page = original.new_page(width=430 if i % 3 else 590, height=90 if i == 99 else 790)
                if i % 4 == 1:
                    page.set_rotation(90)
            project = Project(original.tobytes(), ReviewRecord("long", "long", "long.pdf"))
        app.doc = project.open_document()
        self.addCleanup(app.doc.close)
        app.session = EditSession(project)
        sizes = project.page_sizes
        self.assertEqual((len(sizes), sizes[1], sizes[-1]), (100, (790, 430), (590, 90)))
        app.page_layout = []
        with patch.object(app, "_render_visible_pages"), \
                patch.object(fitz.Document, "load_page", side_effect=AssertionError("reread")), \
                patch.object(pdfview, "page_size_pt", side_effect=AssertionError("measured twice")):
            for percent in (100, 125, 400, 50, 100):
                app.zoom_percent = percent
                app._rebuild_page_layout()
                self.assertIs(project.page_sizes, sizes)
                self.assertEqual(len(app.page_layout), len(sizes))
                self.assertEqual([(b["width"], b["height"]) for b in app.page_layout],
                                 [(round(w * app.zoom), round(h * app.zoom)) for w, h in sizes])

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

    def test_wheel_burst_uses_final_anchor_and_one_layout(self):
        app = self.app
        text = app._text_for(1)
        app._text_for(0)
        with patch.object(app, "_rebuild_page_layout", wraps=app._rebuild_page_layout) as draw:
            for x in (100, 120, 167):
                self.wheel(120, wait=False, x=x)
            self.assertEqual(app.zoom_percent, 100)
            draw.assert_not_called()
            app.canvas.after.assert_called_once()
            app.canvas.after.call_args.args[1]()
            draw.assert_called_once_with((167, 175))
        self.assertIsNone(app._zoom_after_id)
        self.assertEqual(app.zoom_percent, 150)
        self.assertEqual(app._text_at(167, 175), (0, 0))
        self.assertIs(app._text_for(1), text)
        self.assertAlmostEqual(app._page_point(167, 175, 1)[0], 166, delta=1)

    def test_wheel_reversal_respects_limits_and_avoids_redundant_layout(self):
        app = self.app
        with patch.object(app, "_rebuild_page_layout", wraps=app._rebuild_page_layout) as draw:
            self.wheel(360, wait=False)
            self.wheel(-360)
            draw.assert_not_called()
            self.wheel(12000, wait=False)
            self.wheel(-120)
            self.assertEqual(app.zoom_percent, 350)
            self.wheel(-12000, wait=False)
            self.wheel(120)
            self.assertEqual(app.zoom_percent, 60)
            self.assertEqual(draw.call_count, 2)

    def test_pending_zoom_is_committed_before_other_input_and_view_snapshot(self):
        app = self.app
        self.wheel(120, wait=False)
        self.assertEqual(app._current_view().zoom, 110)
        self.wheel(120, wait=False)
        self.wheel(-120, state=0)
        app.canvas.yview_scroll.assert_called_once_with(60, "units")
        self.assertEqual(app.zoom_percent, 125)
        self.wheel(120, wait=False)
        app._zoom_center(app._next_zoom(1))
        self.assertEqual(app.zoom_percent, 175)
        self.wheel(-120, wait=False)
        app._go_to_page(1)
        self.assertEqual(app.zoom_percent, 150)
        self.assertIsNone(app._zoom_after_id)
        self.assertEqual(app.canvas.after_cancel.call_count, 4)

    def test_immediate_drag_and_selection_lock_out_late_zoom(self):
        app = self.app
        self.wheel(360, wait=False)
        app._on_canvas_button_press(SimpleNamespace(x=167, y=175))
        self.assertEqual(app.zoom_percent, 150)
        self.assertIsNone(app._zoom_after_id)
        self.wheel(120)
        app._on_canvas_button_release(SimpleNamespace(x=239, y=175))
        self.assertEqual(app._selection.text, "予想される")
        self.wheel(-120)
        self.assertEqual(app.zoom_percent, 150)
        app._clear_selection()
        app.busy = True
        self.wheel(-120)
        app.canvas.after.assert_called_once()

    def test_zoom_limits_and_bounded_bitmaps(self):
        self.wheel(12000)
        self.assertEqual(self.app.zoom_percent, 400)
        x0, y0, x1, y1 = self.app._pages.bounds[1]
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
        self.assertNotIn(0, app._pages.photos)
        self.top = 0
        with patch.object(pdfview, "_rasterize", side_effect=AssertionError("redraw")):
            app._render_visible_pages()
        self.assertEqual(app._pages.bounds[0], (0, 0, 600, 800))
        app._sync_pin_pages.assert_called_with({0})

    def test_clipped_render_uses_zoomed_page_coordinates(self):
        # The crop covers the same text as the full page, including after rotation.
        for rotation in (0, 90, 180, 270):
            page = self.app.doc[1]
            page.set_rotation(rotation)
            rect = page.search_for("予想")[0] * page.rotation_matrix
            pixels = (rect * fitz.Matrix(2.5, 2.5)).irect
            box = {"x0": 0, "y0": 0, "width": round(page.rect.width * 2.5),
                   "height": round(page.rect.height * 2.5)}
            # Changing the PDF rotation invalidates any cached drawing commands.
            bitmap = pdfview.PageCache(self.app.doc).render(1, box, tuple(pixels), 2.5, 250)
            self.assertEqual((bitmap.x, bitmap.y), (pixels.x0, pixels.y0))
            self.assertEqual(bitmap.size, (pixels.width, pixels.height))
            self.assertLess(bitmap.image().getextrema()[0][0], 100)
