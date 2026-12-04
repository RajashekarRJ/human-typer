"""Background text delivery to the Android field in a selected LDPlayer instance."""
from __future__ import annotations

import csv
import subprocess
import time
from pathlib import Path
from uuid import UUID
from xml.etree import ElementTree

from .targeting import BackgroundSink, WindowTarget
from .winicons import process_path


def ldplayer_console(target: WindowTarget) -> Path | None:
    executable = Path(process_path(target.pid))
    if executable.is_absolute() and executable.name.casefold() == "dnplayer.exe":
        return executable.with_name("ldconsole.exe")
    return None


class LDPlayerBackgroundSink(BackgroundSink):
    def __init__(self, target: WindowTarget, console: Path, *, needs_enter: bool = False):
        self.target = target
        self.console = console
        self._validate()
        if not self.console.is_file():
            raise RuntimeError("LDPlayer's command-line tool was not found next to its executable.")
        rows = csv.reader(self._command("list2").splitlines())
        matches = {
            (int(row[0]), int(row[6]) if row[6].isdigit() else 0) for row in rows
            if len(row) >= 7 and row[0].isdigit() and row[2] == str(target.hwnd)
            and row[4] == "1" and row[5] == str(target.pid)
        }
        if len(matches) != 1:
            raise RuntimeError("The selected window did not match a running LDPlayer instance.")
        self.index, self._vm_pid = matches.pop()
        self._enter_command = self._prepare_enter() if needs_enter else None

    def _validate(self) -> None:
        if not self.target.valid():
            raise RuntimeError("The selected LDPlayer window closed or changed. Select it again.")

    def _command(self, *args: str) -> str:
        return self._run(self.console, *args)

    @staticmethod
    def _run(executable: Path, *args: str) -> str:
        try:
            result = subprocess.run(
                [str(executable), *args],
                cwd=executable.parent,
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("LDPlayer did not respond. Check the Android text field before retrying.") from exc
        if result.returncode or result.stderr.strip():
            raise RuntimeError("LDPlayer rejected background input. Check that the instance is running.")
        return result.stdout.decode("utf-8", errors="replace")

    def _prepare_enter(self) -> tuple[Path, tuple[str, ...]]:
        keyboard = self._vm_keyboard()
        if keyboard:
            return keyboard
        adb = ("adb", "--index", str(self.index), "--command")
        message = "LDPlayer could not reach the selected Android instance to send Enter."
        try:
            state = self._command(*adb, "get-state").strip()
        except RuntimeError as exc:
            raise RuntimeError(message) from exc
        # ldconsole can print an ADB error while exiting with code zero.
        if state != "device":
            raise RuntimeError(message)
        return self.console, (*adb, "shell input keyevent KEYCODE_ENTER")

    def _vm_keyboard(self) -> tuple[Path, tuple[str, ...]] | None:
        headless = Path(process_path(self._vm_pid))
        if not headless.is_absolute() or headless.name.casefold() not in {"ld9boxheadless.exe", "vboxheadless.exe"}:
            return None
        manager = headless.with_name("VBoxManage.exe")
        if not manager.is_file():
            return None
        vm_file = self.console.parent / "vms" / f"leidian{self.index}" / "leidian.vbox"
        try:
            config = ElementTree.parse(vm_file).getroot().find("{*}Machine")
            if config is None:
                return None
            machine_id = str(UUID(config.get("uuid", "")))
            running = self._run(manager, "list", "runningvms")
        except (OSError, ValueError, ElementTree.ParseError, RuntimeError):
            return None
        if not any(line.rstrip().casefold().endswith(f"{{{machine_id}}}") for line in running.splitlines()):
            return None
        # Send main Enter make/break to this guest without using the Windows keyboard.
        return manager, ("controlvm", f"{{{machine_id}}}", "keyboardputscancode", "1c", "9c")

    def press(self, ch: str, hold: float) -> None:
        self._validate()
        if ch == "\n":
            if self._enter_command is None:
                self._enter_command = self._prepare_enter()
            executable, args = self._enter_command
            if self._run(executable, *args).strip():
                raise RuntimeError("LDPlayer did not confirm Enter delivery. Check the Android app before retrying.")
        else:
            self._command("action", "--index", str(self.index), "--key", "call.input", "--value", ch)
        time.sleep(hold)
