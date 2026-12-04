"""Exercise real Win32 message routing using two private, hidden EDIT windows."""
import ctypes
import os
import tempfile
import time
import unittest
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from humantyper.engine import Profile
from humantyper.app import Controller
from humantyper.remote_draft import DraftReceiver, send_draft
from humantyper.keyboard import MAPVK_VK_TO_VSC_EX, VK_BACK, VK_RETURN, VK_SHIFT
from humantyper.runner import TargetUnavailable, TypingSession
from humantyper.targeting import (
    ANYDESK_BACKGROUND_ISSUE, BackgroundSink, ChromiumBackgroundSink, GUITHREADINFO,
    JumpDesktopBackgroundSink, TelegramBackgroundSink, WindowTarget, capture_jump_input, is_jump_desktop,
    BACKSPACE_KEY_FLAGS, ENTER_KEY_FLAGS, KEYUP_FLAGS, REMOTE_KEY_GAP, REMOTE_SPACE_MIN_HOLD, SHIFT_KEY_FLAGS,
    VK_LSHIFT,
    WA_ACTIVE, WM_ACTIVATE, WM_CHAR, WM_KEYDOWN, WM_KEYUP,
    WM_KILLFOCUS, WM_SETFOCUS, _identity, _is_remote_desktop_session, is_chromium, user32,
)

user32.CreateWindowExW.argtypes = (
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
)
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = (wintypes.HWND,)
user32.DestroyWindow.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.restype = wintypes.LPARAM


def drain():
    msg = wintypes.MSG()
    while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        user32.DispatchMessageW(ctypes.byref(msg))


def text(hwnd):
    buf = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


class BackgroundRoutingTests(unittest.TestCase):
    def setUp(self):
        self.windows = []
        for _ in range(2):
            hwnd = user32.CreateWindowExW(0, "EDIT", "", 0x80000000 | 0x0004 | 0x1000,
                                          0, 0, 300, 200, None, None, None, None)
            self.assertTrue(hwnd)
            self.windows.append(hwnd)
        hwnd = self.windows[0]
        pid, tid = _identity(hwnd)
        self.target = WindowTarget(hwnd, pid, tid, "Private test editor")
        self.sink = BackgroundSink(self.target)

    def tearDown(self):
        for hwnd in self.windows:
            if user32.IsWindow(hwnd):
                user32.DestroyWindow(hwnd)
        drain()

    def test_only_selected_window_receives_unicode_and_newlines(self):
        before = user32.GetForegroundWindow()
        with patch("humantyper.keyboard._send", side_effect=AssertionError("No global input allowed")):
            self.assertTrue(self.sink.acquire())
            for char in "Hello é 🎉\nNext":
                self.sink.press(char, 0)
            drain()
        self.assertEqual(text(self.windows[0]), "Hello é 🎉\r\nNext")
        self.assertEqual(text(self.windows[1]), "")
        self.assertEqual(user32.GetForegroundWindow(), before)

    def test_chromium_is_distinguished_from_native_editors(self):
        self.assertFalse(is_chromium(self.target))
        for class_name in ('Chrome_WidgetWin_1', 'Chrome_WidgetWin_0'):
            with patch('humantyper.targeting._window_text', return_value=class_name):
                self.assertTrue(is_chromium(self.target))

    def test_jump_key_messages_are_queued_only_to_the_captured_window(self):
        root, other = self.windows
        hwnd = user32.CreateWindowExW(0, "EDIT", "", 0x40000000,
                                     0, 0, 200, 100, root, None, None, None)
        self.assertTrue(hwnd)
        self.windows.append(hwnd)
        with patch.object(user32, "GetForegroundWindow", return_value=root), \
                patch.object(WindowTarget, "focused_input", return_value=hwnd):
            recipient = capture_jump_input(self.target)
        before = user32.GetForegroundWindow()
        with patch.object(user32, "IsWindowVisible", return_value=True), \
                patch("humantyper.targeting._remote_desktop_key",
                      side_effect=lambda ch, *_: {"?": (0xBF, 0x350001, True),
                                                  "\n": (VK_RETURN, ENTER_KEY_FLAGS, False),
                                                  "\b": (VK_BACK, BACKSPACE_KEY_FLAGS, False)}[ch]), \
                patch.object(JumpDesktopBackgroundSink, "_shift_state",
                             return_value=nullcontext((before, lambda: None))), \
                patch("humantyper.targeting.time.sleep"), \
                patch("humantyper.keyboard._send", side_effect=AssertionError("No global keyboard input")):
            sink = JumpDesktopBackgroundSink(self.target, recipient, text="?\n")
            sink.press("?", 0)
            sink.backspace(0)
            sink.press("\n", 0)
        expected = [(VK_SHIFT, SHIFT_KEY_FLAGS), (0xBF, 0x350001),
                    (0xBF, 0x350001 | KEYUP_FLAGS), (VK_SHIFT, SHIFT_KEY_FLAGS | KEYUP_FLAGS),
                    (VK_BACK, BACKSPACE_KEY_FLAGS), (VK_BACK, BACKSPACE_KEY_FLAGS | KEYUP_FLAGS),
                    (VK_RETURN, ENTER_KEY_FLAGS), (VK_RETURN, ENTER_KEY_FLAGS | KEYUP_FLAGS)]
        messages = []
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), hwnd, WM_KEYDOWN, WM_KEYUP, 1):
            messages.append((msg.hWnd, msg.message, msg.wParam, msg.lParam & 0xffffffff))
        self.assertEqual(messages, [(hwnd, WM_KEYUP if flags & KEYUP_FLAGS else WM_KEYDOWN, vk, flags)
                                    for vk, flags in expected])
        self.assertFalse(user32.PeekMessageW(ctypes.byref(msg), other, WM_KEYDOWN, WM_KEYUP, 1))
        self.assertFalse(user32.PeekMessageW(ctypes.byref(msg), root, WM_KEYDOWN, WM_KEYUP, 1))
        self.assertEqual(user32.GetForegroundWindow(), before)

    def test_jump_settles_shift_release_before_detaching_and_posting_a_plain_key(self):
        sink = object.__new__(JumpDesktopBackgroundSink)
        sink.recipient = SimpleNamespace(hwnd=10, pid=101, tid=102)
        sink.keys = {"?": (0xBF, 0x350001, True), "a": (0x41, 0x1E0001, False)}
        sink._validate = Mock()
        sink._recipient_valid = Mock(return_value=True)
        state = bytearray(256)
        state[0x14] = 1  # preserve the queue's Caps Lock toggle
        attached = False
        events = []

        def read_state(buffer):
            buffer[:] = state
            return True

        def write_state(buffer):
            state[:] = bytes(buffer)
            return True

        def post(hwnd, message, vk, flags):
            events.append((hwnd, message, vk, state[VK_SHIFT], state[VK_LSHIFT], attached))
            return True

        def attach_input(_worker, _target_tid, value):
            nonlocal attached
            attached = value
            return True

        with patch.object(user32, "GetForegroundWindow", return_value=20), \
                patch("humantyper.targeting._identity", return_value=(201, 202)), \
                patch("humantyper.targeting._queue_state", side_effect=lambda tid: GUITHREADINFO(hwndActive=tid)), \
                patch.object(user32, "PeekMessageW"), \
                patch.object(user32, "AttachThreadInput", side_effect=attach_input) as attach, \
                patch.object(user32, "GetKeyboardState", side_effect=read_state), \
                patch.object(user32, "SetKeyboardState", side_effect=write_state), \
                patch.object(user32, "PostMessageW", side_effect=post), \
                patch("humantyper.targeting.time.sleep") as sleep:
            sink.press("?", 0)
            sink.press("a", 0)
        self.assertEqual(events, [
            (10, WM_KEYDOWN, VK_SHIFT, 0x80, 0x80, True),
            (10, WM_KEYDOWN, 0xBF, 0x80, 0x80, True),
            (10, WM_KEYUP, 0xBF, 0x80, 0x80, True),
            (10, WM_KEYUP, VK_SHIFT, 0, 0, True),
            (10, WM_KEYDOWN, 0x41, 0, 0, False),
            (10, WM_KEYUP, 0x41, 0, 0, False),
        ])
        self.assertEqual(state[VK_SHIFT], 0)
        self.assertEqual(state[VK_LSHIFT], 0)
        self.assertEqual(state[0x14], 1)
        self.assertEqual([call.args[1:] for call in attach.call_args_list], [(102, True), (102, False)])
        self.assertGreaterEqual(sleep.call_args_list[2].args[0], 0.05)
        self.assertGreaterEqual(sleep.call_args_list[3].args[0], 0.05)

    def test_jump_does_not_change_shift_in_the_foreground_queue(self):
        sink = object.__new__(JumpDesktopBackgroundSink)
        sink.recipient = SimpleNamespace(hwnd=10, pid=101, tid=102)
        with patch.object(user32, "GetForegroundWindow", return_value=20), \
                patch("humantyper.targeting._identity", return_value=(201, 202)), \
                patch("humantyper.targeting._queue_state", return_value=GUITHREADINFO(hwndActive=20)), \
                patch.object(user32, "AttachThreadInput") as attach:
            with self.assertRaises(TargetUnavailable), sink._shift_state():
                self.fail("Shift must not be set in a shared queue")
        attach.assert_not_called()

    def test_jump_capture_requires_the_selected_session_to_be_foreground(self):
        hwnd, other = self.windows
        with patch.object(user32, "GetForegroundWindow", return_value=other):
            self.assertIsNone(capture_jump_input(self.target))
        with patch.object(user32, "GetForegroundWindow", return_value=hwnd):
            self.assertEqual(capture_jump_input(self.target).hwnd, hwnd)
        with self.assertRaisesRegex(RuntimeError, "click inside"):
            JumpDesktopBackgroundSink(self.target, None, text="hi")

    def test_jump_detection_recognizes_current_and_legacy_viewers(self):
        for executable in ("JumpClient.exe", "JumpDesktop.exe", "JumpDesktopConnect.exe", ""):
            with self.subTest(executable=executable), patch(
                    "humantyper.targeting.process_path",
                    return_value=rf"C:\Program Files\Phase Five Systems\Jump Desktop\{executable}"):
                self.assertEqual(is_jump_desktop(self.target), executable in ("JumpClient.exe", "JumpDesktop.exe"))

    def test_closed_target_fails_without_redirecting(self):
        user32.DestroyWindow(self.windows[0])
        with self.assertRaisesRegex(RuntimeError, "closed|changed"):
            self.sink.press("x", 0)
        drain()
        self.assertEqual(text(self.windows[1]), "")

    def test_changed_process_identity_fails_closed(self):
        invalid = WindowTarget(self.target.hwnd, os.getpid() + 1, self.target.tid, "Stale")
        with self.assertRaises(RuntimeError):
            BackgroundSink(invalid)

    def test_windows_delivery_failure_never_falls_back_to_global_input(self):
        with patch("humantyper.targeting.user32.SendMessageTimeoutW", return_value=0), \
                patch("humantyper.keyboard._send", side_effect=AssertionError("No fallback")):
            with self.assertRaisesRegex(RuntimeError, "did not accept"):
                self.sink.press("x", 0)
        drain()
        self.assertEqual(text(self.windows[0]), "")
        self.assertEqual(text(self.windows[1]), "")

    def test_enter_follows_the_draft_and_preserves_native_line_breaks(self):
        with patch.object(self.sink, "_send_message", wraps=self.sink._send_message) as send:
            for char in "x\n":
                self.sink.press(char, 0)
        hwnd = self.windows[0]
        self.assertEqual([call.args for call in send.call_args_list], [
            (hwnd, WM_CHAR, ord("x"), 1),
            (hwnd, WM_KEYDOWN, VK_RETURN, ENTER_KEY_FLAGS),
            (hwnd, WM_CHAR, VK_RETURN, ENTER_KEY_FLAGS),
            (hwnd, WM_KEYUP, VK_RETURN, ENTER_KEY_FLAGS | KEYUP_FLAGS),
        ])
        self.assertEqual(text(hwnd), "x\r\n")
        self.assertEqual(text(self.windows[1]), "")

    def test_background_backspace_corrects_only_the_selected_input(self):
        with patch.object(self.sink, "_send_message", wraps=self.sink._send_message) as send:
            self.sink.press("x", 0)
            self.sink.backspace(0)
        drain()
        hwnd = self.windows[0]
        self.assertEqual([call.args for call in send.call_args_list], [
            (hwnd, WM_CHAR, ord("x"), 1),
            (hwnd, WM_CHAR, VK_BACK, 1),
        ])
        self.assertEqual(text(hwnd), "")
        self.assertEqual(text(self.windows[1]), "")

    def test_resume_keeps_the_same_input_window(self):
        self.sink.press("a", 0)
        drain()
        with patch.object(WindowTarget, "input_window", side_effect=AssertionError("Do not retarget")):
            self.assertTrue(self.sink.acquire())
            self.sink.press("b", 0)
        drain()
        self.assertEqual(text(self.windows[0]), "ab")
        self.assertFalse(self.sink.modifiers_held())

    def test_session_uses_background_sink_without_foreground_focus(self):
        profile = Profile(wpm=200, typo_rate=0, key_hold=20)
        session = TypingSession("abc", profile, self.sink, start_delay=0, seed=1)
        session.run()
        drain()
        self.assertEqual(text(self.windows[0]), "abc")
        self.assertEqual(text(self.windows[1]), "")
        events = list(session.events.queue)
        self.assertEqual(events[-1][:2], ("state", "done"))

    def test_remote_draft_types_into_the_armed_editor_without_focus(self):
        before = user32.GetForegroundWindow()
        with tempfile.TemporaryDirectory() as directory, \
                patch("humantyper.profiles.APP_DIR", Path(directory)), \
                patch("humantyper.app.DraftReceiver", side_effect=lambda accept: DraftReceiver(accept, port=0)), \
                patch("humantyper.keyboard._send", side_effect=AssertionError("No global input allowed")):
            controller = Controller()
            controller.target = self.target
            controller.store.settings["start_delay"] = 0
            controller.doc_values = Profile(wpm=200, typo_rate=0, key_hold=20).to_dict()
            result = controller.start_receiving_drafts()
            self.assertTrue(result["ok"], result)
            receiver = controller._draft_receiver
            self.addCleanup(controller.stop_receiving_drafts)
            send_draft(result["code"], "  Hello?\né", port=receiver.port)
            session = controller.session
            self.addCleanup(session.stop)
            deadline = time.monotonic() + 8
            while session.is_alive() and time.monotonic() < deadline:
                drain()
                time.sleep(.005)
            self.assertFalse(session.is_alive())
            self.assertEqual(list(session.events.queue)[-1][:2], ("state", "done"))
        self.assertEqual(text(self.windows[0]), "  Hello?\r\né")
        self.assertEqual(text(self.windows[1]), "")
        self.assertEqual(user32.GetForegroundWindow(), before)

class AnyDeskTargetTests(unittest.TestCase):
    def test_anydesk_detection_supports_portable_clients(self):
        anydesk = WindowTarget(10, 1, 100, "Remote session - AnyDesk")
        notepad = WindowTarget(20, 2, 200, "AnyDesk notes - Notepad")
        for path in (r"C:\Apps\AnyDesk.exe", r"C:\Apps\AnyDesk-Support.exe",
                     r"D:\Software\AnyDesk_v6.0.6.exe", ""):
            with self.subTest(path=path), patch("humantyper.targeting.process_path", return_value=path), \
                    patch("humantyper.targeting._window_text", return_value=""):
                self.assertEqual(anydesk.background_issue(), ANYDESK_BACKGROUND_ISSUE)
        renamed = WindowTarget(30, 3, 300, "Support session")
        with patch("humantyper.targeting.process_path", return_value=r"D:\Software\Support.exe"), \
                patch("humantyper.targeting._window_text", return_value="ad_win#2\n"):
            self.assertEqual(renamed.background_issue(), ANYDESK_BACKGROUND_ISSUE)
        with patch("humantyper.targeting.process_path", return_value=r"C:\Windows\notepad.exe"), \
                patch("humantyper.targeting._window_text", return_value="Notepad"):
            self.assertIsNone(notepad.background_issue())


class TelegramComposerTests(unittest.TestCase):
    def test_background_question_mark_and_enter_route_to_the_composer(self):
        sink = object.__new__(TelegramBackgroundSink)
        sink.target = WindowTarget(10, 1, 100, "Telegram")
        sink.hwnd = sink.target.hwnd
        with patch.object(sink, "_validate"), patch.object(WindowTarget, "valid", return_value=True), \
                patch("humantyper.targeting.user32.GetForegroundWindow", return_value=20), \
                patch("humantyper.targeting._root", side_effect=lambda hwnd: hwnd), \
                patch("humantyper.targeting._identity", return_value=(2, 200)), \
                patch("humantyper.targeting.user32.GetLastActivePopup", return_value=10), \
                patch("humantyper.targeting.user32.IsWindowEnabled", return_value=True), \
                patch.object(sink, "_send_message") as send:
            sink.press("e", 0)
            sink.press("?", 0)
            sink.press("\n", 0)
        self.assertEqual([call.args for call in send.call_args_list],
                         [(10, WM_CHAR, ord("e"), 1), (10, WM_SETFOCUS, 20, 0),
                          (10, WM_CHAR, ord("?"), 1), (10, WM_KILLFOCUS, 20, 0),
                          (10, WM_SETFOCUS, 20, 0),
                          (10, WM_KEYDOWN, VK_RETURN, ENTER_KEY_FLAGS),
                          (10, WM_KEYUP, VK_RETURN, ENTER_KEY_FLAGS | KEYUP_FLAGS),
                          (10, WM_KILLFOCUS, 20, 0)])


class ChromiumIsolationTests(unittest.TestCase):
    def setUp(self):
        self.front = 20
        self.now = 0.0
        target = WindowTarget(10, 1, 10, "Chromium target")
        address = patch("humantyper.targeting._chromium_address", return_value="")
        self.address = address.start()
        self.addCleanup(address.stop)
        patches = [
            patch.object(WindowTarget, "valid", return_value=True),
            patch("humantyper.targeting._window_text", return_value=target.title),
            patch("humantyper.targeting.user32.IsIconic", return_value=False),
            patch("humantyper.targeting.user32.IsWindowVisible", return_value=True),
            patch("humantyper.targeting.user32.GetForegroundWindow", side_effect=lambda: self.front),
            patch("humantyper.targeting._root", side_effect=lambda hwnd: hwnd),
            patch("humantyper.targeting._identity", side_effect=lambda hwnd: (hwnd // 10, hwnd)),
            patch("humantyper.targeting._queue_state", side_effect=lambda tid: GUITHREADINFO(hwndActive=tid, hwndFocus=tid)),
            patch("humantyper.targeting.time.monotonic", side_effect=lambda: self.now),
        ]
        for fixture in patches:
            fixture.start()
            self.addCleanup(fixture.stop)
        self.sink = ChromiumBackgroundSink(target)

    def test_remote_desktop_session_detection_is_limited_to_session_urls(self):
        self.assertTrue(_is_remote_desktop_session("remotedesktop.google.com/access/session/private-test"))
        self.assertTrue(_is_remote_desktop_session("https://remotedesktop.google.com/support/session/private-test"))
        self.assertFalse(_is_remote_desktop_session("remotedesktop.google.com/access"))
        self.assertFalse(_is_remote_desktop_session("https://remotedesktop.google.com.example.test/access/session/test"))

    def test_remote_desktop_receives_shift_and_enter_as_targeted_pairs(self):
        self.address.return_value = "remotedesktop.google.com/access/session/private-test"
        scans = {ord("X"): 0x2D, VK_RETURN: 0x1C, VK_BACK: 0x0E}
        with patch.object(user32, "GetKeyboardLayout", return_value=1), \
                patch.object(user32, "VkKeyScanExW", return_value=0x100 | ord("X")), \
                patch.object(user32, "MapVirtualKeyExW", side_effect=lambda vk, mode, _: scans[vk] if mode == MAPVK_VK_TO_VSC_EX else 0):
            sink = ChromiumBackgroundSink(self.sink.target, text="X\n")
        shift_state = []
        with patch.object(sink, "_send_message") as send, \
                patch.object(user32, "PeekMessageW"), \
                patch.object(user32, "AttachThreadInput", return_value=True) as attach, \
                patch.object(user32, "GetKeyboardState", return_value=True), \
                patch.object(user32, "SetKeyboardState", side_effect=lambda state: shift_state.append(state[VK_SHIFT]) or True):
            with self.assertRaises(TargetUnavailable):
                sink.press("X", 0)
            self.now = 0.3
            with self.assertRaises(TargetUnavailable):
                sink.press("X", 0)
            self.now = 0.6
            sink.press("X", 0)
            sink.press("\n", 0)
        self.assertEqual([call.args[1:] for call in attach.call_args_list], [(10, True), (10, False)])
        self.assertEqual(shift_state, [0x80, 0, 0])
        self.assertEqual([call.args for call in send.call_args_list], [
            (10, WM_ACTIVATE, WA_ACTIVE, 20),
            (10, WM_KEYDOWN, VK_SHIFT, SHIFT_KEY_FLAGS),
            (10, WM_KEYDOWN, ord("X"), 0x2D0001),
            (10, WM_KEYUP, ord("X"), 0x2D0001 | KEYUP_FLAGS),
            (10, WM_KEYUP, VK_SHIFT, SHIFT_KEY_FLAGS | KEYUP_FLAGS),
            (10, WM_KEYDOWN, VK_RETURN, ENTER_KEY_FLAGS),
            (10, WM_KEYUP, VK_RETURN, ENTER_KEY_FLAGS | KEYUP_FLAGS),
        ])

    def test_remote_shift_detaches_before_dispatch_if_chrome_gets_foreground(self):
        def attach_queue(_worker, _target, attached):
            if attached:
                self.front = 10
            return True

        with patch.object(user32, "PeekMessageW"), \
                patch.object(user32, "AttachThreadInput", side_effect=attach_queue) as attach, \
                patch.object(user32, "SetKeyboardState") as set_state, \
                patch.object(self.sink, "_send_message") as send:
            with self.assertRaises(TargetUnavailable):
                with self.sink._remote_shift(20):
                    self.fail("No keys should be dispatched after the foreground changed")
        self.assertEqual([call.args[1:] for call in attach.call_args_list], [(10, True), (10, False)])
        set_state.assert_not_called()
        send.assert_not_called()

    def test_remote_space_gets_a_longer_hold_and_a_release_gap(self):
        self.sink._remote_keys = {" ": (0x20, 0x390001, False)}
        with patch.object(self.sink, "_send_message") as send, patch("humantyper.targeting.time.sleep") as sleep:
            self.sink._press_remote_key(" ", 0.01, 20)
        self.assertEqual([call.args for call in sleep.call_args_list], [(REMOTE_SPACE_MIN_HOLD,), (REMOTE_KEY_GAP,)])
        self.assertEqual([call.args[1] for call in send.call_args_list], [WM_KEYDOWN, WM_KEYUP])

    def test_switching_unrelated_apps_keeps_chromium_prepared(self):
        with patch.object(self.sink, "_send_message") as send:
            with self.assertRaises(TargetUnavailable):
                self.sink.press("a", 0)
            self.now = 0.3
            with self.assertRaises(TargetUnavailable):
                self.sink.press("a", 0)
            self.now = 0.6
            self.sink.press("a", 0)

            self.front = 30
            with self.assertRaises(TargetUnavailable):
                self.sink.press("b", 0)
            self.now = 0.9
            self.sink.press("b", 0)
        self.assertEqual([call.args for call in send.call_args_list], [
            (10, WM_ACTIVATE, WA_ACTIVE, 20),
            (10, WM_CHAR, ord("a"), 1),
            (10, WM_CHAR, ord("b"), 1),
        ])

    def test_chromium_background_backspace_uses_targeted_key_pair(self):
        with patch.object(self.sink, "_send_message") as send:
            with self.assertRaises(TargetUnavailable):
                self.sink.press("\b", 0)
            self.now = 0.3
            with self.assertRaises(TargetUnavailable):
                self.sink.press("\b", 0)
            self.now = 0.6
            self.sink.press("\b", 0)
        self.assertEqual([call.args for call in send.call_args_list], [
            (10, WM_ACTIVATE, WA_ACTIVE, 20),
            (10, WM_KEYDOWN, VK_BACK, BACKSPACE_KEY_FLAGS),
            (10, WM_KEYUP, VK_BACK, BACKSPACE_KEY_FLAGS | KEYUP_FLAGS),
        ])

    def test_target_becoming_foreground_during_preparation_retries_the_same_stroke(self):
        def activate(_hwnd, message, _value, _param):
            if message == WM_ACTIVATE:
                self.front = 10

        with patch.object(self.sink, "_send_message", side_effect=activate) as send:
            with self.assertRaises(TargetUnavailable):
                self.sink.press("a", 0)
            self.now = 0.3
            with self.assertRaises(TargetUnavailable):
                self.sink.press("a", 0)
            send.assert_called_once_with(10, WM_ACTIVATE, WA_ACTIVE, 20)

            with self.assertRaises(TargetUnavailable):
                self.sink.press("a", 0)
            self.now = 0.6
            self.sink.press("a", 0)
        self.assertEqual([call.args for call in send.call_args_list], [
            (10, WM_ACTIVATE, WA_ACTIVE, 20),
            (10, WM_CHAR, ord("a"), 1),
        ])

    def test_restore_requires_destination_to_receive_focus_once(self):
        sink = object.__new__(ChromiumBackgroundSink)
        sink.target = WindowTarget(10, 1, 100, "Chromium target")
        sink._waiting_for_restore = False
        with patch("humantyper.targeting.user32.IsIconic", return_value=True) as iconic, \
                patch("humantyper.targeting.user32.IsWindowVisible", return_value=True), \
                patch("humantyper.targeting.user32.GetForegroundWindow", return_value=20) as foreground, \
                patch("humantyper.targeting._root", side_effect=lambda hwnd: hwnd), \
                patch.object(sink, "_wait_for_stable_foreground") as stable:
            with self.assertRaisesRegex(TargetUnavailable, "Restore the destination"):
                sink._ensure_window_ready()
            iconic.return_value = False
            with self.assertRaisesRegex(TargetUnavailable, "Click the destination"):
                sink._ensure_window_ready()
            stable.assert_not_called()
            foreground.return_value = 10
            sink._ensure_window_ready()
            stable.assert_called_once_with(10)
            self.assertFalse(sink._waiting_for_restore)

    def test_shared_input_queue_stops_before_sending_any_window_messages(self):
        sink = object.__new__(ChromiumBackgroundSink)
        sink.target = WindowTarget(10, 1, 100, "Chromium target")
        shared = GUITHREADINFO(hwndActive=20, hwndFocus=20)
        with patch.object(sink, "_validate"), patch.object(sink, "_ensure_window_ready"), \
                patch("humantyper.targeting.user32.GetForegroundWindow", return_value=20), \
                patch("humantyper.targeting._root", return_value=20), \
                patch("humantyper.targeting._identity", return_value=(2, 200)), \
                patch("humantyper.targeting._queue_state", return_value=shared), \
                patch.object(sink, "_send_message") as send:
            with self.assertRaisesRegex(RuntimeError, "different app"):
                sink.press("x", 0)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
