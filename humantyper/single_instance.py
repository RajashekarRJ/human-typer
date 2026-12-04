"""Windows-wide single-instance guard for Human Typer."""
from __future__ import annotations

import ctypes
from ctypes import wintypes


# Keep this name stable across releases so differently named/versioned builds
# also exclude one another.
MUTEX_NAME = r"Global\HumanTyper.SingleInstance"
ACTIVATION_NAME = r"Local\HumanTyper.ShowWindow"
ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5


class SingleInstance:
    """Own a named Windows mutex for the lifetime of this object."""

    def __init__(self, handle: int, kernel32=None) -> None:
        self._handle = handle
        self._kernel32 = kernel32 or ctypes.windll.kernel32

    @classmethod
    def acquire(cls, kernel32=None) -> SingleInstance | None:
        kernel32 = kernel32 or ctypes.windll.kernel32
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        create_mutex.restype = wintypes.HANDLE

        handle = create_mutex(None, False, MUTEX_NAME)
        if not handle:
            error = kernel32.GetLastError()
            # A mutex created by a differently elevated Human Typer process
            # can be visible but not openable. Treat that as an existing
            # instance instead of allowing a duplicate or crashing.
            if error == ERROR_ACCESS_DENIED:
                return None
            raise ctypes.WinError(error)

        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return cls(handle, kernel32)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = 0

    def __enter__(self) -> SingleInstance:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class ActivationSignal:
    """Let a second launch ask the first to show its window in this session."""

    def __init__(self) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = self._kernel32.CreateEventW
        create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        self._kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        self._kernel32.WaitForSingleObject.restype = wintypes.DWORD
        self._kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._handle = create(None, False, False, ACTIVATION_NAME)

    def requested(self) -> bool:
        return bool(self._handle and self._kernel32.WaitForSingleObject(self._handle, 0) == 0)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None

    @staticmethod
    def request_show() -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.OpenEventW.restype = wintypes.HANDLE
        kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenEventW(0x0002, False, ACTIVATION_NAME)  # EVENT_MODIFY_STATE
        if not handle:
            return False
        try:
            return bool(kernel32.SetEvent(handle))
        finally:
            kernel32.CloseHandle(handle)


def show_already_running() -> None:
    """Tell the user why a second launch immediately exits."""
    ctypes.windll.user32.MessageBoxW(
        None,
        "Human Typer is already running.\n\nOpen it from the taskbar or system tray.",
        "Human Typer",
        0x00000040,  # MB_ICONINFORMATION
    )
