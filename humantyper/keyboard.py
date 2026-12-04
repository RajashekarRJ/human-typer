"""Real key presses on Windows through the SendInput API.

Every character becomes a key-down / key-up pair with a virtual-key code and
hardware scan code from the target window's keyboard layout, with Shift
pressed and released around it when needed. Characters the layout cannot
produce with a single key (emoji, accented letters behind dead keys or AltGr)
fall back to Unicode key events, which are still delivered as key presses.
"""
from __future__ import annotations

import ctypes
import os
import random
import sys
import time
from ctypes import wintypes
from typing import Callable

if sys.platform != "win32":
    raise ImportError("Human Typer sends key presses through the Windows SendInput API")

user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = wintypes.WPARAM
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0
MAPVK_VK_TO_CHAR = 2
MAPVK_VK_TO_VSC_EX = 4
GA_ROOTOWNER = 3

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CAPITAL = 0x14

INJECTED_TAG = 0x48545950  # "HTYP" in dwExtraInfo marks our own events


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    )


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTUNION))


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.VkKeyScanExW.argtypes = (wintypes.WCHAR, wintypes.HKL)
user32.VkKeyScanExW.restype = ctypes.c_short
user32.MapVirtualKeyExW.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.HKL)
user32.MapVirtualKeyExW.restype = wintypes.UINT
user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
user32.GetKeyboardLayout.restype = wintypes.HKL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.GetKeyState.argtypes = (ctypes.c_int,)
user32.GetKeyState.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short

VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C


def _send(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=INJECTED_TAG)
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def foreground_window() -> tuple[int | None, int, int]:
    """(hwnd, process id, thread id) of the window that has keyboard focus."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, 0, 0
    pid = wintypes.DWORD()
    tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return hwnd, pid.value, tid


def own_window_is_foreground() -> bool:
    return foreground_window()[1] == os.getpid()


def _top_level(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, GA_ROOTOWNER) or hwnd


def _caps_lock_on() -> bool:
    return bool(user32.GetKeyState(VK_CAPITAL) & 1)


class KeyboardSink:
    """Presses keys in whichever window was focused when typing started."""

    def __init__(self, shift_enter: bool = False, target=None,
                 scan_code_window: Callable[[int, int, str], bool] | None = None) -> None:
        self._window_target = target
        self._scan_code_window = scan_code_window
        self._scan_codes = False
        self._target: int | None = None
        self._target_pid: int | None = None
        self._target_tid: int | None = None
        self.target_title = ""
        self._layout = None
        self._shift_down = False
        self._shift_enter = shift_enter  # new lines without sending chat messages
        self._down: set[int] = set()     # plain keys currently held
        self._rng = random.Random()

    def modifiers_held(self) -> bool:
        """True while the user physically holds Ctrl, Alt, Win or Shift.

        Typing then would turn letters into shortcuts, so the session waits.
        """
        keys = [VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN]
        if not self._shift_down:
            keys.append(VK_SHIFT)
        return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in keys)

    def acquire(self) -> bool:
        """Lock on to the focused window. False if there is none or it is ours."""
        hwnd, pid, tid = foreground_window()
        if self._window_target:
            if not self._window_target.valid():
                raise RuntimeError("The selected window closed. Select a target again.")
            if hwnd != self._window_target.hwnd:
                return False
            self._target = hwnd
            self.target_title = self._window_target.title
            if self._scan_code_window:
                self._scan_codes = self._scan_code_window(self._target, pid, self.target_title)
            self._layout = user32.GetKeyboardLayout(tid)
            return True
        if self._target is not None:
            self._validate_captured_target()
        if not hwnd or pid == os.getpid():
            return False
        root = _top_level(hwnd)
        if self._target is not None and root != self._target:
            return False
        if self._target is None:
            self._target = root
            target_pid = wintypes.DWORD()
            self._target_tid = user32.GetWindowThreadProcessId(root, ctypes.byref(target_pid))
            self._target_pid = target_pid.value
            user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(root, title, len(title))
            self.target_title = title.value or "Focused window"
            if self._scan_code_window:
                self._scan_codes = self._scan_code_window(root, target_pid.value, self.target_title)
        self._layout = user32.GetKeyboardLayout(tid)
        return True

    def _validate_captured_target(self) -> None:
        if self._window_target:
            if not self._window_target.valid():
                raise RuntimeError("The selected window closed or changed. Start a new typing session.")
            return
        if self._target is None:
            return
        pid = wintypes.DWORD()
        tid = user32.GetWindowThreadProcessId(self._target, ctypes.byref(pid))
        if not user32.IsWindow(self._target) or (pid.value, tid) != (self._target_pid, self._target_tid):
            raise RuntimeError("The focused target closed or changed. Start a new typing session.")

    def target_state(self) -> str:
        """"ok" if the target has focus, "other" if another window does, or
        "none" during the brief moments Windows reports no focused window."""
        self._validate_captured_target()
        hwnd = foreground_window()[0]
        if not hwnd:
            return "none"
        root = hwnd if self._window_target else _top_level(hwnd)
        return "ok" if root == self._target else "other"

    def press(self, ch: str, hold: float) -> None:
        if ch == "\n":
            self._tap(VK_RETURN, hold, shift=self._shift_enter)
            return
        if ch == "\t":
            self._tap(VK_TAB, hold)
            return
        if len(ch) == 1 and ord(ch) <= 0xFFFF:
            res = user32.VkKeyScanExW(ch, self._layout)
            if res != -1:
                vk, mods = res & 0xFF, (res >> 8) & 0xFF
                dead = user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_CHAR, self._layout) & 0x80000000
                # Ctrl/Alt combos (AltGr) could trigger shortcuts; dead keys
                # would start an accent composition. Use Unicode for those.
                if vk and not mods & 0b110 and not dead:
                    shift = bool(mods & 1)
                    if ch.lower() != ch.upper() and _caps_lock_on():
                        shift = not shift
                    self._tap(vk, hold, shift)
                    return
        self._unicode(ch, hold)

    def backspace(self, hold: float) -> None:
        self._tap(VK_BACK, hold)

    def dedent(self, hold: float) -> None:
        self._tap(VK_TAB, hold, shift=True)

    def plain_key(self, ch: str | None) -> int | None:
        """Virtual key for characters that need no modifier, else None.

        Only these may overlap with the next key; Shift, Enter, Tab, Unicode
        and dead keys are always pressed on their own.
        """
        if ch is None:
            return VK_BACK
        if len(ch) != 1 or ch in "\n\t" or ord(ch) > 0xFFFF:
            return None
        res = user32.VkKeyScanExW(ch, self._layout)
        if res == -1 or (res >> 8) & 0xFF:
            return None
        vk = res & 0xFF
        if not vk or user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_CHAR, self._layout) & 0x80000000:
            return None
        if ch.lower() != ch.upper() and _caps_lock_on():
            return None
        return vk

    def down(self, vk: int) -> None:
        self._key(vk)
        self._down.add(vk)

    def up(self, vk: int) -> None:
        self._key(vk, up=True)
        self._down.discard(vk)

    def release_all(self) -> None:
        for vk in list(self._down):
            self.up(vk)
        if self._shift_down:
            self._key(VK_SHIFT, up=True)

    def _key(self, vk: int, up: bool = False) -> None:
        flags = KEYEVENTF_KEYUP if up else 0
        scan = user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_VSC_EX if self._scan_codes else MAPVK_VK_TO_VSC,
                                      self._layout)
        if self._scan_codes and scan and scan >> 8 in (0, 0xE0):
            flags |= KEYEVENTF_SCANCODE
            if scan >> 8 == 0xE0:
                flags |= KEYEVENTF_EXTENDEDKEY
            _send(scan=scan & 0xFF, flags=flags)
        else:
            _send(vk, scan & 0xFF, flags)
        if vk == VK_SHIFT:
            self._shift_down = not up

    def _tap(self, vk: int, hold: float, shift: bool = False) -> None:
        if shift:
            self._key(VK_SHIFT)
            time.sleep(self._rng.uniform(0.012, 0.035))
        self._key(vk)
        try:
            time.sleep(hold)
        finally:
            self._key(vk, up=True)
            if shift:
                time.sleep(self._rng.uniform(0.006, 0.02))
                self._key(VK_SHIFT, up=True)

    def _unicode(self, ch: str, hold: float) -> None:
        raw = ch.encode("utf-16-le")
        units = [int.from_bytes(raw[j:j + 2], "little") for j in range(0, len(raw), 2)]
        for u in units:
            _send(0, u, KEYEVENTF_UNICODE)
        time.sleep(hold)
        for u in units:
            _send(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
