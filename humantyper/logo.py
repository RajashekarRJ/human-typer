"""The Human Typer mark, in the Windows 11 Fluent icon style: a free-standing
violet keycap with an "H", and a blue text-cursor badge overlapping its
corner. No background tile, soft gradients lit from the top left, and soft
shadows that separate the layers.

One geometry, rendered two ways: as SVG for the UI and as anti-aliased PNG
(pure Python, no imaging library) for the Windows icon.
"""
from __future__ import annotations

import struct
import zlib

_SHADOW = (0x1A, 0x10, 0x40)
_LETTER = ((0x5A, 0x3F, 0xE6), (0x5A, 0x3F, 0xE6))  # solid, so the H's parts join seamlessly
_WHITE = ((0xFF, 0xFF, 0xFF), (0xFF, 0xFF, 0xFF))

# Shapes in unit coordinates, painted in order:
# (x, y, width, height, radius, (start rgb, end rgb), opacity, blur, diagonal gradient)
_SHAPES = (
    (0.05, 0.15, 0.78, 0.76, 0.16, (_SHADOW, _SHADOW), 0.30, 0.07, False),                       # keycap shadow
    (0.04, 0.07, 0.78, 0.75, 0.15, ((0x9A, 0x8A, 0xFF), (0x48, 0x2C, 0xC8)), 1.0, 0.0, True),      # keycap body
    (0.09, 0.09, 0.68, 0.58, 0.11, ((0xFF, 0xFF, 0xFF), (0xE6, 0xE2, 0xFF)), 1.0, 0.0, True),      # keycap top
    (0.300, 0.22, 0.078, 0.31, 0.039, _LETTER, 1.0, 0.0, False),                                   # H
    (0.482, 0.22, 0.078, 0.31, 0.039, _LETTER, 1.0, 0.0, False),
    (0.300, 0.344, 0.26, 0.066, 0.033, _LETTER, 1.0, 0.0, False),
    (0.54, 0.57, 0.42, 0.42, 0.21, (_SHADOW, _SHADOW), 0.35, 0.06, False),                        # badge shadow
    (0.53, 0.53, 0.42, 0.42, 0.21, ((0x4C, 0xD3, 0xFF), (0x0B, 0x5C, 0xD5)), 1.0, 0.0, True),      # badge
    (0.722, 0.635, 0.036, 0.21, 0.018, _WHITE, 1.0, 0.0, False),                                  # I-beam stem
    (0.68, 0.625, 0.12, 0.036, 0.018, _WHITE, 1.0, 0.0, False),                                   # I-beam top
    (0.68, 0.822, 0.12, 0.036, 0.018, _WHITE, 1.0, 0.0, False),                                   # I-beam bottom
)

def _hex(c) -> str:
    return "#%02x%02x%02x" % c


def svg(size: int | None = None) -> str:
    dims = f' width="{size}" height="{size}"' if size else ""
    defs, body = [], []
    for n, (x, y, w, h, r, (c0, c1), alpha, blur, diag) in enumerate(_SHAPES):
        fill = _hex(c0)
        if c0 != c1:
            end = 'x2="1" y2="1"' if diag else 'x2="0" y2="1"'
            defs.append(f'<linearGradient id="htl-{n}" x1="0" y1="0" {end}>'
                        f'<stop offset="0" stop-color="{_hex(c0)}"/>'
                        f'<stop offset="1" stop-color="{_hex(c1)}"/></linearGradient>')
            fill = f"url(#htl-{n})"
        extra = ""
        if blur:
            defs.append(f'<filter id="htl-b{n}" x="-0.3" y="-0.3" width="1.6" height="1.6">'
                        f'<feGaussianBlur stdDeviation="{blur / 2.5:.3f}"/></filter>')
            extra = f' filter="url(#htl-b{n})"'
        body.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
                    f'fill="{fill}" opacity="{alpha}"{extra}/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"{dims}>'
            f'<defs>{"".join(defs)}</defs>{"".join(body)}</svg>')


def _rounded_rect_sd(px: float, py: float, x: float, y: float, w: float, h: float, r: float) -> float:
    """Signed distance from a point to a rounded rectangle (negative inside)."""
    cx, cy = x + w / 2, y + h / 2
    qx = abs(px - cx) - (w / 2 - r)
    qy = abs(py - cy) - (h / 2 - r)
    outside = (max(qx, 0.0) ** 2 + max(qy, 0.0) ** 2) ** 0.5
    return outside + min(max(qx, qy), 0.0) - r


def _coverage(sd: float, px: float, blur: float) -> float:
    if blur:
        t = min(1.0, max(0.0, 0.5 - sd / blur))
        return t * t * (3 - 2 * t)
    return min(1.0, max(0.0, 0.5 - sd / px))


def png(size: int) -> bytes:
    """Render the mark as RGBA PNG bytes on a transparent background."""
    px = 1.0 / size
    rows = []
    for j in range(size):
        row = bytearray([0])  # filter: none
        v = (j + 0.5) * px
        for i in range(size):
            u = (i + 0.5) * px
            color, cover = (0.0, 0.0, 0.0), 0.0
            for x, y, w, h, r, (c0, c1), alpha, blur, diag in _SHAPES:
                a = alpha * _coverage(_rounded_rect_sd(u, v, x, y, w, h, r), px, blur)
                if a <= 0:
                    continue
                t = ((u - x) / w + (v - y) / h) / 2 if diag else (v - y) / h
                t = min(1.0, max(0.0, t))
                fill = tuple(p + (q - p) * t for p, q in zip(c0, c1))
                out = a + cover * (1 - a)  # source-over compositing
                color = tuple((f * a + c * cover * (1 - a)) / out for f, c in zip(fill, color))
                cover = out
            row += bytes((*(round(c) for c in color), round(255 * cover)))
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def ico(sizes=(16, 24, 32, 48, 64, 128, 256)) -> bytes:
    """Multi-size Windows icon with PNG-compressed entries."""
    images = [(s, png(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries, blobs = b"", b""
    for s, data in images:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return header + entries + blobs
