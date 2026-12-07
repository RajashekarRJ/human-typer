"""Read application icons as small local PNGs for the window picker."""
from __future__ import annotations

import base64
import ctypes
import struct
import zlib
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

user = ctypes.WinDLL("user32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
shell = ctypes.WinDLL("shell32", use_last_error=True)
gdi = ctypes.WinDLL("gdi32", use_last_error=True)


class SHFILEINFO(ctypes.Structure):
    _fields_ = (("hIcon", wintypes.HICON), ("iIcon", ctypes.c_int), ("dwAttributes", wintypes.DWORD),
                ("szDisplayName", wintypes.WCHAR * 260), ("szTypeName", wintypes.WCHAR * 80))


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = (("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD))


kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel.OpenProcess.restype = wintypes.HANDLE
kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
shell.SHGetFileInfoW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(SHFILEINFO), wintypes.UINT, wintypes.UINT)
shell.SHGetFileInfoW.restype = wintypes.WPARAM
user.LoadIconW.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
user.LoadIconW.restype = wintypes.HICON
user.DestroyIcon.argtypes = (wintypes.HICON,)
user.DrawIconEx.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HICON,
                            ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH, wintypes.UINT)
user.DrawIconEx.restype = wintypes.BOOL
gdi.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi.CreateCompatibleDC.restype = wintypes.HDC
gdi.CreateDIBSection.argtypes = (wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
                                ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD)
gdi.CreateDIBSection.restype = wintypes.HBITMAP
gdi.SelectObject.argtypes = (wintypes.HDC, wintypes.HANDLE)
gdi.SelectObject.restype = wintypes.HANDLE
gdi.DeleteObject.argtypes = (wintypes.HANDLE,)
gdi.DeleteDC.argtypes = (wintypes.HDC,)


def _png(icon: int, size: int = 32) -> bytes:
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise OSError("Cannot create icon drawing context")
    bitmap = old = None
    try:
        header = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=size,
                                  biHeight=-size, biPlanes=1, biBitCount=32)
        bits = ctypes.c_void_p()
        bitmap = gdi.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits:
            raise OSError("Cannot allocate icon bitmap")
        old = gdi.SelectObject(dc, bitmap)
        count = size * size * 4
        ctypes.memset(bits, 0, count)
        if not user.DrawIconEx(dc, 0, 0, icon, size, size, 0, None, 3):
            raise OSError("Cannot draw application icon")
        gdi.GdiFlush()
        black = ctypes.string_at(bits, count)
        # Two backgrounds preserve transparency for both alpha and old mask icons.
        ctypes.memmove(bits, b"\xff\xff\xff\x00" * (size * size), count)
        if not user.DrawIconEx(dc, 0, 0, icon, size, size, 0, None, 3):
            raise OSError("Cannot draw application icon")
        gdi.GdiFlush()
        white = ctypes.string_at(bits, count)
        rows = bytearray()
        for y in range(size):
            rows.append(0)  # PNG filter
            for x in range(size):
                i = (y * size + x) * 4
                b, g, r = black[i:i + 3]
                alpha = 255 - max(0, *(white[i + j] - black[i + j] for j in range(3)))
                rows.extend((min(255, round(v * 255 / alpha)) if alpha else 0 for v in (r, g, b)))
                rows.append(alpha)

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


@lru_cache(maxsize=128)
def _file_icon(path: str) -> str:
    info = SHFILEINFO()
    owned = bool(path and shell.SHGetFileInfoW(path, 0, ctypes.byref(info), ctypes.sizeof(info), 0x100))
    icon = info.hIcon if owned else user.LoadIconW(None, 32512)  # generic app fallback
    if not icon:
        return ""
    try:
        return "data:image/png;base64," + base64.b64encode(_png(icon)).decode("ascii")
    except OSError:
        return ""
    finally:
        if owned:
            user.DestroyIcon(icon)


def process_path(pid: int) -> str:
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    path = ""
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buf))
            if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(length)):
                path = buf.value
        finally:
            kernel.CloseHandle(handle)
    return path


def application_icon(pid: int) -> str:
    return _file_icon(process_path(pid))


def is_vmware_console(pid: int) -> bool:
    return Path(process_path(pid)).name.casefold() in {
        "vmware.exe", "vmplayer.exe", "vmware-kvm.exe", "vmware-remotemks.exe",
    }
