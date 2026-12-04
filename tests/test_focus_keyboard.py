import os
import unittest
from unittest.mock import call, patch
from types import SimpleNamespace
from humantyper.keyboard import KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE, MAPVK_VK_TO_CHAR, KeyboardSink, VK_SHIFT
from humantyper.targeting import is_anydesk_window


class FocusKeyboardTests(unittest.TestCase):
    def test_anydesk_question_mark_sends_shift_and_slash_scan_codes(self):
        slash = 0xBF

        def map_key(vk, mode, _layout):
            if mode == MAPVK_VK_TO_CHAR:
                return ord("/")
            return {VK_SHIFT: 0x2A, slash: 0x35}[vk]

        target = SimpleNamespace(hwnd=100, title="Remote session", valid=lambda: True)
        target_pid = os.getpid() + 10
        with patch('humantyper.keyboard.foreground_window', return_value=(100, target_pid, 8)), \
                patch('humantyper.keyboard._top_level', return_value=100), \
                patch('humantyper.targeting.process_path', return_value=r"C:\Apps\AnyDesk_v6.0.6.exe"), \
                patch('humantyper.keyboard.user32.GetKeyboardLayout', return_value=1), \
                patch('humantyper.keyboard.user32.VkKeyScanExW', return_value=0x100 | slash), \
                patch('humantyper.keyboard.user32.MapVirtualKeyExW', side_effect=map_key), \
                patch('humantyper.keyboard.time.sleep'), patch('humantyper.keyboard._send') as send:
            sink = KeyboardSink(target=target, scan_code_window=is_anydesk_window)
            self.assertTrue(sink.acquire())
            sink.press("?", 0)
        self.assertEqual(send.call_args_list, [
            call(scan=0x2A, flags=KEYEVENTF_SCANCODE),
            call(scan=0x35, flags=KEYEVENTF_SCANCODE),
            call(scan=0x35, flags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP),
            call(scan=0x2A, flags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP),
        ])

    def test_capture_once_resume_only_original_window_and_reject_reused_handle(self):
        first_pid, second_pid = os.getpid() + 10, os.getpid() + 20
        foreground = [100, first_pid, 8]
        identities = {100: (first_pid, 8), 200: (second_pid, 9)}
        def identity(hwnd, pointer):
            pid, tid = identities.get(hwnd, (0, 0))
            pointer._obj.value = pid
            return tid
        def title(hwnd, buffer, count):
            buffer.value = 'Captured destination'
            return len(buffer.value)
        with patch('humantyper.keyboard.foreground_window', side_effect=lambda: tuple(foreground)), \
             patch('humantyper.keyboard._top_level', side_effect=lambda hwnd: hwnd), \
             patch('humantyper.keyboard.user32.GetWindowThreadProcessId', side_effect=identity), \
             patch('humantyper.keyboard.user32.IsWindow', return_value=True), \
             patch('humantyper.keyboard.user32.GetWindowTextW', side_effect=title), \
             patch('humantyper.keyboard.user32.GetKeyboardLayout', return_value=1):
            sink = KeyboardSink()
            self.assertTrue(sink.acquire())
            self.assertEqual(sink._target, 100)
            self.assertEqual(sink.target_title, 'Captured destination')
            foreground[:] = [200, second_pid, 9]
            self.assertEqual(sink.target_state(), 'other')
            self.assertFalse(sink.acquire())
            self.assertEqual(sink._target, 100)
            foreground[:] = [100, first_pid, 8]
            self.assertTrue(sink.acquire())
            identities[100] = (second_pid, 10)
            with self.assertRaisesRegex(RuntimeError, 'closed or changed'):
                sink.target_state()
            with self.assertRaises(RuntimeError):
                sink.acquire()

    def test_focus_mode_does_not_capture_human_typer_itself(self):
        with patch('humantyper.keyboard.foreground_window', return_value=(100, os.getpid(), 1)):
            sink = KeyboardSink()
            self.assertFalse(sink.acquire())
            self.assertIsNone(sink._target)

    def test_selected_chromium_target_never_captures_an_unrelated_window(self):
        valid = [True]
        target = SimpleNamespace(hwnd=100, title="Discord", valid=lambda: valid[0])
        # Even a different window with the same root owner must be rejected.
        with patch('humantyper.keyboard.foreground_window', return_value=(200, os.getpid()+1, 8)), \
                patch('humantyper.keyboard._top_level', return_value=100):
            sink = KeyboardSink(target=target)
            self.assertFalse(sink.acquire())
            self.assertIsNone(sink._target)
            with patch('humantyper.keyboard.foreground_window', return_value=(100, os.getpid()+1, 8)), \
                    patch('humantyper.keyboard.user32.GetKeyboardLayout', return_value=1):
                self.assertTrue(sink.acquire())
                self.assertEqual(sink.target_title, 'Discord')
            self.assertEqual(sink.target_state(), 'other')
            valid[0] = False
            with self.assertRaisesRegex(RuntimeError, 'closed or changed'):
                sink.target_state()
