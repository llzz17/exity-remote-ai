#!/usr/bin/env python3
"""Generate EXITY Remote AI PWA icons (pure stdlib: zlib + struct, no Pillow needed).

The mark mirrors public/favicon.svg: dark graphite rounded square, acid-lime
stylised "X" with a cut and two electric-cyan nodes. Rendered with 2-4x
supersampling for smooth edges, then downsampled with a box filter.

Usage:  python scripts/gen_icons.py
Output: public/icons/icon-192.png, icon-512.png, icon-maskable-512.png,
        public/apple-touch-icon.png
"""
from __future__ import annotations

import math
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC = os.path.join(ROOT, "public")

# ---- geometry (all coordinates in 512x512 design space) ---------------------

BAR_A = [(140, 120), (232, 120), (372, 392), (280, 392)]
BAR_B = [(372, 120), (280, 120), (140, 392), (232, 392)]
CUT = [(236, 120), (280, 120), (304, 170), (292, 232), (258, 300), (240, 252), (292, 170)]
DOTS = [(372, 120, 13.0), (140, 392, 9.0)]
RADIUS = 112.0


def _shift(poly, scale: float, center: float = 256.0):
    return [(center + (x - center) * scale, center + (y - center) * scale) for x, y in poly]


def _in_poly(x: float, y: float, poly) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            xint = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < xint:
                inside = not inside
        j = i
    return inside


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


def _inside_rounded_square(x: float, y: float, size: float, radius: float) -> bool:
    if x < 0 or y < 0 or x > size or y > size:
        return False
    cx = min(max(x, radius), size - radius)
    cy = min(max(y, radius), size - radius)
    dx = x - cx
    dy = y - cy
    return dx * dx + dy * dy <= radius * radius + 1e-9


def render_rgba(size: int, ss: int, rounded: bool, full_bleed: bool, mark_scale: float) -> bytes:
    """Render RGBA pixels (size x size) with ss x ss supersampling and a box filter."""
    inner = size * ss
    inv = 512.0 / inner
    radius = RADIUS

    rs = [0.0] * (size * size)
    gs = [0.0] * (size * size)
    bs = [0.0] * (size * size)
    coverage = [0.0] * (size * size)

    bar_a = _shift(BAR_A, mark_scale)
    bar_b = _shift(BAR_B, mark_scale)
    cut = _shift(CUT, mark_scale)
    dot_pts = [
        (256.0 + (cx - 256.0) * mark_scale, 256.0 + (cy - 256.0) * mark_scale, (rad * mark_scale * 0.92) ** 2)
        for cx, cy, rad in DOTS
    ]

    def sample(x: float, y: float, opaque: bool):
        t = (x + y) / 1024.0
        if t < 0.55:
            u = t / 0.55
            r = 25 + (14 - 25) * u
            g = 29 + (17 - 29) * u
            b = 35 + (21 - 35) * u
        else:
            u = (t - 0.55) / 0.45
            r = 14 + (7 - 14) * u
            g = 17 + (9 - 17) * u
            b = 21 + (11 - 21) * u
        dx = (x - 256.0) / 512.0
        dy = (y - 256.0) / 512.0
        dist = math.sqrt(dx * dx + dy * dy)
        glow = max(0.0, 1.0 - dist / 0.44)
        glow = glow * glow * 0.26
        if glow > 0:
            r += (200 - r) * glow
            g += (255 - g) * glow
            b += (61 - b) * glow
        d2x = x - 372.0
        d2y = y - 120.0
        d2 = math.sqrt(d2x * d2x + d2y * d2y) / 512.0
        halo = max(0.0, 1.0 - d2 / 0.30)
        halo = halo * halo * 0.20
        if halo > 0:
            r += (95 - r) * halo
            g += (227 - g) * halo
            b += (255 - b) * halo

        if _in_poly(x, y, bar_a) or _in_poly(x, y, bar_b):
            if not _in_poly(x, y, cut):
                u = _clamp(((x / 512.0) * 0.55 + (y / 512.0) * 0.45 - 0.18) / 0.64)
                if u < 0.45:
                    v = u / 0.45
                    r = 228 + (200 - 228) * v
                    g = 255.0
                    b = 143 + (61 - 143) * v
                else:
                    v = (u - 0.45) / 0.55
                    r = 200 + (143 - 200) * v
                    g = 255 + (230 - 255) * v
                    b = 61 + (31 - 61) * v
                cdx = x - 256.0
                cdy = y - 256.0
                core = max(0.0, 1.0 - math.sqrt(cdx * cdx + cdy * cdy) / 190.0) * 0.28
                if core > 0:
                    r += (244 - r) * core
                    g += (255 - g) * core
                    b += (208 - b) * core

        for ex, ey, rr in dot_pts:
            ddx = x - ex
            ddy = y - ey
            if ddx * ddx + ddy * ddy <= rr:
                r, g, b = 95.0, 227.0, 255.0
                break

        if not full_bleed and not _inside_rounded_square(x, y, 512.0, radius):
            return 0.0, 0.0, 0.0, False

        # hairline border just inside the rounded edge
        if rounded and not _inside_rounded_square(x - 3.0, y - 3.0, 506.0, radius - 3.0):
            r += (255 - r) * 0.08
            g += (255 - g) * 0.08
            b += (255 - b) * 0.08
        if not rounded and opaque and not _inside_rounded_square(x, y, 512.0, radius * 0.0 + 1.0):
            pass
        return r, g, b, True

    for py in range(inner):
        y = (py + 0.5) * inv
        base = (py // ss) * size
        for px in range(inner):
            x = (px + 0.5) * inv
            r, g, b, solid = sample(x, y, True)
            if not solid:
                continue
            idx = base + px // ss
            rs[idx] += r
            gs[idx] += g
            bs[idx] += b
            coverage[idx] += 1.0

    full = float(ss * ss)
    out = bytearray(size * size * 4)
    for i in range(size * size):
        cnt = coverage[i]
        if cnt <= 0.0:
            continue
        o = i * 4
        out[o] = min(255, int(rs[i] / cnt + 0.5))
        out[o + 1] = min(255, int(gs[i] / cnt + 0.5))
        out[o + 2] = min(255, int(bs[i] / cnt + 0.5))
        out[o + 3] = min(255, int(cnt / full * 255.0 + 0.5))
    return bytes(out)


def write_png(path: str, size: int, rgba: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        raw += rgba[y * stride : (y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as fh:
        fh.write(png)


def main() -> None:
    jobs = [
        (os.path.join(PUBLIC, "icons", "icon-192.png"), 192, 4, True, False, 1.0),
        (os.path.join(PUBLIC, "icons", "icon-512.png"), 512, 2, True, False, 1.0),
        (os.path.join(PUBLIC, "icons", "icon-maskable-512.png"), 512, 2, False, True, 0.86),
        (os.path.join(PUBLIC, "apple-touch-icon.png"), 180, 4, False, True, 1.0),
    ]
    for path, size, ss, rounded, full_bleed, scale in jobs:
        pixels = render_rgba(size, ss, rounded, full_bleed, scale)
        write_png(path, size, pixels)
        print(f"wrote {os.path.relpath(path, ROOT)} ({size}x{size}, {os.path.getsize(path)} bytes)")


if __name__ == "__main__":
    main()
