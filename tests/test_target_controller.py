import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from humantyper.app import Api, Controller
from humantyper.targeting import (
    ANYDESK_BACKGROUND_ISSUE, VMWARE_BACKGROUND_ISSUE, BackgroundInputUnavailable, is_anydesk_window,
)
from humantyper.engine import Profile
from humantyper import profiles


class TargetControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = patch.object(profiles, "APP_DIR", Path(self.tmp.name))
        self.directory.start()
        self.c = Controller()
        self.jump = patch("humantyper.app.is_jump_desktop", return_value=False)
        self.jump.start()
        self.chromium = patch("humantyper.app.is_chromium", return_value=False)
        self.chromium.start()
        self.telegram = patch("humantyper.app.is_telegram", return_value=False)
        self.telegram.start()
        self.ldplayer = patch("humantyper.app.ldplayer_console", return_value=None)
        self.ldplayer.start()
        self.target = Mock(hwnd=123, title="Selected editor", token="123:456:789")
        self.target.valid.return_value = True
        self.target.background_issue.return_value = None
        self.target.describe.return_value = {"id": self.target.token, "label": "Selected editor"}

    def tearDown(self):
        self.jump.stop()
        self.chromium.stop()
        self.telegram.stop()
        self.ldplayer.stop()
        self.directory.stop()
        self.tmp.cleanup()

    def test_background_start_requires_explicit_target(self):
        with patch("humantyper.app.KeyboardSink") as foreground, patch("humantyper.app.BackgroundSink") as background:
            result = self.c.start("abc", Profile().to_dict())
        self.assertFalse(result["ok"])
        foreground.assert_not_called()
        background.assert_not_called()

    def test_selection_is_explicit_and_locked_during_session(self):
        with patch("humantyper.app.list_targets", return_value=[self.target]):
            self.assertTrue(self.c.select_target(self.target.token)["ok"])
            self.c.session = Mock()
            self.assertFalse(self.c.select_target("")["ok"])
            self.assertIs(self.c.target, self.target)

    def test_background_never_constructs_foreground_sink(self):
        self.c.target = self.target
        with patch("humantyper.app.KeyboardSink") as foreground, \
                patch("humantyper.app.BackgroundSink") as background, \
                patch("humantyper.app.TypingSession") as session:
            result = self.c.start("abc", Profile(typo_rate=10).to_dict())
        self.assertTrue(result["ok"])
        foreground.assert_not_called()
        self.assertIs(session.call_args.args[2], background.return_value)
        self.assertEqual(session.call_args.args[1].typo_rate, 10)
        self.assertTrue(session.call_args.kwargs["guard_focus"])

    def test_background_failure_does_not_fall_back(self):
        self.c.target = self.target
        with patch("humantyper.app.BackgroundSink", side_effect=RuntimeError("unsupported")), \
                patch("humantyper.app.KeyboardSink") as foreground:
            self.assertFalse(self.c.start("abc", Profile().to_dict())["ok"])
        foreground.assert_not_called()
        self.assertIsNone(self.c.session)

    def test_jump_desktop_starts_with_the_remembered_input_window_in_background(self):
        self.target.describe.return_value = {"id": self.target.token, "jumpDesktop": True}
        with patch("humantyper.app.list_targets", return_value=[self.target]):
            self.assertTrue(self.c.select_target(self.target.token)["ok"])
        recipient = Mock()
        with patch("humantyper.app.is_jump_desktop", return_value=True), \
                patch("humantyper.app.capture_jump_input", side_effect=[recipient, None]), \
                patch("humantyper.app.JumpDesktopBackgroundSink") as jump, \
                patch("humantyper.app.KeyboardSink") as foreground, \
                patch("humantyper.app.TypingSession") as session:
            self.c._remember_jump_input()
            self.assertTrue(self.c.start("Hi?\n")["ok"])
        jump.assert_called_once_with(self.target, recipient, text="Hi?\n")
        foreground.assert_not_called()
        self.assertEqual(self.c.session_mode, "background")
        self.assertIs(session.call_args.args[2], jump.return_value)

    def test_missing_background_input_offers_only_an_explicit_selected_window_focus_run(self):
        self.c.target = self.target
        api = Api(self.c)
        values = Profile().to_dict()
        with patch("humantyper.app.BackgroundSink", side_effect=BackgroundInputUnavailable("No field")), \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            result = api.start("hello", values)
            self.assertFalse(result["ok"])
            self.assertEqual(self.c.status["focusTarget"], self.target.token)
            keyboard.assert_not_called()
            self.assertFalse(api.start_focus_target("stale-token", "hello", values)["ok"])
            keyboard.assert_not_called()

            self.assertTrue(api.start_focus_target(self.target.token, "hello", values)["ok"])
        self.assertIs(keyboard.call_args.kwargs["target"], self.target)
        self.assertTrue(session.call_args.kwargs["guard_focus"])
        self.assertEqual(self.c.session_mode, "foreground")
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")
        self.c._on_session(("state", "waiting", {}))
        self.assertIn("Selected editor", self.c.status["detail"])

    def test_anydesk_background_never_switches_to_foreground_delivery(self):
        self.c.target = self.target
        self.target.background_issue.return_value = ANYDESK_BACKGROUND_ISSUE
        text = "you there?\nhello"
        with patch("humantyper.app.Controller._launch") as launch, \
                patch("humantyper.app.BackgroundSink") as background, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            for via_hotkey in (False, True):
                result = self.c.start(text, via_hotkey=via_hotkey)
                self.assertEqual(result, {"ok": False, "message": ANYDESK_BACKGROUND_ISSUE})
                self.assertNotIn("focusTarget", self.c.status)
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")
        self.assertEqual(self.c.progress, (0, len(text), 0.0, 0))
        self.assertIsNone(self.c.session)
        launch.assert_not_called()
        background.assert_not_called()
        keyboard.assert_not_called()
        session.assert_not_called()

    def test_vmware_background_start_blocked_until_explicit_focus_run(self):
        self.c.target = self.target
        self.target.background_issue.return_value = VMWARE_BACKGROUND_ISSUE
        values = Profile().to_dict()
        api = Api(self.c)
        with patch("humantyper.app.BackgroundSink") as background, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            result = api.start("hello", values)
            self.assertEqual(result, {"ok": False, "message": VMWARE_BACKGROUND_ISSUE,
                                      "focusTarget": self.target.token})
            keyboard.assert_not_called()
            session.assert_not_called()
            self.assertTrue(api.start_focus_target(self.target.token, "hello", values)["ok"])
        background.assert_not_called()
        self.assertIs(keyboard.call_args.kwargs["target"], self.target)
        self.assertTrue(session.call_args.kwargs["guard_focus"])
        self.assertEqual(self.c.session_mode, "foreground")
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")

    def test_focus_mode_detects_anydesk_from_captured_foreground(self):
        self.c.target = self.target
        self.c.store.settings["delivery_mode"] = "foreground"
        with patch("humantyper.app.BackgroundSink") as background, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            self.assertTrue(self.c.start("you there?")["ok"])
        background.assert_not_called()
        self.target.background_issue.assert_not_called()
        keyboard.assert_called_once_with(shift_enter=False, scan_code_window=is_anydesk_window)
        self.assertIs(session.call_args.args[2], keyboard.return_value)
        self.assertTrue(session.call_args.kwargs["guard_focus"])

    def test_chromium_start_stays_in_background(self):
        self.c.target = self.target
        self.c.store.settings["shift_enter"] = True
        with patch("humantyper.app.is_chromium", return_value=True), \
                patch("humantyper.app.ChromiumBackgroundSink") as background, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            result = self.c.start("hello", Profile(typo_rate=2).to_dict())
        self.assertTrue(result["ok"])
        keyboard.assert_not_called()
        background.assert_called_once_with(self.target, text="hello")
        self.assertIs(session.call_args.args[2], background.return_value)
        self.assertEqual(session.call_args.args[1].typo_rate, 2)
        self.assertEqual(self.c.session_mode, "background")
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")

    def test_chromium_preserves_explicit_enter_and_stays_in_background(self):
        self.c.target = self.target
        with patch("humantyper.app.is_chromium", return_value=True), \
                patch("humantyper.app.ChromiumBackgroundSink") as sink, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            result = self.c.start("hello\r\nworld\r\n")
        self.assertTrue(result["ok"])
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")
        self.assertEqual(session.call_args.args[0], "hello\nworld\n")
        self.assertIs(session.call_args.args[2], sink.return_value)
        keyboard.assert_not_called()

    def test_background_can_send_only_enter(self):
        self.c.target = self.target
        with patch("humantyper.app.BackgroundSink"), patch("humantyper.app.TypingSession") as session:
            self.assertFalse(self.c.start(" ")["ok"])
            self.assertTrue(self.c.start("\n")["ok"])
        self.assertEqual(session.call_args.args[0], "\n")

    def test_telegram_uses_its_selected_window_for_background_drafts(self):
        self.c.target = self.target
        with patch("humantyper.app.is_telegram", return_value=True), \
                patch("humantyper.app.TelegramBackgroundSink") as telegram, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            for text in ("hi\tthere", "hi 🎉"):
                self.assertFalse(self.c.start(text)["ok"])
            telegram.assert_not_called()
            self.assertTrue(self.c.start("you there?\n")["ok"])
        telegram.assert_called_once_with(self.target)
        keyboard.assert_not_called()
        self.assertIs(session.call_args.args[2], telegram.return_value)
        self.assertEqual(session.call_args.args[0], "you there?\n")
        self.assertEqual(self.c.store.settings["delivery_mode"], "background")

    def test_focus_mode_ignores_picker_and_always_guards_focus(self):
        self.c.target = self.target
        self.c.store.settings.update(delivery_mode="foreground", pause_on_focus_change=False)
        with patch("humantyper.app.KeyboardSink") as foreground, \
                patch("humantyper.app.TypingSession") as session:
            self.assertTrue(self.c.start("abc", Profile().to_dict())["ok"])
        self.assertNotIn("target", foreground.call_args.kwargs)
        self.assertTrue(session.call_args.kwargs["guard_focus"])

    def test_focus_mode_starts_without_selecting_a_target(self):
        self.c.store.settings["delivery_mode"] = "foreground"
        with patch("humantyper.app.KeyboardSink") as sink, patch("humantyper.app.TypingSession"):
            self.assertTrue(self.c.start("hello", Profile().to_dict())["ok"])
        self.assertNotIn("target", sink.call_args.kwargs)

    def test_focus_mode_ignores_a_stale_background_target(self):
        self.c.store.settings["delivery_mode"] = "foreground"
        self.c.target = self.target
        self.target.valid.return_value = False
        with patch("humantyper.app.KeyboardSink"), patch("humantyper.app.TypingSession"):
            self.assertTrue(self.c.start("hello", Profile().to_dict())["ok"])
        self.target.valid.assert_not_called()

    def test_background_rejects_shift_enter_only_for_multiple_lines(self):
        self.c.target = self.target
        self.c.store.settings["shift_enter"] = True
        self.assertFalse(self.c.start("abc\ndef", Profile().to_dict())["ok"])
        self.assertIsNone(self.c.session)
        with patch("humantyper.app.BackgroundSink"), patch("humantyper.app.TypingSession"):
            self.assertTrue(self.c.start("abc", Profile().to_dict())["ok"])

    def test_ldplayer_single_line_stays_in_background_with_shift_enter_enabled(self):
        self.c.target = self.target
        self.c.store.settings["shift_enter"] = True
        console = Path("ldconsole.exe")
        with patch("humantyper.app.ldplayer_console", return_value=console), \
                patch("humantyper.app.LDPlayerBackgroundSink") as emulator, \
                patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.TypingSession") as session:
            self.assertTrue(self.c.start("hello")["ok"])
        emulator.assert_called_once_with(self.target, console, needs_enter=False)
        keyboard.assert_not_called()
        self.assertIs(session.call_args.args[2], emulator.return_value)
        self.assertEqual(self.c.session_mode, "background")

    def test_code_preserves_indent_and_uses_configured_typos(self):
        self.c.target = self.target
        self.c.store.settings.update(input_mode="code", delivery_mode="foreground", trim_indent=True)
        text = "if x:\n    y\nnext()\n"
        with patch("humantyper.app.KeyboardSink"), patch("humantyper.app.TypingSession") as session:
            self.assertTrue(self.c.start(text, Profile(typo_rate=10).to_dict())["ok"])
        self.assertEqual(session.call_args.args[0], text)
        self.assertEqual(session.call_args.args[1].typo_rate, 10)
        self.assertTrue(session.call_args.kwargs["code_mode"])
        self.assertNotIn("code_auto_indent", session.call_args.kwargs)
        self.assertNotIn("indent_width", session.call_args.kwargs)
        self.assertEqual(len(self.c.offsets), len(text))

    def test_background_code_sends_literal_text_without_real_keys(self):
        self.c.target = self.target
        self.c.store.settings["input_mode"] = "code"
        with patch("humantyper.app.KeyboardSink") as keyboard, \
                patch("humantyper.app.BackgroundSink") as background, \
                patch("humantyper.app.TypingSession") as session:
            result = self.c.start("if x:\n    y", Profile().to_dict())
        self.assertTrue(result["ok"])
        keyboard.assert_not_called()
        self.assertIs(session.call_args.args[2], background.return_value)
        self.assertFalse(session.call_args.kwargs["code_mode"])
        self.assertEqual(session.call_args.args[0], "if x:\n    y")

    def test_preview_rhythm_estimate_and_typing_share_mode_policy(self):
        self.c.target = self.target
        values = Profile(typo_rate=7, notice_delay=4).to_dict()
        for input_mode, delivery, expected in (("code", "foreground", 7),
                                                ("code", "background", 7),
                                                ("text", "background", 7),
                                                ("text", "foreground", 7)):
            self.c.store.settings.update(input_mode=input_mode, delivery_mode=delivery)
            overlap = delivery != "background"
            with patch("humantyper.app.estimate_session_seconds", return_value=2) as estimate:
                self.c.sync("some text", values)
            self.assertEqual(estimate.call_args.args[1].typo_rate, expected)
            self.assertEqual(estimate.call_args.kwargs["overlap"], overlap)
            self.assertEqual(estimate.call_args.kwargs["code_mode"],
                             input_mode == "code" and delivery == "foreground")
            with patch("humantyper.app.rhythm_bars", return_value=[]) as rhythm:
                Api(self.c).rhythm(values)
            self.assertEqual(rhythm.call_args.args[0].typo_rate, expected)
            self.assertEqual(rhythm.call_args.kwargs["overlap"], overlap)
            with patch("humantyper.app.TypingSession") as preview:
                self.c.start_preview("some text", values)
            self.assertEqual(preview.call_args.args[1].typo_rate, expected)
            self.assertEqual(preview.call_args.args[2].overlap, overlap)
            self.c.preview = None
            self.assertEqual(values["typo_rate"], 7)

    def test_immediate_slider_update_is_used_by_hotkey_start(self):
        self.c.target = self.target
        self.c.store.settings.update(input_mode="text", delivery_mode="foreground")
        values = Profile(wpm=200, key_hold=20, typo_rate=1.4).to_dict()
        self.c.doc_text = "hello"
        Api(self.c).update_values(values)
        with patch("humantyper.app.KeyboardSink"), patch("humantyper.app.TypingSession") as session:
            self.assertTrue(self.c.start(via_hotkey=True)["ok"])
        self.assertEqual(session.call_args.args[1].to_dict(), values)
        self.assertEqual(self.c.store.draft, values)

if __name__ == "__main__":
    unittest.main()
