"""Windows taskbar progress and queued completion notifications."""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import uuid
from ctypes import wintypes

from . import logo

log = logging.getLogger(__name__)
TBPF_NOPROGRESS, TBPF_INDETERMINATE, TBPF_NORMAL, TBPF_ERROR, TBPF_PAUSED = 0, 1, 2, 4, 8


class GUID(ctypes.Structure):
    _fields_ = (("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8))

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON),
    )


def progress_state(state: str) -> int:
    if state in ("countdown", "waiting"):
        return TBPF_INDETERMINATE
    if state == "paused":
        return TBPF_PAUSED
    if state == "typing":
        return TBPF_NORMAL
    return TBPF_NOPROGRESS


class Taskbar:
    """ITaskbarList3 pointer; create, use and close on the same thread."""

    def __init__(self):
        self.ole = ctypes.WinDLL("ole32")
        self.ole.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
        self.ole.CoInitializeEx.restype = ctypes.c_long
        self.ole.CoCreateInstance.argtypes = (ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
        self.ole.CoCreateInstance.restype = ctypes.c_long
        self.ptr = ctypes.c_void_p()
        self.initialized = self.ole.CoInitializeEx(None, 2) >= 0  # STA owned by feedback thread
        if not self.initialized:
            raise OSError("Could not initialize taskbar COM apartment")
        try:
            clsid = GUID.parse("56FDF344-FD6D-11D0-958A-006097C9A090")
            iid = GUID.parse("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")
            self._check(self.ole.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                                ctypes.byref(iid), ctypes.byref(self.ptr)))
            self._check(self._call(3, ()))  # ITaskbarList.HrInit
        except Exception:
            self.close()
            raise

    @staticmethod
    def _check(result):
        if result < 0:
            raise OSError(f"Windows taskbar error 0x{result & 0xFFFFFFFF:08X}")

    def _call(self, index, types, *args):
        table = ctypes.cast(self.ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[index])
        return fn(self.ptr, *args)

    def update(self, hwnd, state, done, total):
        flag = progress_state(state)
        self._check(self._call(10, (wintypes.HWND, ctypes.c_int), hwnd, flag))
        if flag in (TBPF_NORMAL, TBPF_PAUSED):
            self._check(self._call(9, (wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong),
                                  hwnd, max(0, min(done, total)), max(1, total)))

    def close(self):
        if self.ptr:
            self._call(2, ())  # IUnknown.Release
            self.ptr = ctypes.c_void_p()
        if self.initialized:
            self.ole.CoUninitialize()
            self.initialized = False


class CompletionNotifier:
    """A native notification-area icon hosts completion banners, without focus changes."""

    def __init__(self, hwnd):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.shell.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATA))
        self.shell.Shell_NotifyIconW.restype = wintypes.BOOL
        self.user.CreateIconFromResourceEx.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
                                                       wintypes.DWORD, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        self.user.CreateIconFromResourceEx.restype = wintypes.HICON
        self.user.DestroyIcon.argtypes = (wintypes.HICON,)
        self.user.DestroyIcon.restype = wintypes.BOOL
        png = logo.png(32)
        raw = ctypes.create_string_buffer(png)
        self.icon = self.user.CreateIconFromResourceEx(raw, len(png), True, 0x30000, 32, 32, 0)
        self.data = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=hwnd, uID=1,
                                   hIcon=self.icon, hBalloonIcon=self.icon, szTip="Human Typer")
        self.added = False

    def show(self, title, message):
        if not self.added:
            self.data.uFlags = 0x2 | 0x4  # NIF_ICON | NIF_TIP
            self.added = bool(self.shell.Shell_NotifyIconW(0, ctypes.byref(self.data)))  # NIM_ADD
        self.data.uFlags = 0x10  # NIF_INFO; Windows supplies notification sound
        self.data.szInfoTitle = title[:63]
        self.data.szInfo = message[:255]
        # NIIF_USER displays hBalloonIcon instead of Windows' generic Info
        # glyph. NIIF_LARGE_ICON lets modern notification banners use the
        # full Human Typer artwork rather than a tiny status symbol.
        self.data.dwInfoFlags = 0x4 | 0x20 | 0x80  # USER | LARGE_ICON | RESPECT_QUIET_TIME
        if not self.added or not self.shell.Shell_NotifyIconW(1, ctypes.byref(self.data)):
            raise OSError("Windows could not display the completion notification")

    def close(self):
        if self.added:
            self.shell.Shell_NotifyIconW(2, ctypes.byref(self.data))  # NIM_DELETE
            self.added = False
        if self.icon:
            self.user.DestroyIcon(self.icon)
            self.icon = None


class DesktopFeedback:
    """Nonblocking shell feedback; shell failures never interrupt typing."""

    def __init__(self):
        self.events = queue.Queue()
        self.thread = None
        self.hwnd = None
        self._last = None
        self._notify = None

    def start(self, hwnd, notify=None):
        if not hwnd or self.thread:
            return
        self.hwnd = hwnd
        self._notify = notify
        self.thread = threading.Thread(target=self._run, daemon=True, name="desktop-feedback")
        self.thread.start()

    def update(self, state, done, total):
        value = (state, done, total)
        if self.thread and self._last != value:
            self._last = value
            self.events.put(("progress", value))

    def complete(self, title, message):
        if self.thread:
            self.events.put(("complete", (title, message)))

    def _run(self):
        taskbar = notifier = None
        try:
            try:
                taskbar = Taskbar()
            except OSError:
                log.exception("Taskbar progress unavailable")
            if self._notify is None:
                try:
                    notifier = CompletionNotifier(self.hwnd)
                except OSError:
                    log.exception("Desktop notifications unavailable")
            while True:
                event = self.events.get()
                if event is None:
                    break
                kind, values = event
                try:
                    if kind == "progress" and taskbar:
                        taskbar.update(self.hwnd, *values)
                    elif kind == "complete":
                        if self._notify is not None:
                            self._notify(*values)
                        elif notifier:
                            notifier.show(*values)
                except OSError:
                    log.exception("Could not update Windows desktop feedback")
        finally:
            if notifier:
                notifier.close()
            if taskbar:
                try:
                    taskbar.update(self.hwnd, "idle", 0, 0)
                except OSError:
                    pass
                taskbar.close()

    def close(self):
        if self.thread:
            self.events.put(None)
            self.thread.join(2)
