"""Review PDF order, per-page navigation and local marker placement."""

from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import fitz

from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.pdfcompose import comment_parts, source_box
from packages.review.reportpdf import (
    LINK_VIEW_PADDING, LIST_HEIGHT, PIN_FILL_OPACITY, PIN_RADIUS,
    generate_comment_pdf,
)
from packages.review.selection import pin_positions


class InterleavedTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "result.pdf"
        self.paper = fitz.open()
        self.addCleanup(self.paper.close)
        for n in range(1, 4):
            self.paper.new_page().insert_text((60, 60), f"Manuscript {n}")
        self.record = ReviewRecord("draft", "draft", "draft.pdf")

    def publish(self):
        generate_comment_pdf(self.record, self.paper.tobytes(), str(self.output), "Review", two_up=False)
        output = fitz.open(self.output)
        self.addCleanup(output.close)
        return output

    def test_three_list_pages_before_second_original_and_original_links(self):
        self.paper[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(55, 46, 144, 64),
                                   "page": 1, "to": fitz.Point(32, 38)})
        # Each 30-line entry fits a page, but two cannot share one.
        self.record.comments = [
            new_comment_pin(0, 70, 100 + n * 60,
                            "\n".join(f"Part{n}Line{i}" for i in range(30)))
            for n in range(3)
        ]
        self.record.comments.append(new_comment_pin(1, 80, 170, "SecondPageComment"))
        doc = self.publish()
        self.assertEqual(len(doc), 7)
        for i, original in enumerate([0, 4, 6], 1):
            self.assertIn(f"Manuscript {i}", doc[original].get_text())
        self.assertEqual([link["page"] for link in doc[0].get_links()], [4, 1, 2, 3])
        for i in range(3):
            listing = doc[i + 1]
            self.assertIn(f"Part{i}Line29", listing.get_text())
            self.assertNotIn("SecondPageComment", listing.get_text())
            link, *nav = listing.get_links()
            self.assertEqual([item["page"] for item in nav], [[2], [1, 3], [2, 5]][i])
            self.assertTrue(all(item["from"].y0 > link["from"].y1 for item in nav))
            self.assertEqual(link["page"], 0)
            self.assertAlmostEqual(link["to"].y, 100 + i * 60 - PIN_RADIUS - LINK_VIEW_PADDING)
        self.assertIn("SecondPageComment", doc[5].get_text())
        self.assertEqual(doc[4].get_links()[0]["page"], 5)
        self.assertEqual([link["page"] for link in doc[5].get_links()], [4, 3])
        self.assertFalse(doc[6].get_links())
        self.assertEqual(doc.get_toc(), [
            [1, "p. 1（3件）", 2], [2, "一覧 1 / 3　①", 2], [2, "一覧 2 / 3　②", 3],
            [2, "一覧 3 / 3　③", 4], [1, "p. 2（1件）", 6],
        ])

    def test_single_oversized_comment_breaks_without_lost_lines_or_empty_page(self):
        body = "\n".join(f"unique{i:03d}" for i in range(105))
        self.record.comments.append(new_comment_pin(0, 80, 80, body))
        doc = self.publish()
        self.assertEqual(len(doc), 6)
        for i in [1, 2, 3]:
            self.assertIn("unique", doc[i].get_text())
            self.assertEqual(doc[i].get_links()[0]["page"], 0)
        lines = [line for i in [1, 2, 3] for line in doc[i].get_text().splitlines()
                 if line.startswith("unique")]
        self.assertEqual(lines, body.splitlines())
        self.assertEqual(doc[0].get_links()[0]["page"], 1)

    def test_identical_badges_and_relocation_of_legacy_range_pins(self):
        self.paper[0].insert_text((160, 164), "契約", fontname="japan", fontsize=12)
        self.paper[0].insert_text((160, 144), "研究室", fontname="japan", fontsize=12)
        pins = self.record.comments
        for word, color in [("契約", "yellow"), ("約", "pink")]:
            rect, = self.paper[0].search_for(word)
            pins.append(new_comment_pin(0, 15, 500, "replace", TextSelection(word, [tuple(rect)]), color))
        positions = pin_positions(pins, self.paper[0])
        first_x, first_y = positions[pins[0].id]
        x, y, _, _ = pins[0].selection.rects[0]
        self.assertTrue(0 < x - first_x <= PIN_RADIUS + 1 and 0 < y - first_y <= PIN_RADIUS)
        second_x, second_y = positions[pins[1].id]
        self.assertLess(abs(second_x - (x + 12)), 22)
        self.assertLess(abs(second_y - y), 10)
        self.assertEqual(pins[1].pdf_y, 500)
        doc = self.publish()
        markers = [[drawing for drawing in page.get_drawings()
                    if drawing["fill"] and abs(drawing["fill_opacity"] - PIN_FILL_OPACITY) < 0.001]
                   for page in [doc[0], doc[1]]]
        self.assertEqual([len(rows) for rows in markers], [2, 2])
        for i, (original, listed) in enumerate(zip(*markers)):
            self.assertEqual(original["fill"], listed["fill"])
            self.assertEqual(original["color"], listed["color"])
            self.assertAlmostEqual(original["rect"].width, listed["rect"].width, places=3)
            self.assertTrue(doc[1].get_links()[i]["from"].contains(listed["rect"]))
            self.assertIn(positions[pins[i].id], doc[0].get_links()[i]["from"])
            self.assertAlmostEqual(doc[1].get_links()[i]["to"].x, positions[pins[i].id][0], places=3)
        self.assertFalse(markers[0][0]["rect"].intersects(markers[0][1]["rect"]))

    def test_dense_range_and_point_markers_stay_on_their_page(self):
        pins = [new_comment_pin(0, 3, 3, "point") for _ in range(4)]
        pins += [new_comment_pin(0, 10, 10, "range", TextSelection("a", [(12, 12, 22, 25)]))
                 for _ in range(8)]
        positions = pin_positions(pins, self.paper[0])
        for x, y in positions.values():
            self.assertTrue(PIN_RADIUS <= x < 80 and PIN_RADIUS <= y < 80)
        for (x, y), (xx, yy) in combinations(positions.values(), 2):
            self.assertGreaterEqual(max(abs(x - xx), abs(y - yy)), 2 * PIN_RADIUS + 1)

    def test_global_numbers_size_both_links_on_the_second_original(self):
        pins = [new_comment_pin(0, 40 + 42 * (n % 12), 100 + 35 * (n // 12), "Earlier")
                for n in range(98)]
        pins.extend(new_comment_pin(1, x, 160, "Next") for x in (100, 101))
        self.record.comments = pins
        doc = self.publish()
        paper, listing = doc[-3], doc[-2]
        links = paper.get_links()
        self.assertEqual(len(links), 2)
        self.assertFalse(links[0]["from"].intersects(links[1]["from"]))
        for i, diameter in enumerate((18, 20.5)):
            hit = links[i]["from"]
            self.assertAlmostEqual(hit.width, diameter)
            self.assertAlmostEqual(hit.height, diameter)
            self.assertEqual(links[i]["page"], listing.number)
            back = listing.get_links()[i]
            self.assertEqual(back["page"], paper.number)
            self.assertAlmostEqual(back["to"].y, hit.y0 - LINK_VIEW_PADDING, places=3)
            self.assertAlmostEqual(back["from"].height, diameter)

    def test_no_annotations_only_emits_original_pages(self):
        doc = self.publish()
        self.assertFalse(doc.get_toc())
        self.assertEqual(len(doc), len(self.paper))
        for index, page in enumerate(doc):
            self.assertEqual(page.get_text(), self.paper[index].get_text())

    def test_source_continuations_never_orphan_a_label_or_lose_code_lines(self):
        lines = [f"line{i}" for i in range(150)]
        parts = list(comment_parts([
            {"kind": "line", "height": LIST_HEIGHT - 20, "runs": [], "literal": False},
            source_box(lines),
        ]))
        self.assertEqual(len(parts[0]), 1)
        self.assertEqual([line for part in parts[1:] for line in part[1]["lines"]], lines)
        for part in parts[1:]:
            self.assertEqual([block["kind"] for block in part], ["source_label", "source_box"])
            self.assertLessEqual(sum(block["height"] for block in part), LIST_HEIGHT)

    def test_rotated_original_link_points_to_displayed_marker(self):
        self.paper[1].set_rotation(90)
        self.record.comments.append(new_comment_pin(1, 110, 140, "check"))
        doc = self.publish()
        back, = doc[1].get_links()
        forward, = doc[2].get_links()
        self.assertEqual((back["page"], forward["page"]), (2, 1))
        self.assertIn((110, 140), back["from"])
        self.assertAlmostEqual(forward["to"].y, 140 - PIN_RADIUS - LINK_VIEW_PADDING)
