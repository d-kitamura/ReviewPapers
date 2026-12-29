"""Contracts at the boundaries between Tk, the editing session and file readers."""

import tkinter as tk
import unittest
from unittest.mock import Mock

from packages.review.commentlist import CommentList
from packages.review.manipulation import Pan, PointerGesture, TextDrag
from packages.review.record import ReviewRecord, new_comment_pin
from packages.review.viewport import arrange, crop
from review_support import canvas_session


class WorkflowTests(unittest.TestCase):
    def test_draft_is_separate_from_history_and_can_be_emptied(self):
        record = ReviewRecord("paper", "原稿", "paper.pdf")
        session = canvas_session(record)
        edit = session.begin(0, 72, 72, None, None)
        self.assertIsNone(session.draft(lambda: ("", "blue")))
        draft = session.draft(lambda: ("初稿", "blue"))
        self.assertFalse(session.history.dirty)
        self.assertEqual(record.comments, [])
        self.assertTrue(session.commit(edit, draft.text, draft.color))
        pin, = record.comments
        session.history.mark_saved()
        session.begin(0, 72, 72, pin, None)
        self.assertIsNone(session.draft(lambda: (pin.text, pin.color)))
        blank = session.draft(lambda: ("", pin.color))
        self.assertEqual((blank.id, blank.text), (pin.id, ""))
        session.pending = None
        self.assertIsNone(session.draft(lambda: ("別案", "green")))
        self.assertEqual(record.comments[0].text, "初稿")
        self.assertFalse(session.history.dirty)

    def test_gesture_locks_onto_press_location_once(self):
        for start, expected in [(None, Pan), ((0, 0), TextDrag)]:
            gesture = PointerGesture((10, 10))
            locate = Mock(return_value=start)
            self.assertFalse(gesture.advance(12, 12, 4, locate))
            locate.assert_not_called()
            self.assertTrue(gesture.advance(13, 12, 4, locate))
            target = gesture.target
            self.assertIsInstance(target, expected)
            self.assertTrue(gesture.advance(10, 10, 4, locate))
            self.assertIs(gesture.target, target)
            locate.assert_called_once_with(10, 10)

    def test_mixed_page_widths_and_reuse_of_visible_crop(self):
        pages, scale, width, height = arrange([(200, 300), (100, 200)], 202, 200, 16)
        self.assertEqual((scale, width, height), (2, 400, 1016))
        page = pages[1]
        self.assertEqual((page["x0"], page["y0"]), (100, 616))
        bounds = crop(page, (130, 720, 100, 80), None)
        self.assertEqual(bounds, (0, 64, 180, 224))
        self.assertIsNone(crop(page, (140, 730, 100, 80), bounds))
        self.assertIsNone(crop(page, (0, 0, 100, 80), None))

    def test_list_uses_stable_id_after_renumber_and_obeys_busy_state(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        allowed = Mock(return_value=False)
        edit = Mock()
        listing = CommentList(root, 1, can_edit=allowed, edit=edit, search=Mock(),
                              locate=Mock(), end_browse=Mock())
        a = new_comment_pin(1, 12, 20, "二ページ目")
        b = new_comment_pin(0, 50, 90, "一ページ目")
        listing.refresh([a])
        listing.refresh([a, b])
        self.assertEqual(listing.tree.get_children(), (b.id, a.id))
        listing.tree.selection_set(a.id)
        listing._choose(None)
        edit.assert_not_called()
        allowed.return_value = True
        listing._choose(None)
        edit.assert_called_once()
        self.assertEqual(edit.call_args.args[0], a.id)
        # Tk schedules a theme notification when the swatch column is set up.
        # Drain it before destroying this test's short-lived interpreter.
        root.update_idletasks()
