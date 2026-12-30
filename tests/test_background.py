"""Real threads, deterministic UI scheduling, no display or PDF required."""

from collections import deque
from queue import SimpleQueue
from threading import Event, get_ident
import time
import unittest
from unittest.mock import patch

from packages.review.background import Outcome, run_in_background
from packages.review.pdfcompose import ExportProgress


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.ui = get_ident()
        self.timers = deque()
        self.results = []

    def after(self, delay, callback):
        self.assertEqual(get_ident(), self.ui)
        self.timers.append(callback)

    def finish(self, outcome):
        self.assertEqual(get_ident(), self.ui)
        self.assertFalse(self.timers)
        self.results.append(outcome)

    def drain(self):
        deadline = time.monotonic() + 3
        while self.timers:
            self.assertLess(time.monotonic(), deadline)
            self.timers.popleft()()
            time.sleep(.002)
        self.assertEqual(len(self.results), 1)

    def test_coalesces_progress_and_waits_for_worker_to_release_resources(self):
        events = SimpleQueue()
        ready, release = Event(), Event()
        updates = []

        def operation():
            events.put(ExportProgress("first"))
            events.put(ExportProgress("last"))
            ready.set()
            release.wait(3)
            return get_ident()

        run_in_background(self.after, operation, self.finish, progress=events,
                          on_progress=lambda msg: updates.append((get_ident(), msg)))
        try:
            self.assertTrue(ready.wait(3))
            self.timers.popleft()()
            self.assertEqual(updates, [(self.ui, ExportProgress("last"))])
            self.assertEqual(self.results, [])
        finally:
            release.set()
        self.drain()
        self.assertIsNone(self.results[0].error)
        self.assertNotEqual(self.results[0].value, self.ui)

    def test_returned_decision_and_raised_error_remain_distinct(self):
        problem = PermissionError()
        run_in_background(self.after, lambda: problem, self.finish)
        self.drain()
        self.assertEqual(self.results.pop(), Outcome(value=problem))

        def fail():
            raise problem

        run_in_background(self.after, fail, self.finish)
        self.drain()
        self.assertEqual(self.results.pop(), Outcome(error=problem))

    def test_start_failure_releases_busy_ui_once(self):
        problem = RuntimeError("thread unavailable")
        with patch("threading.Thread.start", side_effect=problem):
            run_in_background(self.after, lambda: self.fail("unexpected worker"), self.finish)
        self.drain()
        self.assertEqual(self.results.pop(), Outcome(error=problem))
