"""Full-text find on PDF pages and recorded comments, using synthetic data."""

from copy import deepcopy
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
import json

import fitz

from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin
from packages.review.search import Source, comment_sources, find_all, match_rects, page_source


class SearchTests(unittest.TestCase):
    def test_literal_case_width_and_original_offsets(self):
        source = Source(0, r"Ｆｉｇ．　２.３ (Fig. 2.3)　ｶﾞｲﾄﾞ　ガイド $\bm{x}_{ij}$")
        hits = find_all("fig.  2.3", [source])
        self.assertEqual([h.excerpt()[1] for h in hits], ["Ｆｉｇ．　２.３", "Fig. 2.3"])
        self.assertEqual([h.excerpt()[1] for h in find_all("ガイド", [source])],
                         ["ｶﾞｲﾄﾞ", "ガイド"])
        self.assertEqual(len(find_all("ガ", [source])), 2)
        self.assertEqual(find_all("ガ", [source])[0].excerpt()[1], "ｶﾞ")
        self.assertEqual(find_all(r"\bm{x}", [source])[0].excerpt()[1], r"\bm{x}")
        self.assertEqual(find_all(".*", [source]), [])
        self.assertEqual(find_all(" \t\n", [source]), [])

    def test_adjacent_occurrences_ligature_and_case_expansion(self):
        hits = find_all("ss", [Source(1, "ßSSss")])
        self.assertEqual([h.excerpt()[1] for h in hits], ["ß", "SS", "ss"])
        self.assertEqual(len(find_all("f", [Source(0, "ﬀf")])), 2)
        self.assertEqual(len(find_all("レ", [Source(0, "レレレ")])), 3)

    def test_comment_order_is_the_same_as_the_markers_and_text_is_frozen(self):
        a = new_comment_pin(1, 10, 20, "A A")
        b = new_comment_pin(0, 20, 50, "a")
        c = new_comment_pin(0, 80, 70, "B")
        sources = comment_sources([a, b, c])
        a.text = "edited"
        hits = find_all("A", [*sources, Source(0, "A"), Source(1, "a")])
        self.assertEqual([(h.source.page, h.source.number) for h in hits],
                         [(0, None), (0, 1), (1, None), (1, 3), (1, 3)])
        self.assertEqual(hits[-1].source.pin_id, a.id)
        self.assertEqual(find_all("AA", [Source(0, "A"), Source(1, "A")]), [])
        cancel = Event()
        cancel.set()
        self.assertEqual(find_all("A", sources, cancel), [])

    def test_multiline_rotated_page_geometry(self):
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((50, 100), "測定信号\n処理結果", fontname="japan")
            page.insert_text((50, 200), "hello\nworld")
            for angle in (0, 90, 180, 270):
                page.set_rotation(angle)
                source = page_source(page)
                hit, = find_all("信号処理", [source])
                rects = match_rects(page, hit)
                self.assertEqual(len(rects), 2)
                for word, rect in zip(("信号", "処理"), rects):
                    expected = page.search_for(word)[0] * page.rotation_matrix
                    self.assertLess(max(abs(a - b) for a, b in zip(expected, rect)), 0.01)
                english, = find_all("hello world", [source])
                self.assertEqual(len(match_rects(page, english)), 2)

    def test_scanned_page_still_has_searchable_comments(self):
        with fitz.open() as doc:
            page = doc.new_page()
            image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 50, 50), False)
            image.clear_with(150)
            page.insert_image(fitz.Rect(0, 0, 400, 400), pixmap=image)
            note = new_comment_pin(0, 10, 20, "画像の説明")
            sources = [page_source(page), *comment_sources([note])]
            self.assertEqual(sources[0].text, "")
            match, = find_all("画像", sources)
            self.assertEqual(match.source.pin_id, note.id)


class FindBarTests(unittest.TestCase):
    def setUp(self):
        try:
            root = self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        root.attributes("-alpha", 0)
        self.app = app = ReviewApp(root)
        self.addCleanup(self.finish)
        with fitz.open() as doc:
            page = doc.new_page(width=600, height=800)
            page.insert_text((50, 80), "信号を確認", fontname="japan", fontsize=15)
            page.insert_text((180, 154), "Fig. 2.3")
            doc.new_page(width=600, height=800)
            page = doc.new_page(width=600, height=800)
            page.insert_text((490, 630), "信号の比較", fontname="japan", fontsize=15)
            pdf = doc.tobytes()
        self.point = new_comment_pin(1, 420, 630, r"信号の定義を確認 $\bm{x}$")
        self.span = new_comment_pin(2, 495, 610, "修正して信号を比較",
                                    TextSelection("信号", [(490, 615, 520, 633)]), "blue")
        record = ReviewRecord("id", "名前", "原稿.pdf", comments=[self.span, self.point])
        app._start(Project(pdf, record))
        self.original = deepcopy(record)
        self.wait(lambda: app.page_layout and app._resize_after_id is None)
        app._open_search()
        self.bar = app.search
        self.wait(lambda: self.bar.winfo_ismapped() and app._resize_after_id is None)

    def finish(self):
        if self.app.doc is not None and not self.app.doc.is_closed:
            self.app.doc.close()
        if self.app._resize_after_id:
            self.root.after_cancel(self.app._resize_after_id)
        self.root.destroy()

    def wait(self, check):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.root.update()
            if check():
                return
            time.sleep(0.01)
        self.fail("search or layout did not finish")

    def test_search_failure_keeps_private_diagnostics_out_of_the_bar(self):
        with patch("packages.review.searchbar.find_all", side_effect=RuntimeError("PRIVATE")):
            self.bar.query.set("信号")
            self.bar.step(1)
            self.wait(lambda: self.bar._timer is None)
        self.assertIn("検索できません", self.bar.location["text"])
        self.assertNotIn("PRIVATE", self.bar.snippet.get("1.0", "end"))
        self.run_query("比較")
        self.assertTrue(self.bar.hits)

    def run_query(self, query, scope=0):
        bar = self.bar
        bar.scope.current(scope)
        bar.query.set(query)
        bar.step(1)
        self.wait(lambda: bar._timer is None)
        self.assertNotIn("検索できません", bar.location["text"])

    def test_both_sources_scroll_wrap_edit_and_zoom_with_no_saved_marks(self):
        app, bar = self.app, self.bar
        app._zoom_center(250)
        self.wait(lambda: app._resize_after_id is None)
        self.run_query("信号")
        self.assertEqual(bar.count["text"], "1 / 4")
        self.assertEqual(bar.location["text"], "1 頁　本文")
        self.assertEqual(len(app.canvas.find_withtag("search")), 1)
        bar.prev.invoke()
        self.assertEqual(bar.active.source.number, 2)
        self.assertEqual(app.page_index, 2)
        self.assertGreater(app.canvas.canvasx(0), 0)
        self.assertEqual(bar.snippet.get("match.first", "match.last"), "信号")
        x, y = app._pin_layout.centers[self.span.id]
        box = app.page_layout[2]
        self.assertIs(app._comment_at(box["x0"] + x * app.zoom - app.canvas.canvasx(0),
                                      box["y0"] + y * app.zoom - app.canvas.canvasy(0)), self.span)
        bar.next.invoke()
        self.assertEqual(bar.index, 0)
        app._step_search(1)
        self.assertEqual(bar.location["text"], "2 頁　コメント 1")
        with patch.object(app.editor, "open") as edit:
            bar.edit.invoke()
            self.assertIs(edit.call_args.args[1], self.point)
        bar.step(1)
        self.assertEqual(bar.location["text"], "3 頁　本文")
        app._zoom_center(150)
        self.wait(lambda: app._resize_after_id is None)
        rect = app.canvas.coords("search")
        self.assertAlmostEqual(rect[0], app.page_layout[2]["x0"] + 490 * app.zoom - 1, delta=1)
        self.assertEqual(app.record, self.original)
        self.assertFalse(app.dirty)
        self.assertFalse(app.history.available(False))
        with TemporaryDirectory() as folder:
            out = Path(folder) / "test.rps"
            app.project.save(out)
            with ZipFile(out) as work:
                data = json.loads(work.read("review.json"))
                self.assertEqual(set(data), {"version", "record"})
                self.assertEqual(work.read("original.pdf"), app.project.pdf)
            self.assertEqual(Project.load(out).record, self.original)

    def test_scopes_comment_only_skips_pdf_and_uses_tex_source(self):
        bar = self.bar
        self.run_query(r"\bm", 2)
        self.assertEqual(bar.pages, [])
        self.assertEqual(bar.active.source.pin_id, self.point.id)
        self.run_query("信号", 2)
        self.assertEqual(len(bar.hits), 2)
        self.assertTrue(all(h.source.pin_id for h in bar.hits))
        bar.scope.current(1)
        bar.scope.event_generate("<<ComboboxSelected>>")
        self.wait(lambda: bar._timer is None and not bar.active.source.pin_id)
        self.assertEqual(len(bar.hits), 2)
        self.assertEqual(len(bar.pages), 3)
        self.run_query("Ｆｉｇ．　２．３", 1)
        self.assertEqual(bar.active.excerpt()[1], "Fig. 2.3")
        self.assertFalse(bar.edit.winfo_manager())

    def test_refresh_after_edit_delete_undo_and_redo(self):
        app, bar = self.app, self.bar
        self.run_query("信号", 2)
        app.editor.open = Mock()
        bar.edit.invoke()
        commit = app.editor.open.call_args.args[-2]
        commit("定義変更", "pink")
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.active.source.pin_id, self.span.id)
        self.assertEqual(len(bar.hits), 1)
        bar.edit.invoke()
        app.editor.open.call_args.args[-1]()
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.count["text"], "0 件")
        self.assertIsNone(bar.active)
        self.assertFalse(app.canvas.find_withtag("search"))
        app._move_history(False)
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.active.source.pin_id, self.span.id)
        app._move_history(True)
        self.wait(lambda: bar._timer is None)
        self.assertIsNone(bar.active)

    def test_empty_repeated_input_and_closing_cancel_pending_work(self):
        app, bar = self.app, self.bar
        for value in ("定義", "Fig", "信号"):
            bar.query.set(value)
        self.wait(lambda: bar._timer is None)
        self.assertEqual(len(bar.hits), 4)
        self.run_query("見つからない語")
        self.assertEqual(bar.count["text"], "0 件")
        self.assertIn("disabled", bar.next.state())
        bar.query.set("信号")
        bar.hide()
        self.assertFalse(bar.winfo_manager())
        self.assertIsNone(bar._timer)
        self.assertFalse(app.canvas.find_withtag("search"))
        app._open_search()
        self.wait(lambda: bar._timer is None)
        self.assertEqual(len(bar.hits), 4)
        bar.query.set("  ")
        self.assertFalse(bar.hits)
        self.assertFalse(app.canvas.find_withtag("search"))
        self.assertFalse(app.dirty)

    def test_key_bindings_and_real_entry(self):
        app, bar = self.app, self.bar
        bar.entry.focus_force()
        self.root.update()
        bar.entry.insert(0, "信号")
        bar.entry.event_generate("<Return>")
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.index, 0)
        for key, expected in [("<Return>", 1), ("<Shift-Return>", 0),
                              ("<Shift-F3>", 3), ("<F3>", 0)]:
            bar.entry.event_generate(key)
            self.root.update()
            self.assertEqual(bar.index, expected, key)
        bar.entry.event_generate("<Escape>")
        self.root.update()
        self.assertFalse(bar.winfo_manager())
        app.canvas.event_generate("<Control-f>")
        self.wait(lambda: bool(bar.winfo_manager()))
        self.assertEqual(bar.query.get(), "信号")

    @unittest.skipUnless(sys.platform == "win32", "Windows Unicode input")
    def test_ime_letter_r_is_not_the_f3_shortcut(self):
        bar = self.bar
        bar.entry.focus_force()
        self.root.update()
        send = ctypes.WinDLL("user32", use_last_error=True).SendMessageW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send.restype = ctypes.c_ssize_t
        with patch.object(self.app, "_step_search") as step:
            send(bar.entry.winfo_id(), 0x0109, ord("r"), 1)
            self.root.update()
            self.assertEqual(bar.entry.get(), "r")
            step.assert_not_called()
            bar.entry.event_generate("<F3>")
            self.root.update()
            step.assert_called_once_with(1)

    def test_comment_addition_updates_zero_results_on_page_without_text(self):
        app, bar = self.app, self.bar
        self.run_query("新しい指摘")
        self.assertIsNone(bar.active)
        with patch.object(app.editor, "open") as editor:
            app._open_comment_dialog(1, 90, 150)
            editor.call_args.args[-2]("新しい指摘", "pink")
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.active.source.number, 1)
        self.assertEqual(app.page_index, 1)
        self.assertEqual(bar.count["text"], "1 / 1")

    def test_delayed_result_cannot_replace_a_newer_query(self):
        bar = self.bar
        release = Event()
        self.addCleanup(release.set)
        with patch("packages.review.searchbar.find_all",
                   side_effect=lambda *_: release.wait(3) and find_all("旧", [Source(0, "旧")])):
            bar.scope.current(2)
            bar.query.set("旧")
            bar.step(1)
            self.wait(lambda: bar._future is not None and bar._future.running())
        bar.query.set("定義")
        release.set()
        self.wait(lambda: bar._timer is None)
        self.assertEqual(bar.active.excerpt()[1], "定義")
