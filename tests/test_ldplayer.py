import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from humantyper.ldplayer import LDPlayerBackgroundSink
from humantyper.targeting import WindowTarget


class LDPlayerTests(unittest.TestCase):
    def test_console_routes_text_only_to_the_selected_running_instance(self):
        target = WindowTarget(42, 7, 9, "Selected emulator")
        console = Path(r"C:\LDPlayer\ldconsole.exe")
        rows = b"0,Decoy,41,101,1,6,10\n1,Selected,42,102,1,7,11\n2,Stopped,0,0,0,-1,-1"
        with patch.object(WindowTarget, "valid", return_value=True) as valid, \
                patch.object(Path, "is_file", return_value=True), \
                patch("humantyper.ldplayer.process_path", return_value=""), \
                patch("humantyper.ldplayer.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, rows, b""),
                    subprocess.CompletedProcess([], 0, b"", b""),
                    subprocess.CompletedProcess([], 0, b"device\r\n", b""),
                    subprocess.CompletedProcess([], 0, b"", b""),
                ]) as run:
            sink = LDPlayerBackgroundSink(target, console)
            sink.press('"', 0)
            self.assertEqual(run.call_args.args[0],
                             [str(console), "action", "--index", "1", "--key", "call.input", "--value", '"'])
            sink.press("\n", 0)
            self.assertEqual(run.call_args.args[0],
                             [str(console), "adb", "--index", "1", "--command", "shell input keyevent KEYCODE_ENTER"])
            valid.return_value = False
            with self.assertRaisesRegex(RuntimeError, "closed or changed"):
                sink.press("x", 0)
        self.assertEqual(run.call_count, 4)

    def test_enter_uses_the_running_vm_matching_the_selected_guest(self):
        target = WindowTarget(42, 7, 9, "Selected emulator")
        rows = b"0,Decoy,41,101,1,6,10\n1,Selected,42,102,1,7,11\n"
        vm_id = "20160302-aaaa-aaaa-0eee-000000000001"
        running = f'"decoy" {{20160302-aaaa-aaaa-0eee-000000000000}}\n"selected" {{{vm_id}}}\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            console = root / "ldconsole.exe"
            manager = root / "vm" / "VBoxManage.exe"
            manager.parent.mkdir()
            console.touch()
            manager.touch()
            config = root / "vms" / "leidian1" / "leidian.vbox"
            config.parent.mkdir(parents=True)
            config.write_text(f'<VirtualBox xmlns="urn:virtualbox"><Machine uuid="{{{vm_id}}}"/></VirtualBox>',
                              encoding="utf-8")
            with patch.object(WindowTarget, "valid", return_value=True), \
                    patch("humantyper.ldplayer.process_path", return_value=str(manager.with_name("Ld9BoxHeadless.exe"))) as path, \
                    patch("humantyper.ldplayer.subprocess.run", side_effect=[
                        subprocess.CompletedProcess([], 0, rows, b""),
                        subprocess.CompletedProcess([], 0, running.encode(), b""),
                        subprocess.CompletedProcess([], 0, b"", b""),
                    ]) as run:
                sink = LDPlayerBackgroundSink(target, console, needs_enter=True)
                path.assert_called_once_with(11)
                sink.press("\n", 0)
                self.assertEqual([call.args[0] for call in run.call_args_list], [
                    [str(console), "list2"],
                    [str(manager), "list", "runningvms"],
                    [str(manager), "controlvm", f"{{{vm_id}}}", "keyboardputscancode", "1c", "9c"],
                ])

    def test_disconnected_adb_is_reported_before_typing_even_with_success_exit_code(self):
        target = WindowTarget(42, 7, 9, "Selected emulator")
        console = Path(r"C:\LDPlayer\ldconsole.exe")
        with patch.object(WindowTarget, "valid", return_value=True), \
                patch.object(Path, "is_file", return_value=True), \
                patch("humantyper.ldplayer.process_path", return_value=""), \
                patch("humantyper.ldplayer.subprocess.run", side_effect=[
                    subprocess.CompletedProcess([], 0, b"1,Selected,42,102,1,7,11", b""),
                    subprocess.CompletedProcess([], 0, b"adb.exe: device 'emulator-5556' not found", b""),
                ]) as run:
            with self.assertRaisesRegex(RuntimeError, "could not reach the selected Android instance"):
                LDPlayerBackgroundSink(target, console, needs_enter=True)
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            [str(console), "list2"],
            [str(console), "adb", "--index", "1", "--command", "get-state"],
        ])
