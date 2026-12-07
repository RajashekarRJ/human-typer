"""Global hotkeys on a thread with a dedicated Windows message loop.

Use RegisterHotKey normally. A foreground VMware console can capture input
before Windows dispatches WM_HOTKEY, so Focus mode also handles registered
shortcuts at the low-level hook when that console owns the foreground.
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from .keyboard import INJECTED_TAG, foreground_window
from .winicons import process_path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT = 0x1
MOD_CONTROL = 0x2
MOD_SHIFT = 0x4
MOD_WIN = 0x8
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_TIMER = 0x0113
WH_KEYBOARD_LL = 13
LLKHF_UP = 0x80
VMWARE_CONSOLES = {"vmware.exe", "vmplayer.exe", "vmware-kvm.exe", "vmware-remotemks.exe"}
VMWARE_HOOK_INTERVAL_MS = 250
MODIFIER_KEYS = {
    0xA0: MOD_SHIFT, 0xA1: MOD_SHIFT,
    0xA2: MOD_CONTROL, 0xA3: MOD_CONTROL,
    0xA4: MOD_ALT, 0xA5: MOD_ALT,
    0x5B: MOD_WIN, 0x5C: MOD_WIN,
}


class KeyboardEvent(ctypes.Structure):
    _fields_ = (("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", wintypes.WPARAM))


HookProc = ctypes.WINFUNCTYPE(wintypes.LPARAM, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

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
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HookProc, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HANDLE
user32.UnhookWindowsHookEx.argtypes = (wintypes.HANDLE,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = wintypes.LPARAM
user32.SetTimer.argtypes = (wintypes.HWND, wintypes.WPARAM, wintypes.UINT, ctypes.c_void_p)
user32.SetTimer.restype = wintypes.WPARAM
user32.KillTimer.argtypes = (wintypes.HWND, wintypes.WPARAM)
user32.KillTimer.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short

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

    def __init__(self, bindings: list[tuple[int, int, Callable[[], None]]],
                 *, focus_mode: Callable[[], bool] | None = None):
        super().__init__(daemon=True, name="hotkeys")
        self._bindings = list(bindings)
        self._tid: int | None = None
        self.failed: list[int] = []
        self.ready = threading.Event()
        self._focus_mode = focus_mode
        self._registered: dict[tuple[int, int], Callable[[], None]] = {}
        self._hook: int | None = None
        self._hook_proc = HookProc(self._on_keyboard)
        self._console: tuple[int | None, int] = (None, 0)
        self._modifiers: set[int] = set()
        self._captured: set[int] = set()

    def _on_keyboard(self, code: int, message: int, payload: int) -> int:
        if code == 0 and payload and self._on_key(KeyboardEvent.from_address(payload)):
            return 1
        return user32.CallNextHookEx(None, code, message, payload)

    def _on_key(self, event: KeyboardEvent) -> bool:
        if event.dwExtraInfo == INJECTED_TAG:
            return False
        vk = event.vkCode
        released = bool(event.flags & LLKHF_UP)
        if vk in MODIFIER_KEYS:
            if released:
                self._modifiers.discard(vk)
            else:
                self._modifiers.add(vk)
            return False
        if vk in self._captured:
            if released:
                self._captured.remove(vk)
                return True
            if self._console[0] and foreground_window()[:2] == self._console:
                return True
            self._captured.remove(vk)
            return False
        if released or not self._console[0] or not self._focus_mode or not self._focus_mode():
            return False
        mods = 0
        for key in self._modifiers:
            mods |= MODIFIER_KEYS[key]
        callback = self._registered.get((mods, vk))
        if callback is None or foreground_window()[:2] != self._console:
            return False
        self._captured.add(vk)
        callback()
        # Swallowing this key here also prevents a duplicate WM_HOTKEY.
        return True

    def _refresh_console_hook(self) -> None:
        foreground = (None, 0)
        if self._focus_mode and self._focus_mode():
            hwnd, pid, _ = foreground_window()
            if hwnd and (self._console == (hwnd, pid) or Path(process_path(pid)).name.casefold() in VMWARE_CONSOLES):
                foreground = hwnd, pid
        self._console = foreground
        if foreground[0]:
            # VMware can install its grab hook after focus changes or capture is
            # reacquired. Renew ours at the head of the hook chain while needed.
            hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc, kernel32.GetModuleHandleW(None), 0)
            if hook:
                if self._hook:
                    user32.UnhookWindowsHookEx(self._hook)
                else:
                    self._modifiers = {key for key in MODIFIER_KEYS if user32.GetAsyncKeyState(key) & 0x8000}
                self._hook = hook
        elif self._hook and not self._captured:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def run(self) -> None:
        self._tid = kernel32.GetCurrentThreadId()
        pending = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(pending), None, 0, 0, 0)
        active: dict[int, Callable[[], None]] = {}
        for index, (mods, vk, callback) in enumerate(self._bindings):
            if user32.RegisterHotKey(None, index + 1, mods | MOD_NOREPEAT, vk):
                active[index + 1] = callback
                self._registered[mods, vk] = callback
            else:
                self.failed.append(index)
        timer = user32.SetTimer(None, 0, VMWARE_HOOK_INTERVAL_MS, None) if self._focus_mode and active else 0
        msg = wintypes.MSG()
        try:
            if timer:
                self._refresh_console_hook()
            self.ready.set()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in active:
                    active[msg.wParam]()
                elif timer and msg.message == WM_TIMER and msg.wParam == timer:
                    self._refresh_console_hook()
        finally:
            if timer:
                user32.KillTimer(None, timer)
            if self._hook:
                user32.UnhookWindowsHookEx(self._hook)
            for hid in active:
                user32.UnregisterHotKey(None, hid)

    def stop(self) -> None:
        """Unregister the hotkeys and end the thread (waits briefly)."""
        if self._tid and self.is_alive():
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self.join(2)
