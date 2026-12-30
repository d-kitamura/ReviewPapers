"""Verify marker dimensions, visible ink and placement across digit boundaries."""

from itertools import combinations
import unittest

import fitz

from packages.review.app import ReviewApp
from packages.review.markerimage import marker_image
from packages.review.markers import INK, pin_radius_pt
from packages.review.pdfdraw import _draw_number, PIN_FILL_OPACITY
from packages.review.pinlayout import PinLayout
from packages.review.record import COLORS, TextSelection, new_comment_pin
from packages.review.selection import pin_positions


class MarkerTests(unittest.TestCase):
    def test_screen_sizes_bold_ink_and_transparency(self):
        app = ReviewApp.__new__(ReviewApp)
        app.UI_SCALE = 1.25
        app.zoom = 3
        for number, diameter in [(1, 30), (88, 30), (99, 30), (100, 34), (888, 34),
                                 (999, 34), (1000, 34)]:
            for color in COLORS:
                with self.subTest(number=number, color=color):
                    image = marker_image(number, color, app._pin_radius(number))
                    self.assertEqual(image.size, (diameter, diameter))
                    self.assertEqual(image.getpixel((0, 0))[3], 0)
                    pixels = image.getchannel("A").tobytes()
                    self.assertTrue(any(0 < a < 255 for a in pixels))
                    ink = [(x, y) for x in range(diameter) for y in range(diameter)
                           if image.getpixel((x, y))[3] == 255
                           and max(abs(a - b) for a, b in zip(image.getpixel((x, y)), INK)) < 48]
                    self.assertGreater(len(ink), 10)
                    self.assertTrue(all(0.1 * diameter < x < 0.9 * diameter for x, _ in ink))
        app.zoom = 0.5
        self.assertLessEqual(app._pin_radius(100), 6)

    def test_crossing_100_on_another_page_invalidates_cached_centers(self):
        previous = [new_comment_pin(0, 40, 50, "Earlier") for _ in range(98)]
        pin = new_comment_pin(1, 1, 1, "Corner")
        layout = PinLayout()
        layout.update(previous + [pin])
        with fitz.open() as doc:
            page = doc.new_page()
            for number in (99, 100, 99):
                self.assertEqual(layout.number_for(pin), number)
                self.assertNotIn(pin.id, layout.centers)
                layout.centers.update(pin_positions([pin], page, first_number=number))
                self.assertEqual(layout.centers[pin.id], (pin_radius_pt(number) + 0.5,) * 2)
                if number == 99:
                    previous.append(new_comment_pin(0, 80, 50, "Insert"))
                else:
                    previous.pop()
                layout.update(previous + [pin])
        self.assertEqual((pin.pdf_x, pin.pdf_y), (1, 1))

    def test_mixed_radii_at_corners_with_range_and_point_priority(self):
        with fitz.open() as doc:
            page = doc.new_page(width=250, height=250)
            selection = TextSelection("A", [(5, 5, 14, 16)])
            pins = [new_comment_pin(0, 1, 1, "First", selection)]
            pins.extend(new_comment_pin(0, x, y, "Point")
                        for x, y in [(1, 1), (2, 1), (1, 2), (249, 249), (248, 247)])
            placed = pin_positions(pins, page, first_number=99)
            self.assertEqual(placed[pins[1].id], (pin_radius_pt(100) + 0.5,) * 2)
            rects = []
            for number, pin in enumerate(pins, 99):
                x, y = placed[pin.id]
                r = pin_radius_pt(number)
                box = fitz.Rect(x - r, y - r, x + r, y + r)
                self.assertTrue(page.rect.contains(box))
                rects.append(box)
            for a, b in combinations(rects, 2):
                self.assertFalse(a.intersects(b))

    def test_dense_ranges_keep_order_and_hitboxes_disjoint_across_grid_boundaries(self):
        with fitz.open() as doc:
            page = doc.new_page()
            target = TextSelection("word", [(270, 345, 300, 362)])
            pins = [new_comment_pin(0, 270, 345, "note", target) for _ in range(130)]
            # Include exact cell edges, a diagonal neighbor, and both radii.
            pins[0] = new_comment_pin(0, 247.5, 337.5, "point")
            pins[1] = new_comment_pin(0, 247.49, 337.49, "point")
            placed = pin_positions(pins, page)
            self.assertEqual(placed[pins[0].id], (247.5, 337.5))
            self.assertEqual(list(placed), [p.id for p in pins])
            self.assertEqual(placed, pin_positions(pins, page))
            centers = [(x, y, pin_radius_pt(n)) for n, (x, y) in enumerate(placed.values(), 1)]
            for (x, y, r), (a, b, other) in combinations(centers, 2):
                self.assertGreaterEqual(max(abs(x - a), abs(y - b)), r + other + 2)
            self.assertEqual(target.rects, [(270, 345, 300, 362)])

    def test_vector_markers_reopen_with_bold_text_inside_each_hitbox(self):
        with fitz.open() as doc:
            page = doc.new_page()
            boxes = {}
            for i, number in enumerate((1, 42, 99, 100, 888, 999, 1000)):
                pin = new_comment_pin(0, 60 + 70 * i, 50, "Test")
                boxes[str(number)] = _draw_number(page, (pin.pdf_x, pin.pdf_y), number, pin)
            data = doc.tobytes()
        with fitz.open(stream=data, filetype="pdf") as result:
            page = result[0]
            self.assertFalse(page.get_images())
            faces = [s for s in page.get_drawings()
                     if s["fill"] and abs(s["fill_opacity"] - PIN_FILL_OPACITY) < 0.001]
            self.assertEqual(len(faces), len(boxes))
            for (digits, box), face in zip(boxes.items(), faces):
                self.assertAlmostEqual(face["rect"].width, 18 if len(digits) < 3 else 20.5, places=3)
                self.assertAlmostEqual(face["rect"].height, box.width, places=3)
                for actual, expected in zip(face["rect"], box):
                    self.assertAlmostEqual(actual, expected, places=3)
                spans = [span for b in page.get_text("dict", clip=box)["blocks"]
                         for line in b["lines"] for span in line["spans"]]
                span, = spans
                self.assertEqual(span["text"], digits)
                self.assertTrue(span["flags"] & fitz.TEXT_FONT_BOLD)
                self.assertLess(fitz.Rect(span["bbox"]).width, 0.72 * box.width)
