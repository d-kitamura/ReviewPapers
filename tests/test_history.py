"""Save boundaries and reversible single-comment operations."""

from dataclasses import replace
import unittest

from packages.review.history import CommentHistory
from packages.review.record import TextSelection, new_comment_pin


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.history = CommentHistory()
        self.first = new_comment_pin(0, 30, 15, "範囲", TextSelection("原稿", [(30, 15, 50, 30)]))
        self.second = new_comment_pin(1, 15, 12, "位置")
        self.pins = [self.first, self.second]

    def move(self, redo=False):
        self.assertTrue(self.history.move(self.pins, redo=redo))

    def test_add_edit_color_delete_and_restore_original_order(self):
        h = self.history
        added = new_comment_pin(1, 20, 22, "追加")
        original = replace(self.first)
        h.change(self.pins, None, added)
        h.change(self.pins, self.first, replace(self.first, text=r"$\bm{A}$", color="green"))
        h.change(self.pins, self.first, replace(self.first, color="blue"))
        h.change(self.pins, self.first, None)
        self.assertEqual(self.pins, [self.second, added])
        for _ in range(2):
            self.move()
            self.assertEqual(self.pins[0], replace(original, text=r"$\bm{A}$", color="blue"))
            self.move()
            self.assertEqual(self.pins[0].color, "green")
            self.move()
            self.move()
            self.assertEqual(self.pins, [original, self.second])
            self.assertFalse(h.dirty)
            self.assertFalse(h.move(self.pins, redo=False))
            for _ in range(4):
                self.move(True)
            self.assertEqual(self.pins, [self.second, added])
            self.assertFalse(h.available(True))

    def test_savepoint_noop_and_branch_after_undo(self):
        h = self.history
        h.change(self.pins, self.first, None)
        h.mark_saved()
        self.move()
        self.assertTrue(h.dirty)
        self.assertFalse(h.change(self.pins, self.second, replace(self.second)))
        self.move(True)
        self.assertFalse(h.dirty)
        self.move()
        h.change(self.pins, self.second, None)
        self.assertFalse(h.available(True))
        self.assertTrue(h.dirty)

    def test_history_limit_does_not_relabel_oldest_revision_as_saved(self):
        h = self.history
        for n in range(h.LIMIT + 1):
            h.change(self.pins, self.first, replace(self.first, text=str(n)))
        for _ in range(h.LIMIT):
            self.move()
        self.assertFalse(h.available(False))
        self.assertEqual(self.first.text, "0")
        self.assertTrue(h.dirty)

    def test_recovered_and_imported_documents_need_explicit_save(self):
        h = CommentHistory(imported=True)
        h.change(self.pins, self.first, None)
        h.move(self.pins, redo=False)
        self.assertTrue(h.dirty)
        h.mark_saved()
        self.assertFalse(h.dirty)
