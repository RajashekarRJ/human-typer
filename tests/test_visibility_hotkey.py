import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from humantyper import profiles
from humantyper.app import Controller,HOTKEY_ACTIONS
from humantyper.hotkeys import HotkeyListener,user32,WM_HOTKEY


class VisibilityShortcutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = patch.object(profiles,'APP_DIR',Path(self.tmp.name))
        self.directory.start()
        self.c = Controller()

    def tearDown(self):
        self.directory.stop()
        self.tmp.cleanup()

    def test_default_and_edited_visibility_shortcut_persist(self):
        self.assertEqual(self.c.key('visibility'),'F8')
        binding = {'mods':3,'vk':0x48,'label':'Ctrl+Alt+H'}
        with patch.object(self.c,'start_hotkeys',return_value=[]) as register:
            self.assertTrue(self.c.set_hotkey('hotkey_visibility',binding)['ok'])
        self.assertEqual(register.call_args.args[0]['hotkey_visibility'],binding)
        loaded = profiles.ProfileStore(self.c.store.path)
        self.assertEqual(loaded.settings['hotkey_visibility'],binding)

    def test_all_three_shortcuts_reject_duplicates(self):
        for action in HOTKEY_ACTIONS:
            for other in HOTKEY_ACTIONS:
                if action == other:
                    continue
                with patch.object(self.c,'start_hotkeys') as register:
                    result = self.c.set_hotkey(action,self.c.store.settings[other])
                self.assertFalse(result['ok'])
                register.assert_not_called()

    def test_conflicting_change_keeps_old_binding(self):
        old = dict(self.c.store.settings['hotkey_visibility'])
        with patch.object(self.c,'start_hotkeys',side_effect=[['used'],[]]) as register:
            result = self.c.set_hotkey('hotkey_visibility',{'mods':3,'vk':0x48,'label':'Ctrl+Alt+H'})
        self.assertFalse(result['ok'])
        self.assertEqual(self.c.store.settings['hotkey_visibility'],old)
        self.assertEqual(register.call_args.args[0]['hotkey_visibility'],old)

    def test_registered_visibility_callback_toggles_window_through_pump(self):
        with patch('humantyper.app.HotkeyListener') as listener:
            listener.return_value.failed=[]
            self.assertEqual(self.c.start_hotkeys(),[])
        bindings=listener.call_args.args[0]
        self.assertEqual(len(bindings),3)
        bindings[2][2]()
        self.c.ready = True
        self.c.window=Mock()
        self.c.tray=Mock()
        self.c.tray.start.return_value=True
        with patch('humantyper.app.time.sleep',side_effect=lambda seconds:setattr(self.c,'running',False)):
            self.c.pump()
        self.c.window.hide.assert_called_once()
        self.assertTrue(self.c._hidden_to_tray)

    def test_hotkey_thread_dispatches_third_binding_and_stops(self):
        fired=threading.Event()
        listener=HotkeyListener([(0,0x78,lambda:None),(0,0x79,lambda:None),(0,0x77,fired.set)])
        with patch.object(user32,'RegisterHotKey',return_value=True), \
             patch.object(user32,'UnregisterHotKey',return_value=True):
            listener.start()
            try:
                self.assertTrue(listener.ready.wait(2))
                self.assertTrue(user32.PostThreadMessageW(listener._tid,WM_HOTKEY,3,0))
                self.assertTrue(fired.wait(2))
            finally:
                listener.stop()
        self.assertFalse(listener.is_alive())
