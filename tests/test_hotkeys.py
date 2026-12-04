import tempfile
import unittest
from pathlib import Path

from humantyper import profiles
from humantyper.hotkeys import MOD_ALT, MOD_CONTROL, MOD_SHIFT, HotkeyListener, validate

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
