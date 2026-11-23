#!/usr/bin/env python3
"""Generate a clean 512x512 RGBA PNG icon for the Raycast extension using stdlib only."""

import math
import struct
import zlib
from pathlib import Path


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _blend(dst, src):
    sr, sg, sb, sa = src
    if sa <= 0:
        return dst
    if sa >= 255:
        return src
    dr, dg, db, da = dst
    a = sa / 255.0
    inv = 1.0 - a
    return (
        int(sr * a + dr * inv),
        int(sg * a + dg * inv),
        int(sb * a + db * inv),
        min(255, int(sa + da * inv)),
    )


def _fill_rounded_rect(buf, width, height, x0, y0, x1, y1, radius, color):
    for y in range(max(0, int(y0)), min(height, int(y1) + 1)):
        for x in range(max(0, int(x0)), min(width, int(x1) + 1)):
            dx = 0.0
            dy = 0.0
            if x < x0 + radius:
                dx = (x0 + radius) - x
            elif x > x1 - radius:
                dx = x - (x1 - radius)
            if y < y0 + radius:
                dy = (y0 + radius) - y
            elif y > y1 - radius:
                dy = y - (y1 - radius)
            dist = math.hypot(dx, dy)
            if dist <= radius + 0.75:
                alpha = color[3]
                if dist > radius - 0.75:
                    cov = max(0.0, min(1.0, (radius + 0.75 - dist) / 1.5))
                    alpha = int(alpha * cov)
                idx = (y * width + x) * 4
                dst = (buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3])
                nr, ng, nb, na = _blend(dst, (color[0], color[1], color[2], alpha))
                buf[idx : idx + 4] = bytes((nr, ng, nb, na))


def generate_png(output_path: Path, size: int = 512) -> None:
    buf = bytearray(size * size * 4)

    # Background rounded square with subtle vertical gradient
    margin = 24
    radius = 104
    x0, y0, x1, y1 = margin, margin, size - margin - 1, size - margin - 1
    for y in range(size):
        t = y / max(1, size - 1)
        bg = (
            int(17 + 12 * t),
            int(24 + 14 * t),
            int(44 + 22 * t),
            255,
        )
        for x in range(size):
            dx = 0.0
            dy = 0.0
            if x < x0 + radius:
                dx = (x0 + radius) - x
            elif x > x1 - radius:
                dx = x - (x1 - radius)
            if y < y0 + radius:
                dy = (y0 + radius) - y
            elif y > y1 - radius:
                dy = y - (y1 - radius)
            dist = math.hypot(dx, dy)
            if dist <= radius + 0.75:
                cov = 1.0 if dist <= radius - 0.75 else max(0.0, min(1.0, (radius + 0.75 - dist) / 1.5))
                idx = (y * size + x) * 4
                buf[idx : idx + 4] = bytes((bg[0], bg[1], bg[2], int(255 * cov)))

    # Three sleek usage bars representing Claude, Codex, and Gemini
    bars = [
        (132, 0.72, (244, 130, 82, 255)),   # Coral / Amber
        (232, 0.48, (74, 212, 148, 255)),   # Emerald
        (332, 0.90, (92, 165, 255, 255)),   # Sky Blue
    ]
    track_left = 104
    track_right = 408
    track_w = track_right - track_left
    bar_h = 48

    for top, ratio, fill_color in bars:
        # Track background
        _fill_rounded_rect(buf, size, size, track_left, top, track_right, top + bar_h, 24, (45, 58, 92, 230))
        # Filled quota bar
        fill_right = track_left + max(bar_h, int(track_w * ratio))
        _fill_rounded_rect(buf, size, size, track_left, top, fill_right, top + bar_h, 24, fill_color)

    # Encode PNG
    raw_rows = bytearray()
    stride = size * 4
    for y in range(size):
        raw_rows.append(0)  # Filter type 0
        raw_rows.extend(buf[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=9)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(png_bytes)


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
    generate_png(out)
    print(f"Generated {out} ({out.stat().st_size} bytes)")
