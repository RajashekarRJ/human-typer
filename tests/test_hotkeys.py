import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from humantyper import profiles
from humantyper.hotkeys import LLKHF_UP, MOD_ALT, MOD_CONTROL, MOD_SHIFT, HotkeyListener, KeyboardEvent, validate
from humantyper.keyboard import INJECTED_TAG

F13, F14, F15, F16, F17 = 0x7C, 0x7D, 0x7E, 0x7F, 0x80
ALL = MOD_CONTROL | MOD_ALT | MOD_SHIFT  # unusual combos that nothing else should own


def combo(vk, mods=ALL, label="test"):
    return {"mods": mods, "vk": vk, "label": label}


class ValidateTests(unittest.TestCase):
    def test_rules(self):
        self.assertIsNone(validate(0, 0x78))                      # F9 alone
        self.assertIsNone(validate(0, 0x13))                      # Pause alone
        self.assertIsNone(validate(MOD_CONTROL | MOD_ALT, 0x54))  # Ctrl+Alt+T
        self.assertIsNotNone(validate(0, 0x41))                   # plain A would block typing
        self.assertIsNotNone(validate(MOD_SHIFT, 0x41))           # Shift+A is just a capital A
        self.assertIsNotNone(validate(0, 0x7B))                   # F12 is reserved
        self.assertIsNotNone(validate(MOD_CONTROL, 0x11))         # modifier on its own


class VMwareHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.enabled = Mock(return_value=True)
        self.listener = HotkeyListener([], focus_mode=self.enabled)
        self.listener._console = (10, 20)
        self.callback = Mock()
        self.listener._registered[0, 0x78] = self.callback

    def test_vmware_shortcut_is_consumed_once_per_press(self):
        with patch("humantyper.hotkeys.foreground_window", return_value=(10, 20, 30)):
            self.assertTrue(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            self.assertTrue(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            self.callback.assert_called_once()
            self.assertTrue(self.listener._on_key(KeyboardEvent(vkCode=0x78, flags=LLKHF_UP)))
            self.assertTrue(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            self.assertEqual(self.callback.call_count, 2)

    def test_other_modes_windows_keys_and_own_input_pass_through(self):
        with patch("humantyper.hotkeys.foreground_window", return_value=(11, 22, 33)) as foreground:
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            foreground.return_value = (10, 20, 30)
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0x41)))
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0x78, dwExtraInfo=INJECTED_TAG)))
            self.enabled.return_value = False
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
        self.callback.assert_not_called()

    def test_modifiers_must_match_the_registered_shortcut(self):
        with patch("humantyper.hotkeys.foreground_window", return_value=(10, 20, 30)):
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0xA3)))
            self.assertFalse(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            self.callback.assert_not_called()
            self.listener._registered[MOD_CONTROL, 0x78] = self.callback
            self.assertTrue(self.listener._on_key(KeyboardEvent(vkCode=0x78)))
            self.callback.assert_called_once()

    def test_renewal_moves_the_hook_ahead_of_new_grabs_and_releases_it_on_exit(self):
        self.listener._console = (None, 0)
        with patch("humantyper.hotkeys.foreground_window", return_value=(10, 20, 30)), \
                patch("humantyper.winicons.process_path", return_value=r"C:\VMware\vmware.exe"), \
                patch("humantyper.hotkeys.user32.SetWindowsHookExW", side_effect=[100, 200]) as install, \
                patch("humantyper.hotkeys.user32.UnhookWindowsHookEx") as uninstall:
            self.listener._refresh_console_hook()
            self.listener._refresh_console_hook()
            self.enabled.return_value = False
            self.listener._refresh_console_hook()
        self.assertEqual(install.call_count, 2)
        self.assertEqual(uninstall.call_args_list, [call(100), call(200)])
        self.assertIsNone(self.listener._hook)


class ControllerHotkeyTests(unittest.TestCase):
    def setUp(self):
        self._app_dir = profiles.APP_DIR
        profiles.APP_DIR = Path(tempfile.mkdtemp())
        from humantyper.app import Controller
        self.c = Controller()
        self.c.store.settings["hotkey_toggle"] = combo(F15, label="Ctrl+Alt+Shift+F15")
        self.c.store.settings["hotkey_stop"] = combo(F16, label="Ctrl+Alt+Shift+F16")
        self.c.store.settings["hotkey_visibility"] = combo(F17, label="Ctrl+Alt+Shift+F17")
        self.assertEqual(self.c.start_hotkeys(), [])

    def tearDown(self):
        if self.c.hotkeys:
            self.c.hotkeys.stop()
        profiles.APP_DIR = self._app_dir

    def test_change_saves_and_registers(self):
        r = self.c.set_hotkey("hotkey_toggle", combo(F13, label="Ctrl+Alt+Shift+F13"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.c.store.settings["hotkey_toggle"]["vk"], F13)
        self.assertEqual(self.c.hotkeys_failed, [])
        self.assertIn("Ctrl+Alt+Shift+F13", self.c.ready_detail())
        saved = profiles.ProfileStore(profiles.APP_DIR / "profiles.json")
        self.assertEqual(saved.settings["hotkey_toggle"]["vk"], F13)

    def test_rejects_invalid_and_duplicate(self):
        self.assertFalse(self.c.set_hotkey("hotkey_toggle", combo(0x41, mods=0))["ok"])
        self.assertFalse(self.c.set_hotkey("hotkey_toggle", combo(F16))["ok"])
        self.assertEqual(self.c.store.settings["hotkey_toggle"]["vk"], F15)

    def test_combo_owned_elsewhere_is_refused_and_old_keys_kept(self):
        other = HotkeyListener([(ALL, F14, lambda: None)])
        other.start()
        other.ready.wait(2)
        try:
            r = self.c.set_hotkey("hotkey_toggle", combo(F14))
            self.assertFalse(r["ok"])
            self.assertIn("already used", r["message"])
            self.assertEqual(self.c.store.settings["hotkey_toggle"]["vk"], F15)
            self.assertEqual(self.c.hotkeys_failed, [])  # the old shortcuts are registered again
        finally:
            other.stop()

    def test_suspend_releases_the_keys(self):
        self.c.suspend_hotkeys(True)
        probe = HotkeyListener([(ALL, F15, lambda: None)])
        probe.start()
        probe.ready.wait(2)
        self.assertEqual(probe.failed, [])  # free while suspended
        probe.stop()
        self.c.suspend_hotkeys(False)
        self.assertEqual(self.c.hotkeys_failed, [])


if __name__ == "__main__":
    unittest.main()
