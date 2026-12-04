import ctypes
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from humantyper import profiles
from humantyper.app import Api, Controller
from humantyper.desktop import (CompletionNotifier, DesktopFeedback, NOTIFYICONDATA,
                                Taskbar, TBPF_INDETERMINATE, TBPF_NORMAL,
                                TBPF_NOPROGRESS, TBPF_PAUSED)
from humantyper.targeting import WindowTarget
from humantyper.winicons import application_icon


class DesktopLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = patch.object(profiles, "APP_DIR", Path(self.tmp.name))
        self.directory.start()
        self.c = Controller()
        self.c.ready = True
        self.c.feedback = Mock()
        self.c.progress = (25, 100, 10.0, 0)
        self.c.offsets = list(range(100))

    def tearDown(self):
        self.directory.stop()
        self.tmp.cleanup()

    def test_progress_and_pause_resume_update_taskbar(self):
        self.c._on_session(("state", "typing", {}))
        self.c._push_progress()
        self.c.feedback.update.assert_called_with("typing", 25, 100)
        self.c._on_session(("state", "paused", {"reason": "user"}))
        self.c.feedback.update.assert_called_with("paused", 25, 100)
        self.c._on_session(("state", "typing", {}))
        self.c.feedback.update.assert_called_with("typing", 25, 100)

    def test_completion_clears_progress_and_notifies(self):
        self.c.session_mode = "foreground"
        self.c._finish("done", {})
        self.c.feedback.update.assert_called_with("idle", 25, 100)
        self.c.feedback.complete.assert_called_once()
        title, message = self.c.feedback.complete.call_args.args
        self.assertEqual(title, "Typing finished")
        self.assertIn("100 characters", message)

    def test_background_completion_reports_delivery_not_insertion(self):
        self.c._finish("done", {})
        title, message = self.c.feedback.complete.call_args.args
        self.assertEqual(title, "Background input sent")
        self.assertIn("Check the selected app for the result", message)

    def test_completion_notification_includes_target_and_timing(self):
        self.c.target = Mock(title="Old picker selection")
        self.c.session = Mock()
        self.c.session.sink.target_title = "Project editor"
        self.c.session_mode = "foreground"
        with patch.object(self.c, "push") as push:
            self.c._finish("done", {})
        message = self.c.feedback.complete.call_args.args[1]
        self.assertIn("Project editor", message)
        self.assertIn("100 characters", message)
        self.assertIn("0:10", message)
        notice = next(call.kwargs for call in push.call_args_list if call.kwargs.get("kind") == "toast")
        self.assertEqual(notice["tone"], "success")
        self.assertEqual(notice["text"], message)

    def test_error_notification_contains_progress_and_actionable_reason(self):
        with patch.object(self.c, "push") as push:
            self.c._finish("error", {"message": "The selected window closed. Select a target again."})
        notice = next(call.kwargs for call in push.call_args_list if call.kwargs.get("kind") == "toast")
        self.assertEqual(notice["tone"], "error")
        self.assertIn("25 of 100", notice["text"])
        self.assertIn("Select a target again", notice["text"])

    def test_stop_error_and_shutdown_do_not_report_completion(self):
        for outcome in ("stopped", "error"):
            self.c._finish(outcome, {"message": "test failure"})
        self.c.running = False
        self.c._finish("done", {})
        self.c.feedback.complete.assert_not_called()

    def test_close_hides_to_tray_without_stopping_typing_or_hotkeys(self):
        self.c.window = Mock()
        self.c.tray = Mock()
        self.c.tray.start.return_value = True
        self.c.session = Mock()
        self.c.hotkeys = Mock()
        with patch.object(self.c, "save") as save:
            self.assertIs(self.c.on_closing(), False)
        self.assertTrue(self.c.running)
        self.assertTrue(self.c._hidden_to_tray)
        self.c.window.hide.assert_called_once()
        self.c.window.destroy.assert_not_called()
        self.c.session.stop.assert_not_called()
        self.c.hotkeys.stop.assert_not_called()
        self.c.feedback.close.assert_not_called()
        self.c.tray.close.assert_not_called()
        save.assert_called_once()

    def test_tray_open_restores_the_hidden_window(self):
        self.c.window = Mock()
        self.c._hidden_to_tray = True
        self.c.tray_actions.put("show")
        self.c._drain_tray()
        self.c.window.restore.assert_called_once()
        self.c.window.show.assert_called_once()
        self.assertFalse(self.c._hidden_to_tray)

    def test_visibility_toggle_hides_and_restores_without_stopping(self):
        self.c.window = Mock()
        self.c.tray = Mock()
        self.c.tray.start.return_value = True
        self.c.session = Mock()
        self.c.toggle_window()
        self.assertTrue(self.c._hidden_to_tray)
        self.c.window.hide.assert_called_once()
        self.c.toggle_window()
        self.assertFalse(self.c._hidden_to_tray)
        self.c.window.restore.assert_called_once()
        self.c.window.show.assert_called_once()
        self.c.session.stop.assert_not_called()

    def test_visibility_shortcut_restores_minimized_app(self):
        self.c.window = Mock()
        self.c.on_minimized()
        self.c.toggle_window()
        self.c.window.show.assert_called_once()
        self.c.window.hide.assert_not_called()
        self.assertFalse(self.c._window_minimized)

    def test_tray_exit_allows_close_and_cleans_up_once(self):
        self.c.window = Mock()
        self.c.tray = Mock()
        self.c.session = Mock()
        preview = self.c.preview = Mock()
        self.c.hotkeys = Mock()
        self.c.tray_actions.put("exit")
        self.c._drain_tray()
        self.c.window.destroy.assert_called_once()
        self.assertTrue(self.c._exit_requested)
        with patch.object(self.c, "save") as save:
            self.assertIs(self.c.on_closing(), True)
            self.c._shutdown()
        self.assertFalse(self.c.running)
        self.c.session.stop.assert_called_once()
        self.c.session.join.assert_called_once_with(2)
        preview.stop.assert_called_once()
        preview.join.assert_called_once_with(2)
        self.c.hotkeys.stop.assert_called_once()
        self.c.feedback.close.assert_called_once()
        self.c.tray.close.assert_called_once()
        save.assert_called_once()

    def test_close_does_not_leave_an_inaccessible_process_when_tray_fails(self):
        self.c.window = Mock()
        self.c.tray = Mock()
        self.c.tray.start.return_value = False
        self.assertIs(self.c.on_closing(), True)
        self.assertFalse(self.c.running)
        self.c.window.hide.assert_not_called()

    def test_close_during_startup_exits_instead_of_hiding(self):
        self.c.ready = False
        self.c.window = Mock()
        self.c.tray = Mock()
        self.assertTrue(self.c.on_closing())
        self.c.window.hide.assert_not_called()

    def test_tray_starts_before_the_page_reports_ready(self):
        self.c.ready = False
        self.c.tray = Mock()
        startup_finished = threading.Event()
        with patch("humantyper.app._style_title_bar"), patch("humantyper.app._own_main_window"):
            self.c.on_shown()
        self.c.tray.start.assert_called_once()
        self.assertFalse(self.c.ready)
        self.assertFalse(startup_finished.is_set())
        Api(self.c, startup_finished).ui_ready()
        self.assertTrue(self.c.ready)
        self.assertTrue(startup_finished.is_set())

    def test_hide_notification_only_appears_once(self):
        self.c.window = Mock()
        self.c.tray = Mock()
        self.c.tray.start.return_value = True
        self.c.on_closing()
        self.c.show_window()
        self.c.on_closing()
        self.c.tray.notify.assert_called_once()


class ShellApiTests(unittest.TestCase):
    def test_taskbar_transitions_and_clamps_values(self):
        taskbar = Taskbar.__new__(Taskbar)
        taskbar._call = Mock(return_value=0)
        for state, expected in (("countdown", TBPF_INDETERMINATE), ("typing", TBPF_NORMAL),
                                ("paused", TBPF_PAUSED), ("idle", TBPF_NOPROGRESS)):
            taskbar._call.reset_mock()
            taskbar.update(123, state, 120, 100)
            self.assertEqual(taskbar._call.call_args_list[0].args[-1], expected)
            if state in ("typing", "paused"):
                self.assertEqual(taskbar._call.call_args_list[1].args[-2:], (100, 100))
            else:
                self.assertEqual(taskbar._call.call_count, 1)

    def test_feedback_worker_owns_resources_and_preserves_completion(self):
        with patch("humantyper.desktop.Taskbar") as taskbar, patch("humantyper.desktop.CompletionNotifier") as notifier:
            feedback = DesktopFeedback()
            feedback.start(123)
            feedback.update("typing", 5, 10)
            feedback.update("typing", 5, 10)
            feedback.update("idle", 10, 10)
            feedback.complete("Finished", "10 characters")
            feedback.close()
            self.assertFalse(feedback.thread.is_alive())
            notifier.return_value.show.assert_called_once_with("Finished", "10 characters")
            notifier.return_value.close.assert_called_once()
            taskbar.return_value.close.assert_called_once()
            self.assertEqual(taskbar.return_value.update.call_count, 3)  # two states and cleanup

    def test_completion_uses_persistent_tray_without_a_second_icon(self):
        notify = Mock()
        with patch("humantyper.desktop.Taskbar"), patch("humantyper.desktop.CompletionNotifier") as duplicate:
            feedback = DesktopFeedback()
            feedback.start(123, notify=notify)
            feedback.complete("Typing finished", "100 characters")
            feedback.close()
        duplicate.assert_not_called()
        notify.assert_called_once_with("Typing finished", "100 characters")

    def test_notification_native_structure_and_payload(self):
        self.assertEqual(ctypes.sizeof(NOTIFYICONDATA), 976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956)
        notifier = CompletionNotifier(123)
        notification_icon = notifier.icon
        calls = []

        def notify(operation, pointer):
            data = pointer._obj
            calls.append((operation, data.uFlags, data.szInfoTitle, data.szInfo))
            return True

        try:
            with patch.object(notifier.shell, "Shell_NotifyIconW", side_effect=notify):
                notifier.show("Typing finished", "Typed 100 characters.")
                notifier.close()
            self.assertEqual([c[0] for c in calls], [0, 1, 2])
            self.assertEqual(calls[1][1:], (0x10, "Typing finished", "Typed 100 characters."))
            self.assertEqual(notifier.data.hBalloonIcon, notification_icon)
            self.assertEqual(notifier.data.dwInfoFlags, 0xA4)
        finally:
            notifier.close()

    def test_native_taskbar_com_initializes_and_releases(self):
        taskbar = Taskbar()
        self.assertTrue(taskbar.ptr)
        taskbar.close()
        self.assertFalse(taskbar.ptr)

    def test_application_icons_are_local_pngs_with_generic_fallback(self):
        self.assertTrue(application_icon(os.getpid()).startswith("data:image/png;base64,iVBOR"))
        self.assertTrue(application_icon(0).startswith("data:image/png;base64,iVBOR"))
        with patch("humantyper.targeting.application_icon", return_value="data:image/png;base64,test"):
            target = WindowTarget(123, 456, 789, "Editor")
            self.assertEqual(target.describe()["icon"], "data:image/png;base64,test")


if __name__ == "__main__":
    unittest.main()
