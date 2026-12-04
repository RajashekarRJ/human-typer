"""Explicit window selection and isolated, best-effort background text delivery.

This backend never injects into the shared keyboard input stream. Standard
text controls accept WM_CHAR and applications can handle targeted Enter
messages. Successful dispatch cannot verify the application's response.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .keyboard import MAPVK_VK_TO_CHAR, MAPVK_VK_TO_VSC_EX, VK_BACK, VK_RETURN, VK_SHIFT, VK_TAB, user32
from .runner import TargetUnavailable
from .winicons import application_icon, process_path

GA_ROOT = 2
WM_ACTIVATE = 0x0006
WM_SETFOCUS = 0x0007
WM_KILLFOCUS = 0x0008
WA_INACTIVE = 0
WA_ACTIVE = 1
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
ENTER_KEY_FLAGS = (0x1C << 16) | 1  # main Enter scan code and a repeat count of one
BACKSPACE_KEY_FLAGS = (0x0E << 16) | 1
SHIFT_KEY_FLAGS = (0x2A << 16) | 1  # left Shift
KEYUP_FLAGS = (1 << 30) | (1 << 31)  # previous state and transition bits
SEND_TIMEOUT_FLAGS = 0x0001 | 0x0002 | 0x0020  # BLOCK, ABORTIFHUNG, ERRORONEXIT
FOCUS_SETTLE_SECONDS = 0.20
REMOTE_KEY_MIN_HOLD = 0.045
REMOTE_SPACE_MIN_HOLD = 0.085
REMOTE_KEY_GAP = 0.020
REMOTE_SHIFT_SETTLE = 0.015
JUMP_SHIFT_SETTLE = 0.055
VK_LSHIFT = 0xA0
KEYBOARD_STATE = ctypes.c_ubyte * 256
ANYDESK_BACKGROUND_ISSUE = "For AnyDesk Background mode, start receiving in Human Typer on the remote PC and use an AnyDesk TCP tunnel."
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class BackgroundInputUnavailable(RuntimeError):
    """The window is open but has no supported background input control."""


class GUITHREADINFO(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    )


user32.EnumWindows.argtypes = (ENUMPROC, wintypes.LPARAM)
user32.EnumWindows.restype = wintypes.BOOL
user32.EnumChildWindows.argtypes = (wintypes.HWND, ENUMPROC, wintypes.LPARAM)
user32.EnumChildWindows.restype = wintypes.BOOL
user32.IsWindow.argtypes = (wintypes.HWND,)
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
user32.IsWindowEnabled.restype = wintypes.BOOL
user32.GetLastActivePopup.argtypes = (wintypes.HWND,)
user32.GetLastActivePopup.restype = wintypes.HWND
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindowUnicode.argtypes = (wintypes.HWND,)
user32.IsWindowUnicode.restype = wintypes.BOOL
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetClassNameW.restype = ctypes.c_int
user32.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(GUITHREADINFO))
user32.GetGUIThreadInfo.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
user32.AttachThreadInput.restype = wintypes.BOOL
user32.GetKeyboardState.argtypes = (ctypes.POINTER(ctypes.c_ubyte),)
user32.GetKeyboardState.restype = wintypes.BOOL
user32.SetKeyboardState.argtypes = (ctypes.POINTER(ctypes.c_ubyte),)
user32.SetKeyboardState.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostMessageW.restype = wintypes.BOOL
user32.SendMessageTimeoutW.argtypes = (
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(wintypes.WPARAM),
)
user32.SendMessageTimeoutW.restype = wintypes.LPARAM


def _identity(hwnd: int) -> tuple[int, int]:
    pid = wintypes.DWORD()
    tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, tid


def _root(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def _window_text(hwnd: int, class_name: bool = False) -> str:
    buf = ctypes.create_unicode_buffer(512)
    fn = user32.GetClassNameW if class_name else user32.GetWindowTextW
    fn(hwnd, buf, len(buf))
    return buf.value


def is_chromium(target: "WindowTarget") -> bool:
    return _window_text(target.hwnd, class_name=True).startswith("Chrome_WidgetWin_")


def is_telegram(target: "WindowTarget") -> bool:
    window_class = _window_text(target.hwnd, class_name=True)
    return (window_class.startswith("Qt") and "QWindow" in window_class
            and Path(process_path(target.pid)).name.casefold() == "telegram.exe")


def is_jump_desktop(target: "WindowTarget") -> bool:
    return Path(process_path(target.pid)).name.casefold() in {"jumpclient.exe", "jumpdesktop.exe"}


def is_anydesk_window(hwnd: int, pid: int, title: str) -> bool:
    program = Path(process_path(pid)).stem.casefold()
    if program == "anydesk" or program.startswith(("anydesk-", "anydesk_")):
        return True
    # Portable clients can be renamed, but retain AnyDesk's native window class.
    window_class = _window_text(hwnd, class_name=True).strip().casefold()
    prefix = "ad_win#"
    if window_class.startswith(prefix) and window_class[len(prefix):].isdigit():
        return True
    title = title.strip().casefold()
    return not program and (title == "anydesk" or title.endswith(" - anydesk"))


@dataclass(frozen=True)
class WindowTarget:
    hwnd: int
    pid: int
    tid: int
    title: str

    @property
    def token(self) -> str:
        return f"{self.hwnd}:{self.pid}:{self.tid}"

    def valid(self) -> bool:
        return bool(self.hwnd and user32.IsWindow(self.hwnd)
                    and _identity(self.hwnd) == (self.pid, self.tid))

    def background_issue(self) -> str | None:
        return ANYDESK_BACKGROUND_ISSUE if is_anydesk_window(self.hwnd, self.pid, self.title) else None

    def describe(self) -> dict:
        anydesk = is_anydesk_window(self.hwnd, self.pid, self.title)
        return {"id": self.token, "label": f"{self.title} (PID {self.pid})",
                "icon": application_icon(self.pid), "chromium": is_chromium(self),
                "jumpDesktop": is_jump_desktop(self),
                "anyDesk": anydesk, "backgroundIssue": ANYDESK_BACKGROUND_ISSUE if anydesk else None}

    def focused_input(self) -> int | None:
        info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if user32.GetGUIThreadInfo(self.tid, ctypes.byref(info)) and info.hwndFocus:
            focus = info.hwndFocus
            if _root(focus) == self.hwnd and _identity(focus)[0] == self.pid:
                return focus
        return None

    def input_window(self) -> int:
        if not self.valid():
            raise RuntimeError("The selected window closed. Refresh and select a target again.")
        if focus := self.focused_input():
            return focus
        # A single native text control is unambiguous, even if its app has
        # never been foreground. Do not guess among multiple input fields.
        editors = []

        def check(hwnd, _):
            name = _window_text(hwnd, class_name=True).lower()
            if (name == "edit" or name.startswith("richedit")) and _identity(hwnd)[0] == self.pid:
                editors.append(hwnd)
            return True

        check(self.hwnd, 0)
        user32.EnumChildWindows(self.hwnd, ENUMPROC(check), 0)
        if len(editors) == 1:
            return editors[0]
        raise BackgroundInputUnavailable(
            "No background text field found. Click the field and retry, or use Focus mode for this run."
        )


def list_targets() -> list[WindowTarget]:
    targets = []

    def check(hwnd, _):
        pid, tid = _identity(hwnd)
        if pid and pid != os.getpid() and user32.IsWindowVisible(hwnd):
            title = _window_text(hwnd)
            if title:
                targets.append(WindowTarget(hwnd, pid, tid, title))
        return True

    if not user32.EnumWindows(ENUMPROC(check), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return sorted(targets, key=lambda target: target.title.casefold())


class BackgroundSink:
    """Text messages pinned to one input HWND for the entire session.

    No SendInput, focus activation, keyboard-state changes, or fallback.
    The physical keyboard and modifiers are independent of this sink.
    """

    def __init__(self, target: WindowTarget, *, native_only: bool = False):
        self.target = target
        self.hwnd = target.input_window()
        self.identity = _identity(self.hwnd)
        if not user32.IsWindowUnicode(self.hwnd):
            raise BackgroundInputUnavailable("This text field does not support Background mode.")
        window_class = _window_text(self.hwnd, class_name=True).casefold()
        self._enter_char = window_class == "edit" or window_class.startswith("richedit")
        if native_only and not self._enter_char:
            raise BackgroundInputUnavailable("Select a native text editor such as Notepad before starting Remote typing.")

    def _validate(self) -> None:
        if (not self.target.valid() or not user32.IsWindow(self.hwnd)
                or _identity(self.hwnd) != self.identity or _root(self.hwnd) != self.target.hwnd):
            raise RuntimeError("The selected input window closed or changed. Select it again.")

    def acquire(self) -> bool:
        self._validate()
        return True

    def target_state(self) -> str:
        self._validate()
        return "ok"

    def modifiers_held(self) -> bool:
        return False

    @staticmethod
    def _send_message(hwnd: int, message: int, value: int, param: int) -> None:
        result = wintypes.WPARAM()
        if not user32.SendMessageTimeoutW(hwnd, message, value, param,
                                          SEND_TIMEOUT_FLAGS, 750, ctypes.byref(result)):
            raise RuntimeError("The selected window did not accept background input. Check the target before retrying.")

    def press(self, ch: str, hold: float) -> None:
        if ch == "\n":
            self._press_enter(self.hwnd, hold, send_char=self._enter_char)
            return
        if ch == "\b":
            # Native EDIT/RichEdit controls process Backspace as WM_CHAR when
            # they are not the foreground control.
            self._validate()
            self._send_message(self.hwnd, WM_CHAR, VK_BACK, 1)
            time.sleep(hold)
            return
        raw = ch.encode("utf-16-le")
        for i in range(0, len(raw), 2):
            self._validate()
            unit = int.from_bytes(raw[i:i + 2], "little")
            # Keep preceding text ordered before a synchronous Enter can submit it.
            self._send_message(self.hwnd, WM_CHAR, unit, 1)
        time.sleep(hold)

    def _press_enter(self, hwnd: int, hold: float, *, send_char: bool = False) -> None:
        with self._window_key(hwnd, VK_RETURN, ENTER_KEY_FLAGS):
            if send_char:
                # Synchronous messages skip TranslateMessage. Native edit controls
                # insert the line break in response to WM_CHAR.
                self._validate()
                self._send_message(hwnd, WM_CHAR, VK_RETURN, ENTER_KEY_FLAGS)
            time.sleep(hold)

    def _press_backspace(self, hwnd: int, hold: float) -> None:
        # Backspace is a navigation key, not a printable character. Sending a
        # targeted key pair is accepted by more native and Chromium editors
        # than WM_CHAR(8), without touching the system keyboard state.
        with self._window_key(hwnd, VK_BACK, BACKSPACE_KEY_FLAGS):
            time.sleep(hold)

    @contextmanager
    def _window_key(self, hwnd: int, vk: int, flags: int):
        self._validate()
        self._send_message(hwnd, WM_KEYDOWN, vk, flags)
        try:
            yield
        finally:
            try:
                self._validate()
            except RuntimeError:
                pass  # The target may close on key-down. No system key state needs releasing.
            else:
                self._send_message(hwnd, WM_KEYUP, vk, flags | KEYUP_FLAGS)

    def backspace(self, hold: float) -> None:
        self.press("\b", hold)

    def release_all(self) -> None:
        pass  # no keys are held in the system keyboard state


class TelegramBackgroundSink(BackgroundSink):
    """Qt forwards character messages from its window to its focused widget."""

    def __init__(self, target: WindowTarget):
        self.target = target
        self.hwnd = target.hwnd
        self.identity = (target.pid, target.tid)
        self.title = _window_text(self.hwnd)
        self._validate()
        if not user32.IsWindowUnicode(self.hwnd):
            raise RuntimeError("Telegram background text requires a Unicode window.")

    def _validate(self) -> None:
        super()._validate()
        if _window_text(self.hwnd) != self.title:
            raise RuntimeError("The Telegram window title changed. Check the conversation before starting again.")

    def press(self, ch: str, hold: float) -> None:
        self._validate()
        focus = self._composer_focus() if ch in ("?", "\n") else nullcontext()
        with focus:
            if ch == "\n":
                self._press_enter(self.hwnd, hold)
                return
            if ch == "\b":
                self._press_backspace(self.hwnd, hold)
                return
            self._send_message(self.hwnd, WM_CHAR, ord(ch), 1)
        time.sleep(hold)

    @contextmanager
    def _composer_focus(self):
        foreground = user32.GetForegroundWindow()
        if not foreground:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if _root(foreground) == self.hwnd:
            yield
            return
        if _identity(foreground)[0] == self.target.pid:
            raise TargetUnavailable("Switch to a different app to continue background typing.")
        popup = user32.GetLastActivePopup(self.hwnd)
        if (not user32.IsWindowEnabled(self.hwnd)
                or (popup and popup != self.hwnd and user32.IsWindowVisible(popup))):
            raise TargetUnavailable("Close the Telegram dialog to continue background typing.")
        # Qt needs the composer locally focused to route this input.
        # Notify the selected window without changing Windows keyboard focus.
        self._send_message(self.hwnd, WM_SETFOCUS, foreground, 0)
        try:
            current = user32.GetForegroundWindow()
            if current != foreground:
                raise TargetUnavailable("Waiting for Windows to finish switching apps.")
            self._validate()
            yield
        finally:
            current = user32.GetForegroundWindow()
            if self.target.valid() and (not current or _root(current) != self.hwnd):
                try:
                    self._send_message(self.hwnd, WM_KILLFOCUS, current or 0, 0)
                except RuntimeError:
                    pass  # the selected window can close after receiving the character


def _queue_state(tid: int) -> GUITHREADINFO:
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not tid or not user32.GetGUIThreadInfo(tid, ctypes.byref(info)):
        raise TargetUnavailable("Waiting for Windows to finish switching apps.")
    return info


def _chromium_address(hwnd: int) -> str:
    """Read the browser's own address field, scoped to the selected window."""
    try:
        import clr

        framework = "Framework64" if ctypes.sizeof(ctypes.c_void_p) == 8 else "Framework"
        wpf = Path(os.environ["WINDIR"], "Microsoft.NET", framework, "v4.0.30319", "WPF")
        for assembly in ("UIAutomationTypes", "UIAutomationClient"):
            clr.AddReference(str(wpf / f"{assembly}.dll"))
        from System import IntPtr
        from System.Windows.Automation import (
            AndCondition, AutomationElement, ControlType, PropertyCondition, TreeScope, ValuePattern,
        )

        window = AutomationElement.FromHandle(IntPtr(hwnd))
        condition = AndCondition(
            PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Edit),
            PropertyCondition(AutomationElement.ClassNameProperty, "OmniboxViewViews"),
        )
        address = window.FindFirst(TreeScope.Descendants, condition)
        return str(address.GetCurrentPattern(ValuePattern.Pattern).Current.Value) if address else ""
    except Exception:
        return ""  # Some Chromium windows have no address bar or accessible controls.


def _is_remote_desktop_session(address: str) -> bool:
    try:
        url = urlsplit(address if "://" in address else f"https://{address}")
        return (url.scheme == "https" and url.hostname == "remotedesktop.google.com"
                and url.path.startswith(("/access/session/", "/support/session/")))
    except ValueError:
        return False


def _remote_desktop_key(ch: str, layout, app: str = "Chrome Remote Desktop") -> tuple[int, int, bool]:
    code = {"\n": VK_RETURN, "\t": VK_TAB, "\b": VK_BACK}.get(ch)
    if code is None and ord(ch) <= 0xFFFF:
        code = user32.VkKeyScanExW(ch, layout)
    if code is not None and 0 < code <= 0x1FF:
        vk = code & 0xFF
        scan = user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_VSC_EX, layout)
        dead = user32.MapVirtualKeyExW(vk, MAPVK_VK_TO_CHAR, layout) & 0x80000000
        if vk and scan and scan >> 8 in (0, 0xE0) and not dead:
            flags = 1 | ((scan & 0xFF) << 16)
            if scan >> 8 == 0xE0:
                flags |= 1 << 24
            return vk, flags, bool(code & 0x100)
    raise RuntimeError(f"{app} cannot type {ch!r} with the current keyboard layout in Background mode.")


def capture_jump_input(target: WindowTarget) -> WindowTarget | None:
    """Record the session's native input window while it has real focus."""
    if user32.GetForegroundWindow() != target.hwnd or not target.valid():
        return None
    hwnd = target.focused_input() or target.hwnd
    pid, tid = _identity(hwnd)
    return WindowTarget(hwnd, pid, tid, _window_text(hwnd, class_name=True))


class JumpDesktopBackgroundSink(BackgroundSink):
    """Queue keyboard messages for the selected Jump session's input window."""

    def __init__(self, target: WindowTarget, recipient: WindowTarget | None, *, text: str):
        self.target = target
        self.title = _window_text(target.hwnd)
        self.recipient = recipient
        if not self._recipient_valid():
            raise RuntimeError("Select the Jump Desktop session, click inside the remote text field once, "
                               "then return to Human Typer and press Start.")
        self._validate()
        self.layout = user32.GetKeyboardLayout(recipient.tid)
        self.keys = {char: self._key_for(char) for char in dict.fromkeys(text + "\b")}

    def _recipient_valid(self) -> bool:
        recipient = self.recipient
        return bool(recipient and self.target.valid() and recipient.valid()
                    and recipient.pid == self.target.pid and _root(recipient.hwnd) == self.target.hwnd
                    and _window_text(recipient.hwnd, class_name=True) == recipient.title)

    def _validate(self) -> None:
        if not self._recipient_valid() or _window_text(self.target.hwnd) != self.title:
            raise RuntimeError("The Jump Desktop session or its input window changed. Re-select it before retrying.")
        if (user32.IsIconic(self.target.hwnd) or not user32.IsWindowVisible(self.target.hwnd)
                or not user32.IsWindowEnabled(self.target.hwnd) or not user32.IsWindowEnabled(self.recipient.hwnd)):
            raise RuntimeError("Keep the Jump Desktop session open and unminimized during background typing.")

    def _key_for(self, char: str) -> tuple[int, int, bool]:
        return _remote_desktop_key(char, self.layout, "Jump Desktop")

    def supports_character(self, char: str) -> bool:
        if char not in self.keys:
            try:
                self.keys[char] = self._key_for(char)
            except RuntimeError:
                return False
        return True

    def _post_key(self, message: int, vk: int, flags: int) -> None:
        if not user32.PostMessageW(self.recipient.hwnd, message, vk, flags):
            detail = ctypes.WinError(ctypes.get_last_error())
            raise RuntimeError(f"Windows could not queue a key for Jump Desktop. {detail}")

    @contextmanager
    def _shift_state(self):
        """Keep Shift set in the viewer's input queue while it reads the posted key."""
        foreground = user32.GetForegroundWindow()
        if not foreground:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        pid, tid = _identity(foreground)
        recipient = self.recipient
        if not tid or pid == recipient.pid:
            raise TargetUnavailable("Switch to another local app so Jump Desktop can receive background keys.")
        active_queue = _queue_state(tid)
        jump_queue = _queue_state(recipient.tid)
        if (not active_queue.hwndActive or active_queue.hwndActive == jump_queue.hwndActive
                or (jump_queue.hwndFocus and active_queue.hwndFocus == jump_queue.hwndFocus)):
            raise TargetUnavailable("Waiting for Jump Desktop to have a separate input queue.")

        worker = threading.get_native_id()
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        if user32.GetForegroundWindow() != foreground:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if not user32.AttachThreadInput(worker, recipient.tid, True):
            raise RuntimeError("Windows could not prepare Shift for the Jump Desktop input window.")
        original = KEYBOARD_STATE()
        changed = False

        def restore() -> None:
            nonlocal changed
            if changed:
                if not user32.SetKeyboardState(original):
                    raise RuntimeError("Windows could not restore the Jump Desktop keyboard state.")
                changed = False

        try:
            if user32.GetForegroundWindow() != foreground:
                raise TargetUnavailable("Waiting for Windows to finish switching apps.")
            if not user32.GetKeyboardState(original):
                raise RuntimeError("Windows could not read the Jump Desktop keyboard state.")
            shifted = KEYBOARD_STATE.from_buffer_copy(original)
            shifted[VK_SHIFT] |= 0x80
            shifted[VK_LSHIFT] |= 0x80
            if not user32.SetKeyboardState(shifted):
                raise RuntimeError("Windows could not set Shift in Jump Desktop.")
            changed = True
            yield foreground, restore
        finally:
            try:
                restore()
            finally:
                if not user32.AttachThreadInput(worker, recipient.tid, False):
                    raise RuntimeError("Windows could not detach from the Jump Desktop input window.")

    @contextmanager
    def _queued_key(self, vk: int, flags: int):
        self._validate()
        self._post_key(WM_KEYDOWN, vk, flags)
        try:
            yield
        finally:
            if self._recipient_valid():
                self._post_key(WM_KEYUP, vk, flags | KEYUP_FLAGS)

    def press(self, ch: str, hold: float) -> None:
        vk, flags, shift = self.keys[ch]
        min_hold = REMOTE_SPACE_MIN_HOLD if ch == " " else REMOTE_KEY_MIN_HOLD
        self._validate()
        if shift:
            with self._shift_state() as (foreground, restore):
                self._validate()
                self._post_key(WM_KEYDOWN, VK_SHIFT, SHIFT_KEY_FLAGS)
                try:
                    time.sleep(JUMP_SHIFT_SETTLE)
                    if user32.GetForegroundWindow() != foreground:
                        raise TargetUnavailable("Waiting for Windows to finish switching apps.")
                    with self._queued_key(vk, flags):
                        time.sleep(max(hold, min_hold))
                    # Give the viewer time to process the character key-up with Shift still set.
                    time.sleep(JUMP_SHIFT_SETTLE)
                finally:
                    try:
                        restore()
                    finally:
                        if self._recipient_valid():
                            self._post_key(WM_KEYUP, VK_SHIFT, SHIFT_KEY_FLAGS | KEYUP_FLAGS)
                            # Detaching can reset the queue's key state. Leave time for the
                            # posted release while the viewer still has the restored state.
                            time.sleep(JUMP_SHIFT_SETTLE)
        else:
            with self._queued_key(vk, flags):
                time.sleep(max(hold, min_hold))
        time.sleep(REMOTE_KEY_GAP)


class ChromiumBackgroundSink(BackgroundSink):
    """Send draft characters to the selected Chromium window's input queue."""

    def __init__(self, target: WindowTarget, *, text: str = ""):
        self.target = target
        self.title = _window_text(target.hwnd)
        self._foreground_candidate = None
        self._foreground_since = 0.0
        self._prepared_at: float | None = None
        self._activated = False
        self._validate()
        self._waiting_for_restore = bool(user32.IsIconic(target.hwnd))
        self._remote_keys = None
        if _is_remote_desktop_session(_chromium_address(target.hwnd)):
            layout = user32.GetKeyboardLayout(target.tid)
            self._remote_keys = {ch: _remote_desktop_key(ch, layout) for ch in dict.fromkeys(text + "\b")}

    def _validate(self) -> None:
        if not self.target.valid():
            raise RuntimeError("The selected window closed or changed. Select it again.")
        if _window_text(self.target.hwnd) != self.title:
            raise RuntimeError("The selected window’s title changed. Check the conversation or tab before starting again.")

    def _ensure_window_ready(self) -> None:
        if user32.IsIconic(self.target.hwnd) or not user32.IsWindowVisible(self.target.hwnd):
            self._prepared_at = None
            self._foreground_candidate = None
            self._waiting_for_restore = True
            raise TargetUnavailable("Restore the destination from the taskbar to resume typing.")
        if self._waiting_for_restore:
            # Restoring without activation can leave the Chromium composer
            # ignoring input even after its top-level window becomes visible.
            foreground = user32.GetForegroundWindow()
            if not foreground or _root(foreground) != self.target.hwnd:
                raise TargetUnavailable("Click the destination once to resume typing.")
            self._wait_for_stable_foreground(foreground)
        self._waiting_for_restore = False

    def _wait_for_stable_foreground(self, foreground: int) -> None:
        now = time.monotonic()
        if self._foreground_candidate != foreground:
            self._foreground_candidate = foreground
            self._foreground_since = now
        if now - self._foreground_since < FOCUS_SETTLE_SECONDS:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")

    def _isolated_foreground(self) -> int:
        foreground = user32.GetForegroundWindow()
        if foreground and _root(foreground) == self.target.hwnd:
            self._prepared_at = None
            self._activated = False
            return 0  # the user has already brought the selected target forward
        if not foreground:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        pid, tid = _identity(foreground)
        if not tid:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        current = _queue_state(tid)
        target = _queue_state(self.target.tid)
        if (pid == self.target.pid or not current.hwndActive
                or target.hwndActive == current.hwndActive
                or (target.hwndFocus and target.hwndFocus == current.hwndFocus)):
            self._prepared_at = None
            raise TargetUnavailable("Switch to a different app to continue background typing.")
        return foreground

    @contextmanager
    def _remote_shift(self, foreground: int):
        if not foreground or self._isolated_foreground() != foreground:
            raise TargetUnavailable("Switch to another local app to continue Chrome Remote Desktop typing.")
        worker_tid = threading.get_native_id()
        # A windowless worker still needs a Windows message queue before attaching.
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        if user32.GetForegroundWindow() != foreground:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if not user32.AttachThreadInput(worker_tid, self.target.tid, True):
            raise RuntimeError("Windows could not prepare Shift for the Chrome Remote Desktop window.")
        original = KEYBOARD_STATE()
        saved = False
        try:
            if user32.GetForegroundWindow() != foreground:
                raise TargetUnavailable("Waiting for Windows to finish switching apps.")
            saved = bool(user32.GetKeyboardState(original))
            if not saved:
                raise RuntimeError("Windows could not read the Chrome window's keyboard state.")
            shifted = KEYBOARD_STATE.from_buffer_copy(original)
            shifted[VK_SHIFT] |= 0x80
            shifted[VK_LSHIFT] |= 0x80
            if not user32.SetKeyboardState(shifted):
                raise RuntimeError("Windows could not set Shift for the Chrome Remote Desktop window.")
            with self._window_key(self.target.hwnd, VK_SHIFT, SHIFT_KEY_FLAGS):
                try:
                    time.sleep(REMOTE_SHIFT_SETTLE)
                    if user32.GetForegroundWindow() != foreground:
                        raise TargetUnavailable("Waiting for Windows to finish switching apps.")
                    yield
                finally:
                    # Chrome reads the queue state even on key-up.
                    if not user32.SetKeyboardState(original):
                        raise RuntimeError("Windows could not restore the Chrome window's keyboard state.")
        finally:
            try:
                if saved:
                    user32.SetKeyboardState(original)
            finally:
                if not user32.AttachThreadInput(worker_tid, self.target.tid, False):
                    raise RuntimeError("Windows could not release the Chrome window's keyboard queue.")

    def _press_remote_key(self, ch: str, hold: float, foreground: int) -> None:
        vk, flags, shift = self._remote_keys[ch]
        modifier = self._remote_shift(foreground) if shift else nullcontext()
        min_hold = REMOTE_SPACE_MIN_HOLD if ch == " " else REMOTE_KEY_MIN_HOLD
        with modifier, self._window_key(self.target.hwnd, vk, flags):
            time.sleep(max(hold, min_hold))
        time.sleep(REMOTE_KEY_GAP)

    def press(self, ch: str, hold: float) -> None:
        self._validate()
        self._ensure_window_ready()
        foreground = self._isolated_foreground()
        desktop_window = foreground or self.target.hwnd
        self._wait_for_stable_foreground(desktop_window)
        if user32.GetForegroundWindow() != desktop_window:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if foreground and self._prepared_at is None:
            # Chromium restores the editor's local input state on WM_ACTIVATE.
            # Only do this across separate input queues. Within a shared queue
            # DefWindowProc may activate the selected window on the desktop.
            # Keep the preparation across switches between unrelated apps.
            self._send_message(self.target.hwnd, WM_ACTIVATE, WA_ACTIVE, foreground)
            self._activated = True
            current = user32.GetForegroundWindow()
            if current and _root(current) == self.target.hwnd:
                self._activated = False
            else:
                self._prepared_at = time.monotonic()
            if current != foreground:
                raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if self._prepared_at is not None and time.monotonic() - self._prepared_at < FOCUS_SETTLE_SECONDS:
            raise TargetUnavailable("Waiting for the destination to accept text.")
        self._ensure_window_ready()
        if user32.GetForegroundWindow() != desktop_window:
            raise TargetUnavailable("Waiting for Windows to finish switching apps.")
        if self._remote_keys is not None:
            self._press_remote_key(ch, hold, foreground)
            return
        if ch == "\n":
            self._press_enter(self.target.hwnd, hold, send_char=True)
            return
        if ch == "\b":
            self._press_backspace(self.target.hwnd, hold)
            return
        raw = ch.encode("utf-16-le")
        for index in range(0, len(raw), 2):
            self._validate()
            unit = int.from_bytes(raw[index:index + 2], "little")
            # Chromium's child forwards keyboard messages to the top-level
            # window anyway. Snap and occlusion can reparent that child while
            # the selected top-level window and its input method remain valid.
            self._send_message(self.target.hwnd, WM_CHAR, unit, 1)
        time.sleep(hold)

    def close(self) -> None:
        if not self._activated:
            return
        try:
            if (self.target.valid() and not user32.IsIconic(self.target.hwnd)
                    and (foreground := self._isolated_foreground())):
                self._send_message(self.target.hwnd, WM_ACTIVATE, WA_INACTIVE, foreground)
        except RuntimeError:
            pass  # avoid disturbing focus if the user changed windows
