"""Code typing adjusts basic auto-indent without reading caret text."""
from pathlib import Path
import ast
import unittest
from unittest.mock import Mock, patch

from humantyper.engine import Profile
from humantyper.keyboard import KeyboardSink, VK_TAB
from humantyper.runner import TypingSession


class AutoIndentEditor:
    """Emulates the reported editor: Enter repeats indent, Tab uses stops."""
    def __init__(self, width=2):
        self.text = ""
        self.typed = []
        self.operations = []
        self.width = width
        self.indentation = Mock(side_effect=AssertionError("Caret must never be read"))

    def acquire(self):
        return True

    def target_state(self):
        return "ok"

    def press(self, ch, hold):
        self.typed.append(ch)
        self.operations.append((self.text.count("\n"), ch))
        line = self.text.rsplit("\n", 1)[-1]
        self.text += " " * (self.width - len(line) % self.width) if ch == "\t" else ch
        if ch == "\n":
            self.text += line[:len(line) - len(line.lstrip(" "))]

    def dedent(self, hold):
        line = self.text.rsplit("\n", 1)[-1]
        assert line and not line.strip(), "Only dedent an indentation prefix"
        self.operations.append((self.text.count("\n"), "dedent"))
        self.text = self.text[:-((len(line) - 1) % self.width + 1)]

    def backspace(self, hold):
        raise AssertionError("No line deletion in code mode")

    def release_all(self):
        pass


class CodeInputTests(unittest.TestCase):
    def replay(self, text, editor, **options):
        session = TypingSession(text, Profile(typo_rate=0), editor,
                                start_delay=0, code_mode=True, **options)
        with patch.object(session, "_wait_until", return_value=True):
            session.run()
        self.assertEqual(list(session.events.queue)[-1][:2], ("state", "done"))
        editor.indentation.assert_not_called()
        progress = [e[1] for e in session.events.queue if e[0] == "progress"]
        self.assertEqual(progress[-1], len(text))
        self.assertEqual(progress, sorted(progress))
        return session

    def assert_code_equal(self, actual, expected):
        def blank_lines(text):
            return "\n".join(line if line.strip(" \t") else "" for line in text.split("\n"))
        self.assertEqual(blank_lines(actual), blank_lines(expected))

    def test_full_user_sample_does_not_accumulate_indentation(self):
        text = Path(__file__).with_name("fixtures").joinpath("indentation.txt").read_text("utf-8")
        editor = AutoIndentEditor()
        self.replay(text, editor)
        self.assert_code_equal(editor.text, text)
        self.assertEqual(ast.dump(ast.parse(editor.text)), ast.dump(ast.parse(text)))
        self.assertTrue(editor.text.endswith(text.splitlines()[-1]))

    def test_reported_two_column_editor_keeps_four_column_source_indent(self):
        text = "def f():\n    first()\n    second()\n    third()"
        editor = AutoIndentEditor()
        self.replay(text, editor)
        self.assertEqual(editor.text, text)
        self.assertEqual("".join(editor.typed), "def f():\n\t\tfirst()\nsecond()\nthird()")

    def test_nested_blocks_and_dedents_match_source(self):
        text = "if x:\n    if y:\n        one()\n    two()\nend()"
        editor = AutoIndentEditor()
        self.replay(text, editor)
        self.assertEqual(editor.text, text)
        self.assertEqual([(row, op) for row, op in editor.operations if op == "dedent"],
                         [(3, "dedent"), (3, "dedent"), (4, "dedent"), (4, "dedent")])

    def test_blank_lines_only_receive_enter(self):
        editor = AutoIndentEditor()
        text = "if x:\n    first()\n    \n\t\n    second()\n\nend()\n"
        self.replay(text, editor)
        self.assert_code_equal(editor.text, text)
        for row in (2, 3, 5):
            self.assertEqual([op for line, op in editor.operations if line == row], ["\n"])
        self.assertEqual([op for line, op in editor.operations if line == 7], [])

    def test_caret_error_is_never_requested(self):
        editor = AutoIndentEditor()
        editor.indentation = Mock(side_effect=RuntimeError("This editor does not expose its caret text for automatic indentation."))
        text = "def f():\n    one()\n    two()\nend()"
        self.replay(text, editor)
        self.assertEqual(editor.text, text)

    def test_strings_and_body_spaces_remain_unchanged(self):
        text = 'if x:\n        value = "    keep these spaces"  # comment'
        editor = AutoIndentEditor()
        self.replay(text, editor)
        self.assertEqual(editor.text, text)

    def test_partial_indent_and_source_tabs(self):
        for text in ("   one\n     two\n x", "\tx\n\t\ty\nend"):
            editor = AutoIndentEditor()
            self.replay(text, editor)
            self.assertEqual(editor.text, text.expandtabs(4))

    def test_other_tab_stops_when_explicitly_selected(self):
        text = "if x:\n    first()\n        second()\nend()"
        for width in (2, 4, 8):
            editor = AutoIndentEditor(width)
            self.replay(text, editor, code_tab_width=width)
            self.assertEqual(editor.text, text)

    def test_code_uses_configured_mistakes_and_corrects_them(self):
        text = Path(__file__).with_name("fixtures").joinpath("indentation.txt").read_text("utf-8")
        editor = AutoIndentEditor()
        corrections = []
        def backspace(hold):
            self.assertTrue(editor.text)
            self.assertNotEqual(editor.text[-1], "\n")
            corrections.append(hold)
            editor.text = editor.text[:-1]
        editor.backspace = backspace
        session = TypingSession(text, Profile(typo_rate=10, notice_delay=1, key_hold=20),
                                editor, start_delay=0, code_mode=True, seed=9)
        with patch.object(session, "_wait_until", return_value=True):
            session.run()
        self.assertEqual(list(session.events.queue)[-1][:2], ("state", "done"))
        self.assertTrue(corrections)
        self.assert_code_equal(editor.text, text)
        self.assertEqual(ast.dump(ast.parse(editor.text)), ast.dump(ast.parse(text)))
        editor.indentation.assert_not_called()

    def test_normal_text_stream_is_unchanged(self):
        text = "Normal text\n    with spaces\n"
        session = TypingSession(text, Profile(typo_rate=0), AutoIndentEditor(), code_mode=False)
        self.assertEqual("".join(ks.char for ks, action in session._plan()), text)

    def test_real_indent_and_dedent_use_tab(self):
        sink = KeyboardSink()
        sink._tap = Mock()
        sink.press("\t", 0.04)
        sink._tap.assert_called_once_with(VK_TAB, 0.04)
        sink._tap.reset_mock()
        sink.dedent(0.04)
        sink._tap.assert_called_once_with(VK_TAB, 0.04, shift=True)

    def test_focus_loss_pauses_before_more_code(self):
        editor = AutoIndentEditor()
        original = editor.press
        def lose_focus(ch, hold):
            original(ch, hold)
            if ch == "\n":
                editor.target_state = lambda: "other"
        editor.press = lose_focus
        session = TypingSession("top\n    next()", Profile(), editor,
                                start_delay=0, code_mode=True)
        with patch.object(session, "_wait_until", return_value=True):
            session.start()
            try:
                while session.events.get(timeout=2)[:2] != ("state", "paused"):
                    pass
                self.assertEqual("".join(editor.typed), "top\n")
            finally:
                session.stop()
                session.join(2)
