"""Exercise the hover delay, rich text rendering and cancellation in Tk."""

import gc
import sys
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fitz
from PIL import Image

from packages.review import preview, texrender
from packages.review.editor import CommentEditor
from packages.review.selection import join_original
from packages.review.app import ReviewApp
from packages.review.project import Project
from packages.review.record import ReviewRecord, TextSelection, new_comment_pin


def inline_render(operation, *args):
    # Keep the fake images and the instrumented compiler local in tests of
    # Tk delivery. Real cross-process calls are exercised in test_pdfworker.
    return operation(*args)


class OriginalTextTests(unittest.TestCase):
    def test_join_lines_preserves_characters_and_word_boundaries(self):
        cases = [
            ("提案手法の\n有効性を\n検証した．", "提案手法の有効性を検証した．"),
            ("結果は\nFig. 2.3\nに示す．", "結果はFig. 2.3に示す．"),
            ("the proposed\nmethod", "the proposed method"),
            ("Fig.\r\n2 shows A,\nB and C.", "Fig. 2 shows A, B and C."),
            ("a non-\nnegative\nvalue", "a non-negative value"),
            ("a  b\n c \nd", "a  b c d"),
            ("改行なし　a  b 😀", "改行なし　a  b 😀"),
            ("参考文献\n[1]\nの結果", "参考文献[1]の結果"),
            ("\n複数\n\n行\r\n", "複数行"),
        ]
        for original, expected in cases:
            with self.subTest(original=original):
                self.assertEqual(join_original(original), expected)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        # A test per Tk root leaves cycles from the last window. Release
        # them on the UI thread before the preview worker can run GC.
        gc.collect()
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.root = root
        self.addCleanup(root.destroy)
        root.attributes("-alpha", 0.0)
        self.errors = []
        root.report_callback_exception = lambda _, error, trace: self.errors.append(error)
        self.app = app = ReviewApp(root)
        with fitz.open() as doc:
            doc.new_page(width=600, height=800)
            pdf = doc.tobytes()
        self.first = new_comment_pin(0, 80, 90, "変更する", TextSelection(
            "対\n象", [(80, 100, 180, 115), (80, 130, 120, 145)]))
        self.second = new_comment_pin(0, 250, 190, "別のコメント", color="pink")
        record = ReviewRecord("paper", "paper", "paper.pdf", comments=[self.first, self.second])
        app._start(Project(pdf, record))
        self.addCleanup(app.doc.close)
        app.editor.open = Mock()
        self.preview = app._preview
        self.addCleanup(self.preview.hide)
        self.wait_for(lambda: bool(app.page_layout))
        self.assertEqual(preview.HOVER_MS, 250)
        delay = patch.object(preview, "HOVER_MS", 10)
        delay.start()
        self.addCleanup(delay.stop)

    def wait_for(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if condition():
                return
            time.sleep(.01)
        self.fail("Tk did not reach the expected state")

    def event(self, x, y):
        app = self.app
        return SimpleNamespace(x=round(x * app.zoom + app.page_layout[0]["x0"]),
                               y=round(y * app.zoom))

    def body(self):
        return next(w for w in self.preview._box.winfo_children() if isinstance(w, tk.Text))

    def test_range_and_pin_preview_do_not_consume_click_or_change_document(self):
        app = self.app
        for event in (self.event(100, 138), self.event(*app._marks.layout.centers[self.first.id])):
            app._on_hover(event)
            self.assertIsNone(self.preview._box)
            self.wait_for(lambda: self.preview._box is not None)
            self.assertEqual(self.body().get("1.0", "end-1c"), self.first.text)
            self.assertIsNone(app.root.grab_current())
            box = self.preview._box
            self.assertTrue(box.winfo_ismapped())
            self.assertGreater(box.winfo_y(), event.y)
            app._on_canvas_button_press(event)
            self.assertIsNone(self.preview._box)
            app._on_canvas_button_release(event)
            self.assertIs(app.editor.open.call_args.args[1], self.first)
        self.assertFalse(app.dirty)
        self.assertEqual(len(app.record.comments), 2)

    def test_leave_drag_and_scroll_cancel_pending_or_visible_preview(self):
        app = self.app
        event = self.event(100, 106)
        app._on_hover(event)
        app._on_leave(None)
        self.assertIsNone(self.preview._timer)
        app._on_hover(event)
        self.wait_for(lambda: self.preview._box is not None)
        app.canvas.yview_scroll(30, "units")
        self.wait_for(lambda: self.preview._box is None)
        app._on_canvas_button_press(event)
        app._on_hover(event)
        self.assertIsNone(self.preview.pin)
        self.assertIsNone(self.preview._timer)

    def test_long_comment_stays_inside_lower_right_edge(self):
        canvas = self.app.canvas
        w, h = canvas.winfo_width(), canvas.winfo_height()
        self.first.text = "長い説明をここに入力します。" * 100
        self.preview.hover(self.first, w - 2, h - 2)
        self.wait_for(lambda: self.preview._box is not None)
        box = self.preview._box
        self.assertGreaterEqual(box.winfo_x(), 0)
        self.assertLessEqual(box.winfo_x() + box.winfo_width(), w)
        self.assertGreaterEqual(box.winfo_y(), 0)
        self.assertLess(box.winfo_y() + box.winfo_height(), h - 2)
        self.assertIn("続き", box.winfo_children()[1].cget("text"))
        self.app._on_leave(None)
        self.assertIsNone(self.preview._box)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_inline_display_and_unrenderable_source(self, render):
        render.side_effect = [Image.new("RGB", (45, 20)), Image.new("RGB", (600, 80)),
                              ValueError("formula")]
        self.first.text = r"ここで $\bm{x}_i$ とする。\begin{align*}a &= b\end{align*}$z$"
        self.preview.hover(self.first, 20, 50)
        self.wait_for(lambda: bool(self.preview._photos))
        self.assertEqual(len(self.body().image_names()), 2)
        first, display, last = render.call_args_list
        pixels = self.body().winfo_fpixels("11p")
        self.assertAlmostEqual(first.kwargs["scale"] * 9.96264, pixels, places=3)
        self.assertEqual(display.kwargs["scale"], 2.0 * self.preview.scale)
        self.assertEqual(last.kwargs["scale"], first.kwargs["scale"])
        self.assertIn("$z$", self.body().get("1.0", "end-1c"))
        self.assertLess(self.preview._photos[1].width(), self.body().winfo_width())
        self.preview.hide()
        self.first.text = "途中の数式 $x"
        self.preview.hover(self.first, 20, 50)
        self.wait_for(lambda: self.preview._box is not None)
        self.assertEqual(self.body().get("1.0", "end-1c"), self.first.text)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_late_math_cannot_replace_another_comment(self, render):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(*args, **kwargs):
            started.set()
            release.wait(2)
            return Image.new("RGB", (50, 20))

        render.side_effect = slow
        self.first.text = "$x$ と $y$"
        self.preview.hover(self.first, 10, 20)
        self.wait_for(started.is_set)
        self.preview.hover(self.second, 30, 60)
        self.wait_for(lambda: self.preview._box is not None)
        release.set()
        self.wait_for(lambda: not self.preview.previews.thread.is_alive())
        self.assertEqual(self.body().get("1.0", "end-1c"), self.second.text)
        self.assertEqual(render.call_count, 1)

    def open_editor(self, editor=None, *, selection=None, existing=None, draft=None):
        editor = editor or CommentEditor(self.root, 1)
        editor.open(0, existing, selection, "yellow", Mock(), Mock(), draft=draft)
        dialog = editor._active
        dialog.attributes("-alpha", 0)
        self.root.update()

        def all_children(parent):
            for child in parent.winfo_children():
                yield child
                yield from all_children(child)

        contents = list(all_children(dialog))
        source, output = [w for w in contents if isinstance(w, tk.Text)]
        actions = {w["text"]: w for w in contents if w.winfo_class() == "TButton"}
        self.addCleanup(lambda: actions["キャンセル"].invoke() if editor._active is dialog else None)
        return editor, source, output, actions

    def test_typography_in_editor_list_and_hover(self):
        text = r"\textbf{重要}\textsc{Abc}\emph{注意}"
        self.first.text = text
        self.app._on_hover(self.event(100, 138))
        self.wait_for(lambda: self.preview._box is not None)
        def check(widget):
            self.assertEqual(widget.get("1.0", "end-1c"), "重要ABC注意")
            self.assertIn("rp_body_up_1_0", widget.tag_names("1.0"))
            self.assertIn("rp_body_sc_0_1", widget.tag_names("1.3"))
        check(self.body())
        self.preview.hide()
        self.app._show_comment_window()
        listing = self.app.comment_list
        listing.window.attributes("-alpha", 0)
        listing._show_pin(self.first)
        check(listing.body)
        self.assertNotIn("textbf", str(listing.tree.item(self.first.id, "values")))
        listing.window.withdraw()
        editor, source, output, _ = self.open_editor(existing=self.first)
        self.wait_for(lambda: output.get("1.0", "end-1c") == "重要ABC注意")
        check(output)
        self.assertEqual(editor.read_input()[0], text)

    def test_legacy_style_switch_and_source_unchanged(self):
        self.first.text, self.first.formatted = r"\textbf{旧版}", False
        editor, source, output, buttons = self.open_editor(existing=self.first)
        self.wait_for(lambda: output.get("1.0", "end-1c") == self.first.text)
        switch = next(w for w in output.master.winfo_children() if w.winfo_class() == "TCheckbutton")
        switch.invoke()
        self.wait_for(lambda: output.get("1.0", "end-1c") == "旧版")
        self.assertTrue(editor.formatted)
        switch.invoke()
        self.wait_for(lambda: output.get("1.0", "end-1c") == self.first.text)
        self.assertFalse(editor.formatted)
        self.assertEqual(source.get("1.0", "end-1c"), self.first.text)
        buttons["キャンセル"].invoke()
        self.assertFalse(self.first.formatted)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_style_markup_preserves_source_click_indices(self, render):
        render.return_value = Image.new("RGB", (40, 22))
        editor, source, output, buttons = self.open_editor()
        src = r"😀 \textbf{注意 $x$ と \textit{次の $x$}}"
        source.insert("1.0", src)
        buttons["再表示"].invoke()
        self.wait_for(lambda: len(output.image_names()) == 2)
        positions = [i for _, _, i in output.dump("1.0", "end", image=True)]
        point = self.point_at_image(output, positions[-1])
        output.event_generate("<Button-1>", **point)
        self.root.update()
        self.assertEqual(source.get("sel.first", "sel.last"), "$x$")
        self.assertEqual(source.get("1.0", "sel.first"), src.rsplit("$x$", 1)[0])

    def test_editor_and_preview_wrap_japanese_past_unit_space(self):
        editor, source, output, _ = self.open_editor()
        # Make the first space the only word boundary on a long logical line.
        # Compare display lines rather than assuming a particular font or DPI.
        prefix = "規格は-5 "
        text = prefix + "dB以降の減衰について" * 30 + "\n手動の改行"
        source.insert("1.0", text)
        self.wait_for(lambda: output.get("1.0", "end-1c") == text)
        for width in (620, 900):
            editor._active.geometry(f"{width}x700")
            self.root.update()
            for pane in (source, output):
                with self.subTest(width=width, pane=str(pane)):
                    following = pane.index("1.0 +1 display lines")
                    self.assertTrue(pane.compare(following, ">", f"1.{len(prefix)}"))
                    self.assertTrue(pane.compare(following, "<", "1.end"))
                    self.assertEqual(pane.get("1.0", "end-1c"), text)
                    self.assertEqual(pane.get("2.0", "2.end"), "手動の改行")
        self.assertEqual(editor.read_input()[0], text)

    @staticmethod
    def wrap_picker(source):
        return next(child for frame in source.master.winfo_children()
                    for child in frame.winfo_children() if isinstance(child, ttk.Combobox))

    def test_wrap_picker_precedes_original_or_align_and_fits_the_minimum_width(self):
        for pin in (self.first, self.second):
            editor, source, _, buttons = self.open_editor(existing=pin)
            dialog = editor._active
            dialog.geometry("560x570")
            self.root.update()
            wrap = self.wrap_picker(source)
            right = buttons.get("原文挿入", buttons["align*挿入"])
            self.assertEqual(wrap["values"], ("文字折り返し", "単語折り返し"))
            self.assertLessEqual(wrap.winfo_rootx() + wrap.winfo_width(), right.winfo_rootx())
            self.assertLess(abs(wrap.winfo_rooty() - right.winfo_rooty()), 14)
            if pin.selection:
                right.event_generate("<Enter>")
                self.root.update()
                hint = next(w for w in editor._active.winfo_children()
                            if isinstance(w, ttk.Label) and "Shift" in w["text"])
                self.assertLessEqual(hint.winfo_rootx() + hint.winfo_width(), wrap.winfo_rootx())
            buttons["キャンセル"].invoke()

    def test_wrap_switch_is_shared_and_lasts_for_this_editor_session(self):
        editor, source, output, actions = self.open_editor()
        wrap = self.wrap_picker(source)
        self.assertEqual(wrap.get(), "文字折り返し")
        text = "English " + "W" * 180 + "\n改行あり"
        source.insert("1.0", text)
        self.wait_for(lambda: output.get("1.0", "end-1c") == text)
        source.mark_set("insert", "1.3")
        source.tag_add("sel", "1.0", "1.7")
        wrap.focus_force()
        self.root.update()
        wrap.current(1)
        wrap.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(wrap.get(), "単語折り返し")
        for pane in (source, output):
            self.assertEqual(pane.index("1.0 +1 display lines"), "1.8")
            self.assertEqual(pane.get("1.0", "end-1c"), text)
        self.assertEqual(source.index("insert"), "1.3")
        self.assertEqual(source.get("sel.first", "sel.last"), "English")
        self.assertIs(self.root.focus_get(), source)
        self.assertFalse(source.edit_modified())
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], "")
        source.edit_redo()
        self.assertEqual(editor.read_input()[0], text)
        actions["キャンセル"].invoke()

        _, source, output, _ = self.open_editor(editor, existing=self.first)
        wrap = self.wrap_picker(source)
        self.assertEqual(wrap.get(), "単語折り返し")
        self.assertEqual([str(p["wrap"]) for p in (source, output)], ["word"] * 2)
        wrap.current(0)
        wrap.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual([str(p["wrap"]) for p in (source, output)], ["char"] * 2)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_wrap_switch_keeps_the_rendered_formula_and_source_link(self, render):
        render.return_value = Image.new("RGB", (42, 19))
        editor, source, output, buttons = self.open_editor()
        wrap = self.wrap_picker(source)
        before = "条件は-5 dB以降の傾きを確認し、" + "測定結果" * 9
        text = before + "$T_{20}$ を示します。"
        source.insert("1.0", text)
        buttons["再表示"].invoke()
        self.wait_for(lambda: bool(output.image_names()))
        image, = output.image_names()
        for mode in (1, 0):
            wrap.current(mode)
            wrap.event_generate("<<ComboboxSelected>>")
            self.root.update()
            self.assertEqual(output.image_names(), (image,))
            output.see(image)
            self.root.update()
            output.event_generate("<Button-1>", **self.point_at_image(output, image))
            self.assertEqual(source.get("1.0", "sel.first"), before)
            self.assertEqual(source.get("sel.first", "sel.last"), "$T_{20}$")
            self.assertEqual(editor.read_input()[0], text)
        render.assert_called_once()

    def test_insert_original_at_cursor_keeps_full_range_and_undo_boundary(self):
        original = "このことから，提案手法の有効性が予想される．" * 2 + "\nFig. 2.3　結果 😀"
        selection = TextSelection(original, self.first.selection.rects)
        editor, source, output, buttons = self.open_editor(selection=selection)
        source.insert("1.0", "案「」です。")
        source.mark_set("insert", "1.2")
        buttons["原文挿入"].focus_force()
        buttons["原文挿入"].invoke()
        expected = "案「" + original.replace("\n", "") + "」です。"
        self.assertEqual(editor.read_input(), (expected, "yellow"))
        self.assertEqual(source.get("insert", "end-1c"), "」です。")
        self.wait_for(lambda: output.get("1.0", "end-1c") == expected)
        self.assertIs(self.root.focus_get(), source)
        source.insert("insert", "追記")
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], expected)
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], "案「」です。")
        source.edit_redo()
        self.assertEqual(editor.read_input()[0], expected)
        self.assertEqual(selection.text, original)

    def test_shift_click_preserves_lines_once_and_next_click_joins(self):
        self.first.selection.text = "原文は\nproposed\nmethod"
        self.first.selection.rects.append((80, 160, 165, 175))
        editor, source, output, buttons = self.open_editor(existing=self.first)
        button = buttons["原文挿入"]
        button.focus_force()
        self.root.update()
        source.tag_add("sel", "1.0", "end-1c")
        button.event_generate("<Enter>", x=5, y=5)
        for kind in ("ButtonPress", "ButtonRelease"):
            button.event_generate(f"<Shift-{kind}-1>", x=5, y=5)
        self.wait_for(lambda: output.get("1.0", "end-1c") == self.first.selection.text)
        self.assertEqual(editor.read_input()[0], self.first.selection.text)
        self.assertFalse(button.instate(("pressed",)))
        self.assertIs(self.root.focus_get(), source)
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], self.first.text)
        source.mark_set("insert", "end-1c")
        for kind in ("ButtonPress", "ButtonRelease"):
            button.event_generate(f"<{kind}-1>", x=5, y=5)
        self.assertEqual(editor.read_input()[0], self.first.text + "原文はproposed method")
        self.assertEqual(self.first.selection.text, "原文は\nproposed\nmethod")

    def test_original_hover_and_cancelled_shift_drag_are_non_editing(self):
        editor, source, _, buttons = self.open_editor(selection=self.first.selection)
        button = buttons["原文挿入"]
        hint = next(w for w in editor._active.winfo_children()
                    if isinstance(w, ttk.Label) and "Shift" in w["text"])
        source.focus_force()
        button.event_generate("<Enter>", x=5, y=5)
        self.root.update()
        self.assertTrue(hint.winfo_ismapped())
        self.assertIs(self.root.focus_get(), source)
        self.assertLessEqual(hint.winfo_rootx() + hint.winfo_width(), button.winfo_rootx())
        button.event_generate("<Shift-ButtonPress-1>", x=5, y=5)
        button.event_generate("<Leave>", state=0x101)
        button.event_generate("<Shift-ButtonRelease-1>", x=-5, y=-5)
        self.root.update()
        self.assertFalse(hint.winfo_ismapped())
        self.assertEqual(editor.read_input()[0], "")
        button.invoke()
        self.assertEqual(editor.read_input()[0], "対象")

    def test_insert_original_replaces_selected_comment_text_and_cancel_preserves_pin(self):
        editor, source, _, buttons = self.open_editor(existing=self.first)
        source.tag_add("sel", "1.0", "1.2")
        source.mark_set("insert", "1.0")
        buttons["原文挿入"].invoke()
        self.assertEqual(editor.read_input()[0], "対象する")
        self.assertFalse(source.tag_ranges("sel"))
        self.assertEqual(source.index("insert"), "1.2")
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], self.first.text)
        source.edit_redo()
        self.assertEqual(editor.read_input()[0], "対象する")
        buttons["キャンセル"].invoke()
        self.assertEqual(self.first.text, "変更する")
        self.assertEqual(self.first.selection.text, "対\n象")

    def test_original_is_available_for_recovered_ranges_only_and_align_still_works(self):
        for pin in (self.second, None):
            editor, _, _, buttons = self.open_editor(existing=pin)
            self.assertNotIn("原文挿入", buttons)
            buttons["キャンセル"].invoke()
        editor, source, _, buttons = self.open_editor(
            selection=self.first.selection, draft=self.first)
        self.assertEqual(editor.read_input()[0], self.first.text)
        buttons["align*挿入"].invoke()
        buttons["原文挿入"].invoke()
        self.assertEqual(editor.read_input()[0],
                         self.first.text + "\\begin{align*}\n対象\n\\end{align*}")
        self.assertEqual(source.index("insert"), "2.2")

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_editor_keeps_rendered_images_during_ime_commits_until_replacement(self, render):
        editor, source, output, buttons = self.open_editor()
        render.side_effect = lambda *args, **kw: Image.new("RGB", (40, 18))
        source.insert("1.0", r"式 $x_1$ と \begin{align}x &= y\end{align}")
        buttons["再表示"].invoke()
        self.wait_for(lambda: len(output.image_names()) == 2)
        first, display = render.call_args_list
        self.assertAlmostEqual(first.kwargs["scale"] * 9.96264, output.winfo_fpixels("11p"), places=3)
        self.assertEqual(display.kwargs["scale"], first.kwargs["scale"])
        shown = output.get("1.0", "end-1c")
        images = output.image_names()
        for phrase in ("ここで", "変数を", "定義する。"):
            source.insert("end", phrase)
            self.root.update()
            self.assertEqual(output.get("1.0", "end-1c"), shown)
            self.assertEqual(output.image_names(), images)
            for name in images:
                self.assertEqual(output.tk.call("image", "width", name), 40)
        self.wait_for(lambda: "ここで変数を定義する。" in output.get("1.0", "end-1c"))
        self.assertEqual(len(output.image_names()), 2)
        source.insert("end", "$x")
        buttons["再表示"].invoke()
        self.wait_for(lambda: "TeXエラー" in output.get("1.0", "end-1c"))
        self.assertFalse(output.image_names())
        source.delete("1.0", "end")
        buttons["再表示"].invoke()
        self.wait_for(lambda: "コメントを入力すると" in output.get("1.0", "end-1c"))

    def test_preview_scroll_follows_end_but_keeps_top_line_and_clipping_while_reading(self):
        editor, source, output, buttons = self.open_editor()
        text = "\n".join(f"{n}行目　長い添削コメントです。" * 6 for n in range(60))
        source.insert("1.0", text)
        buttons["再表示"].invoke()
        self.wait_for(lambda: output.get("1.0", "end-1c") == text)
        self.assertEqual(output.yview()[0], 0)
        output.yview_moveto(1)
        self.root.update()
        source.insert("end", "\n追加" * 12)
        buttons["再表示"].invoke()
        self.wait_for(lambda: output.get("end-3c", "end-1c") == "追加")
        self.assertEqual(output.yview()[1], 1)

        # Scroll while the new result is pending. Keep the same wrapped line
        # and partial pixel offset even if the document doubles in length.
        source.insert("end", "\n" + text + "末尾")
        buttons["再表示"].invoke()
        output.yview_moveto(.385)
        self.root.update_idletasks()
        top = output.index("@0,0")
        y = output.dlineinfo(top)[1]
        self.wait_for(lambda: output.get("end-3c", "end-1c") == "末尾")
        self.assertEqual(output.index("@0,0"), top)
        self.assertEqual(output.dlineinfo(top)[1], y)
        self.assertLess(output.yview()[1], 1)
        source.delete("1.0", "end")
        source.insert("1.0", "短い指摘")
        buttons["再表示"].invoke()
        self.wait_for(lambda: output.get("1.0", "end-1c") == "短い指摘")
        self.assertEqual(output.yview(), (0.0, 1.0))

    def test_input_fraction_applies_to_next_dialog_and_survives_remap(self):
        editor, source, _, buttons = self.open_editor()
        panes = source.master.master
        self.assertIsInstance(panes, tk.PanedWindow)
        panes.sash_place(0, 0, round(panes.winfo_height() * .69))
        self.root.update()
        buttons["キャンセル"].invoke()
        editor, source, _, buttons = self.open_editor(editor)
        panes = source.master.master
        self.assertAlmostEqual(panes.sash_coord(0)[1] / panes.winfo_height(), .69, delta=.01)
        panes.sash_place(0, 0, round(panes.winfo_height() * .4))
        self.root.update()
        editor._active.withdraw()
        self.root.update()
        editor._active.deiconify()
        self.root.update()
        self.assertAlmostEqual(panes.sash_coord(0)[1] / panes.winfo_height(), .4, delta=.01)
        source.insert("1.0", "指摘")
        buttons["追加"].invoke()
        _, source, _, _ = self.open_editor(editor)
        panes = source.master.master
        self.assertAlmostEqual(panes.sash_coord(0)[1] / panes.winfo_height(), .4, delta=.01)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_editor_display_trims_paper_and_uses_authored_line_breaks(self, render):
        image = Image.new("RGB", (400, 130), "white")
        image.paste("black", (100, 35, 220, 76))
        image.putpixel((225, 79), (254, 254, 254))
        render.return_value = image
        editor, source, output, buttons = self.open_editor()
        block = r"\begin{align*}x &= \begin{bmatrix}1\\2\end{bmatrix}\end{align*}"
        text = block + "\n本文\n" + block + "\n\n段落" + block + block
        source.insert("1.0", text)
        buttons["再表示"].invoke()
        self.wait_for(lambda: len(output.image_names()) == 4)
        self.assertEqual(output.get("1.0", "end-1c"), "\n本文\n\n\n段落\n\n")
        self.assertEqual(editor.read_input()[0], text)
        for index, name in enumerate(sorted(output.image_names(), key=output.index)):
            self.assertEqual(output.index(name), ("1.0", "3.0", "6.0", "7.0")[index])
            self.assertEqual(output.tk.call("image", "height", name), 49)
            self.assertEqual(output.tk.call("image", "width", name), 130)
            self.assertIn("display_math", output.tag_names(name))
        self.assertEqual(preview.render_parts(block, 2.5)[0].image.size, (400, 130))

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_layout_switch_preserves_draft_selection_undo_and_preview(self, render):
        render.return_value = Image.new("RGB", (900, 50), "black")
        editor, source, output, buttons = self.open_editor(selection=self.first.selection)
        editor._active.geometry("1150x660")
        self.root.update()
        panes = source.master.master
        panes.sash_place(0, 0, round(.60 * panes.winfo_height()))
        formula = r"\begin{align*}x&=2\end{align*}"
        text = "一行目\n" + formula
        source.insert("1.0", text)
        buttons["再表示"].invoke()
        self.wait_for(lambda: bool(output.image_names()))
        source.mark_set("insert", "1.1")
        source.tag_add("sel", "1.0", "1.2")
        toggle = buttons["左右に並べる"]
        toggle.invoke()
        self.root.update()
        self.assertEqual(toggle["text"], "上下に並べる")
        self.assertEqual(str(panes["orient"]), "horizontal")
        self.assertEqual(source.winfo_rooty(), output.winfo_rooty())
        self.assertLess(source.winfo_rootx(), output.winfo_rootx())
        panes.sash_place(0, round(.46 * panes.winfo_width()), 0)
        self.root.update()
        toggle.invoke()
        self.root.update()
        self.assertEqual(str(panes["orient"]), "vertical")
        self.assertAlmostEqual(panes.sash_coord(0)[1] / panes.winfo_height(), .60, delta=.01)
        toggle.invoke()
        self.root.update()
        self.assertEqual(editor.read_input(), (text, "yellow"))
        self.assertEqual(source.index("insert"), "1.1")
        self.assertEqual(source.get("sel.first", "sel.last"), "一行")
        self.wait_for(lambda: output.tk.call("image", "width", output.image_names()[0])
                      == output.winfo_width() - 36)
        point = self.point_at_image(output, output.image_names()[0])
        output.event_generate("<Button-1>", **point)
        self.assertEqual(source.get("sel.first", "sel.last"), formula)
        render.assert_called_once()
        source.edit_undo()
        self.assertEqual(editor.read_input()[0], "")
        source.edit_redo()
        self.assertEqual(editor.read_input()[0], text)
        buttons["キャンセル"].invoke()
        _, source, _, buttons = self.open_editor(editor)
        self.assertIn("上下に並べる", buttons)
        panes = source.master.master
        self.assertAlmostEqual(panes.sash_coord(0)[0] / panes.winfo_width(), .46, delta=.01)

    def test_horizontal_minimum_keeps_tools_and_hint_visible(self):
        editor, source, output, buttons = self.open_editor(existing=self.first)
        window = editor._active
        window.geometry("560x520")
        self.root.update()
        buttons["左右に並べる"].invoke()
        self.root.update()
        button = buttons["原文挿入"]
        button.event_generate("<Enter>")
        self.root.update()
        hint = next(w for w in window.winfo_children()
                    if isinstance(w, ttk.Label) and "Shift" in w["text"])
        self.assertTrue(hint.winfo_ismapped())
        self.assertGreaterEqual(hint.winfo_rootx(), window.winfo_rootx())
        for field in (source, output):
            self.assertGreater(field.winfo_width(), 100)
        for name in ("原文挿入", "align*挿入", "再表示"):
            btn = buttons[name]
            self.assertGreaterEqual(btn.winfo_width(), btn.winfo_reqwidth())
            self.assertLessEqual(btn.winfo_rootx() + btn.winfo_width(),
                                 window.winfo_rootx() + window.winfo_width())

    def point_at_image(self, output, index):
        output.see(index)
        self.root.update()
        x, y, w, h = output.bbox(index)
        return dict(x=x + w // 2, y=y + h // 2)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_formula_click_uses_exact_raw_span_and_scrolls_to_duplicate_and_align(self, render):
        editor, source, output, buttons = self.open_editor()
        render.side_effect = [Image.new("RGB", (35, 20)), ValueError("bad"),
                              Image.new("RGB", (35, 20)), Image.new("RGB", (120, 46))]
        formula = r"$\bm{x}_1$"
        align = "\\begin{align*}\nx &= 1, \\\\\ny &= 2.\n\\end{align*}"
        prefix = "前文😀 " + r"\$5 と " + formula + " と $bad$\n" + "長文です。\n" * 35
        text = prefix + formula + " 次の式\n" + align + "\n後文"
        source.insert("1.0", text)
        buttons["再表示"].invoke()
        self.wait_for(lambda: len(output.image_names()) == 3)
        images = [i for _, _, i in output.dump("1.0", "end", image=True)]
        for index, before, tex in [(images[1], prefix, formula),
                                   (images[2], text.split(align)[0], align),
                                   (images[0], text.split(formula)[0], formula)]:
            # The transparent test dialog can start with no active window.
            # Start in the preview so the click must return focus to the input.
            output.focus_force()
            point = self.point_at_image(output, index)
            output.event_generate("<Enter>", **point)
            output.event_generate("<Motion>", state=0, **point)
            self.root.update()
            self.assertEqual(str(output["cursor"]), "hand2")
            output.event_generate("<ButtonPress-1>", **point)
            output.event_generate("<ButtonRelease-1>", **point)
            self.root.update()
            self.assertEqual(source.get("sel.first", "sel.last"), tex)
            self.assertEqual(source.get("1.0", "sel.first"), before)
            self.assertIsNotNone(source.bbox("sel.first"))
            self.assertIs(self.root.focus_get(), source)
            self.assertEqual(editor.read_input()[0], text)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_blank_space_and_stale_preview_never_select_source(self, render):
        editor, source, output, buttons = self.open_editor()
        render.side_effect = lambda *a, **kw: Image.new("RGB", (55, 20))
        source.insert("1.0", "$x$")
        buttons["再表示"].invoke()
        self.wait_for(lambda: bool(output.image_names()))
        point = self.point_at_image(output, output.image_names()[0])
        output.event_generate("<Button-1>", x=point["x"] + 90, y=point["y"])
        self.root.update()
        self.assertFalse(source.tag_ranges("sel"))
        source.insert("1.0", "確定")
        output.event_generate("<Button-1>", **point)
        self.root.update()
        self.assertFalse(source.tag_ranges("sel"))
        output.event_generate("<Button-1>", **point)
        self.assertFalse(source.tag_ranges("sel"))
        self.wait_for(lambda: output.get("1.0", "end-1c") == "確定")
        point = self.point_at_image(output, output.image_names()[0])
        output.event_generate("<Button-1>", **point)
        self.assertEqual(source.get("sel.first", "sel.last"), "$x$")
        self.assertEqual(source.index("sel.first"), "1.2")

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_resize_refits_from_original_without_retypesetting_or_losing_links(self, render):
        render.side_effect = lambda *a, **kw: Image.new("RGB", (900, 36), "black")
        editor, source, out, buttons = self.open_editor()
        window = editor._active
        window.geometry("1050x680")
        self.root.update()
        formula = r"\begin{align*}x &= 12345\end{align*}"
        text = "導入 😀 $x_1$ と\n" + formula + "\n説明"
        source.insert("1.0", text)
        buttons["再表示"].invoke()

        def widths():
            return sorted(out.tk.call("image", "width", img) for img in out.image_names())

        self.wait_for(lambda: widths() == [900, 900])
        for width in (560, 720, 1050):
            window.geometry(f"{width}x680")
            self.root.update()
            fitted = min(900, out.winfo_width() - 36)
            self.wait_for(lambda: widths() == [fitted, fitted])
            for name, expected in zip(sorted(out.image_names(), key=out.index), ("$x_1$", formula)):
                point = self.point_at_image(out, name)
                x, y, w, h = out.bbox(name)
                self.assertGreaterEqual(w, fitted)
                self.assertLessEqual(x + w, out.winfo_width())
                out.event_generate("<Button-1>", x=x + w - 3, y=point["y"])
                self.root.update()
                self.assertEqual(source.get("sel.first", "sel.last"), expected)
            self.assertEqual(editor.read_input()[0], text)
        self.assertEqual(render.call_count, 2)

    @patch("packages.review.preview.pdfworker.run", inline_render)
    @patch("packages.review.preview.texrender.render_formula_image")
    def test_resize_pending_edit_never_restores_an_old_link_or_late_timer(self, render):
        render.return_value = Image.new("RGB", (1200, 25))
        editor, source, out, buttons = self.open_editor()
        source.insert("1.0", "$x$")
        buttons["再表示"].invoke()
        self.wait_for(lambda: bool(out.image_names()))
        editor._active.geometry("560x640")
        self.root.update()
        source.insert("1.0", "前置き")
        self.root.update()
        until = time.monotonic() + .13
        self.wait_for(lambda: time.monotonic() > until)
        name, = out.image_names()
        out.event_generate("<Button-1>", **self.point_at_image(out, name))
        self.assertFalse(source.tag_ranges("sel"))
        self.assertEqual(editor.read_input()[0], "前置き$x$")
        buttons["再表示"].invoke()
        self.wait_for(lambda: bool(out.image_names()) and "前置き" in out.get("1.0", "end"))
        editor._active.geometry("900x640")
        self.root.update()
        buttons["キャンセル"].invoke()
        until = time.monotonic() + .13
        self.wait_for(lambda: time.monotonic() > until)
        self.assertFalse(self.errors)
        self.assertEqual(render.call_count, 2)

    def test_inline_baseline_matches_text_in_short_and_tall_lines(self):
        _, _, output, _ = self.open_editor()
        output.configure(state="normal")
        # A single black row stands in for the TeX baseline. Read the row
        # back from the final Tk image, including adjustments during layout.
        for height in (10, 48):
            with self.subTest(height=height):
                output.delete("1.0", "end")
                image = Image.new("RGB", (12, height), "white")
                image.paste("black", (0, height // 2 + 3, 12, height // 2 + 4))
                parts = [preview.Part(texrender.CommentSegment("text", "1です")),
                         preview.Part(texrender.CommentSegment("inline_math", "$1$"),
                                      image, baseline=3)]
                photos = preview.insert_parts(output, parts, 100)
                self.root.update()
                _, top, _, _, baseline = output.dlineinfo("1.0")
                _, y, _, _ = output.bbox("1.3")
                row = top + baseline - y
                self.assertEqual(output.tk.call(str(photos[0]), "get", 1, row), (0, 0, 0))

    def test_shifted_formula_retains_ink_at_either_edge(self):
        for shift in (-4, 4):
            image = Image.new("RGB", (8, 10), "white")
            image.putpixel((1, 0), (20, 20, 20))
            image.putpixel((2, 9), (30, 30, 30))
            result = preview._shift_inline(image, shift, 0)
            top = (result.height - image.height) // 2 + shift
            self.assertEqual(result.crop((0, top, 8, top + 10)).tobytes(), image.tobytes())

    def test_edits_invalidate_before_debounce_and_only_latest_can_run(self):
        editor, source, output, buttons = self.open_editor()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        seen = []
        original = preview.render_parts

        def delayed(text, scale):
            seen.append(text)
            result = original(text, scale)
            if text == "OLD":
                started.set()
                release.wait(4)  # Deliberately ignore cancellation.
            return result

        def enter(text, refresh=True):
            source.delete("1.0", "end")
            source.insert("1.0", text)
            self.root.update()
            if refresh:
                buttons["再表示"].invoke()
                self.root.update()

        with patch.object(preview, "render_parts", side_effect=delayed):
            enter("FIRST")
            self.wait_for(lambda: output.get("1.0", "end-1c") == "FIRST")
            enter("OLD")
            self.wait_for(started.is_set)
            worker = editor.previews.thread
            for text in ("SKIP1", "SKIP2", "SKIP3"):
                enter(text)
                self.assertIs(editor.previews.thread, worker)
            enter("NEW", refresh=False)
            self.assertEqual(output.get("1.0", "end-1c"), "FIRST")
            release.set()
            self.wait_for(lambda: not worker.is_alive())
            self.assertNotIn("OLD", output.get("1.0", "end-1c"))
            self.wait_for(lambda: output.get("1.0", "end-1c") == "NEW")
            self.assertEqual(seen, ["FIRST", "OLD", "NEW"])

    @patch("packages.review.preview.pdfworker.run", inline_render)
    def test_closing_editor_reaps_compiler_and_cancels_pending_update(self):
        editor, source, output, buttons = self.open_editor()
        command = [sys.executable, "-I", "-c", "import time; time.sleep(20)"]
        started = threading.Event()
        processes = []
        popen = texrender.subprocess.Popen

        def launch(*args, **kwargs):
            child = popen(*args, **kwargs)
            processes.append(child)
            started.set()
            return child

        with TemporaryDirectory() as tmp, patch.object(texrender, "default_cache_dir", return_value=tmp), \
                patch.object(texrender, "_compiler", return_value=(command, None)), \
                patch.object(texrender.subprocess, "Popen", side_effect=launch):
            source.insert("1.0", "OLD $x$ and $y$")
            buttons["再表示"].invoke()
            self.wait_for(started.is_set)
            worker = editor.previews.thread
            source.insert("end", " NEW")
            self.root.update()
            buttons["キャンセル"].invoke()
            self.wait_for(lambda: not worker.is_alive())
            self.assertFalse(output.winfo_exists())
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].poll())
            self.assertIsNone(editor.previews._timer)
            self.assertIsNone(editor.previews._owner)
