"""Global hotkeys via RegisterHotKey, on a thread with its own message loop.

Registered hotkeys are swallowed by Windows, so pressing the start hotkey in
the target app starts typing without the app ever seeing that key.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT = 0x1
MOD_CONTROL = 0x2
MOD_SHIFT = 0x4
MOD_WIN = 0x8
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# Keys that may be a hotkey on their own; anything else needs Ctrl, Alt or Win
# so it can't swallow ordinary typing. F12 is reserved by Windows for debuggers.
SOLO_KEYS = {*range(0x70, 0x7B), *range(0x7C, 0x88), 0x13, 0x91, 0x2D}  # F1-F11, F13-F24, Pause, Scroll Lock, Insert
VK_F12 = 0x7B


def validate(mods: int, vk: int) -> str | None:
    """Why this combination can't be a hotkey, or None if it can."""
    if vk == VK_F12:
        return "F12 is reserved by Windows. Choose another key."
    if not 0 < vk < 0xFF or vk in (0x10, 0x11, 0x12, 0x5B, 0x5C):
        return "Press a key together with any modifiers."
    if vk not in SOLO_KEYS and not mods & (MOD_CONTROL | MOD_ALT | MOD_WIN):
        return "Add Ctrl, Alt or Win so the shortcut doesn't block normal typing."
    return None


class HotkeyListener(threading.Thread):
    """Calls the bound callback (on this thread) when a hotkey is pressed.

    `bindings` is a list of (modifiers, virtual key, callback); `failed` lists
    the indexes Windows refused because another app already owns them.
    """

    def __init__(self, bindings: list[tuple[int, int, Callable[[], None]]]):
        super().__init__(daemon=True, name="hotkeys")
        self._bindings = list(bindings)
        self._tid: int | None = None
        self.failed: list[int] = []
        self.ready = threading.Event()

    def run(self) -> None:
        self._tid = kernel32.GetCurrentThreadId()
        pending = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(pending), None, 0, 0, 0)
        active: dict[int, Callable[[], None]] = {}
        for index, (mods, vk, callback) in enumerate(self._bindings):
            if user32.RegisterHotKey(None, index + 1, mods | MOD_NOREPEAT, vk):
                active[index + 1] = callback
            else:
                self.failed.append(index)
        self.ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in active:
                    active[msg.wParam]()
        finally:
            for hid in active:
                user32.UnregisterHotKey(None, hid)

    def stop(self) -> None:
        """Unregister the hotkeys and end the thread (waits briefly)."""
        if self._tid and self.is_alive():
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self.join(2)
