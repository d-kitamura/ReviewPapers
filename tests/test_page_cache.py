"""Exercise the cached view against PyMuPDF's normal uncached page renderer."""

import unittest
from unittest.mock import patch

import fitz

from packages.review import pdfview
from packages.review.viewport import arrange


def box(w=100, h=150):
    return {"width": w, "height": h, "x0": 0, "y0": 0}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.doc = fitz.open()
        self.addCleanup(self.doc.close)
        for i in range(22):
            page = self.doc.new_page(width=100, height=150)
            page.insert_text((15, 25), f"Page {i}")
            page.draw_line((20, 140), (80, 50))
        self.cache = pdfview.PageCache(self.doc)
        self.addCleanup(self.cache.clear)

    def whole(self, i):
        return self.cache.render(i, box(), (0, 0, 100, 150), 1, 100)

    def test_scroll_parses_once_then_reuses_pixels_on_return(self):
        with patch.object(fitz.Page, "get_displaylist", autospec=True,
                          side_effect=fitz.Page.get_displaylist) as parse:
            first = self.cache.render(0, box(), (0, 0, 100, 10), 1, 100)
            self.assertEqual(first.size, (100, 10))
            self.assertEqual(self.cache._bytes, 0)
            second = self.cache.render(0, box(), (0, 0, 100, 55), 1, 100)
            self.assertEqual(second.size, (100, 150))
            self.assertIsNone(self.cache._commands)
            self.cache.retain_visible(set())
            with patch.object(pdfview, "_rasterize", side_effect=AssertionError("redraw")):
                back = self.cache.render(0, box(), (0, 135, 100, 150), 1, 100)
            self.assertIs(second, back)
            self.assertEqual(parse.call_count, 1)
        self.assertEqual(back.image().tobytes(), self.doc[0].get_pixmap().samples)

    def test_offscreen_or_replaced_commands_are_released(self):
        for i in (0, 1):
            self.cache.render(i, box(), (0, 0, 100, 10), 1, 100)
            self.assertEqual(self.cache._commands[0], i)
        self.cache.retain_visible({1})
        self.assertIsNotNone(self.cache._commands)
        self.cache.retain_visible({0})
        self.assertIsNone(self.cache._commands)
        self.whole(0)
        self.cache.render(1, box(), (0, 0, 100, 10), 1, 100)
        self.cache.clear()
        self.assertFalse(self.cache._images)
        self.assertIsNone(self.cache._commands)
        self.assertEqual(self.cache._bytes, 0)

    def test_lru_keeps_twenty_pages_and_refreshes_hits(self):
        first = self.whole(0)
        for i in range(1, 20):
            self.whole(i)
        self.assertIs(self.whole(0), first)
        self.whole(20)
        self.assertIn(0, self.cache._images)
        self.assertNotIn(1, self.cache._images)
        self.assertEqual(len(self.cache._images), 20)
        self.assertEqual(self.cache._bytes, 20 * 100 * 150 * 3)

    def test_actual_rgb_bytes_override_page_count_and_allow_oversize_bypass(self):
        cost = 100 * 150 * 3
        with patch.object(pdfview, "MAX_RGB_BYTES", 2 * cost - 1):
            self.whole(1)
            second = self.whole(2)
            self.assertEqual(list(self.cache._images), [2])
            self.assertEqual(self.cache._bytes, len(second.rgb))
        self.cache.clear()
        with patch.object(pdfview, "MAX_RGB_BYTES", cost - 1):
            self.assertEqual(len(self.whole(3).rgb), cost)
            self.assertEqual(self.cache._bytes, 0)
            self.assertFalse(self.cache._images)

    def test_width_change_at_same_percentage_discards_old_scale(self):
        self.whole(0)
        self.whole(1)
        larger = self.cache.render(0, box(140, 210), (0, 0, 140, 170), 1.4, 100)
        self.assertEqual(larger.bounds, (0, 0, 140, 210))
        self.assertEqual(larger.size, (140, 210))
        self.assertEqual(list(self.cache._images), [0])
        self.assertEqual(self.cache._bytes, len(larger.rgb))

    def test_zoom_and_large_sheets_keep_crops_and_share_commands(self):
        with patch.object(fitz.Page, "get_displaylist", autospec=True,
                          side_effect=fitz.Page.get_displaylist) as parse:
            for scale, percent in [(2, 200), (4, 400), (22, 100)]:
                page_box = box(100 * scale, 150 * scale)
                for y in (0, 50):
                    region = (30, y, 110, y + 75)
                    result = self.cache.render(0, page_box, region, scale, percent)
                    self.assertEqual(result.bounds, region)
                    self.assertLessEqual(result.size[0], 82)
                    self.assertLessEqual(result.size[1], 77)
                    self.assertFalse(self.cache._images)
            self.assertEqual(parse.call_count, 1)

    def test_rotated_crops_annotations_and_fractional_zoom_match_page_renderer(self):
        with fitz.open() as doc:
            for angle in (0, 90, 180, 270):
                page = doc.new_page(width=340, height=420)
                page.insert_text((40, 72), "Note")
                page.add_highlight_annot(page.search_for("Note"))
                page.set_cropbox((10, 20, 309, 398))
                page.set_rotation(angle)
                doc.xref_set_key(page.xref, "UserUnit", "1.25")
            sizes = [pdfview.page_size_pt(doc, i) for i in range(len(doc))]
            layout, scale, _, _ = arrange(sizes, 595, 110, 16)
            cache = pdfview.PageCache(doc)
            for i, b in enumerate(layout):
                full = (0, 0, b["width"], b["height"])
                for bounds in [(17, 22, 145, 92), full]:
                    actual = cache.render(i, b, bounds, scale, 110)
                    mat = fitz.Matrix(scale, scale)
                    expected = doc[i].get_pixmap(matrix=mat, clip=fitz.Rect(bounds) / mat)
                    self.assertEqual((actual.x, actual.y), (expected.x, expected.y))
                    self.assertEqual(actual.image().tobytes(), expected.samples)
                self.assertIs(cache.render(i, b, full, scale, 110), actual)
            cache.clear()

    def test_same_number_in_different_documents_cannot_reuse_images(self):
        original = self.whole(0)
        with fitz.open() as second:
            second.new_page(width=100, height=150)
            cache = pdfview.PageCache(second)
            other = cache.render(0, box(), (0, 0, 100, 150), 1, 100)
            self.assertNotEqual(original.rgb, other.rgb)
            self.assertEqual(other.rgb, second[0].get_pixmap().samples)
