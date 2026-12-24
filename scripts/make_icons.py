"""Генерация PWA-иконок app/static/icon-192.png и icon-512.png без внешних зависимостей.

Запуск: python scripts/make_icons.py
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "static"

BG = (0x10, 0x14, 0x18, 0xFF)
CARD = (0x1C, 0x27, 0x33, 0xFF)
ACCENT = (0x4F, 0xC3, 0xF7, 0xFF)
INK = (0xE8, 0xEE, 0xF5, 0xFF)


def _png(width: int, height: int, pixels: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + pixels[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def render(size: int) -> bytes:
    """Рисует иконку в 4x суперсэмплинге и уменьшает до size (сглаживание)."""
    S = 4
    N = size * S
    buf = bytearray(N * N * 4)

    def put(x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int, int]) -> None:
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(N, int(x1)), min(N, int(y1))
        row = bytes(color) * max(0, x1 - x0)
        for y in range(y0, y1):
            start = (y * N + x0) * 4
            buf[start : start + len(row)] = row

    def rounded_mask(cx: float, cy: float, hw: float, hh: float, r: float) -> bool:
        dx = max(abs(cx) - hw + r, 0.0)
        dy = max(abs(cy) - hh + r, 0.0)
        return dx * dx + dy * dy <= r * r

    def u(v: float) -> float:
        return v * N

    # Фон: тёмный квадрат со скруглением ~22%.
    pad = u(0.03)
    rad = u(0.22)
    for y in range(N):
        for x in range(N):
            if rounded_mask(x + 0.5 - N / 2, y + 0.5 - N / 2, N / 2 - pad, N / 2 - pad, rad):
                i = (y * N + x) * 4
                buf[i : i + 4] = bytes(BG)

    # Карточка-«экран» в верхней части.
    put(u(0.18), u(0.17), u(0.82), u(0.62), CARD)
    # Треугольник «play» в центре карточки.
    cx, cy = u(0.50), u(0.395)
    half_h, half_w = u(0.115), u(0.115)
    for y in range(int(cy - half_h), int(cy + half_h) + 1):
        t = 1.0 - abs(y - cy) / half_h
        put(cx - half_w * 0.55, y, cx + half_w * (1.1 * t) - half_w * 0.55 + 1, y + 1, ACCENT)
    # Три строки субтитров под карточкой.
    put(u(0.18), u(0.69), u(0.82), u(0.745), INK)
    put(u(0.18), u(0.785), u(0.66), u(0.84), INK)
    # Короткая акцентная строка — «активное слово».
    put(u(0.18), u(0.88), u(0.44), u(0.935), ACCENT)

    # Box-downsample S x S.
    out = bytearray(size * size * 4)
    area = S * S
    for y in range(size):
        for x in range(size):
            r = g = b = a = 0
            for sy in range(S):
                base = ((y * S + sy) * N + x * S) * 4
                for sx in range(S):
                    i = base + sx * 4
                    r += buf[i]
                    g += buf[i + 1]
                    b += buf[i + 2]
                    a += buf[i + 3]
            o = (y * size + x) * 4
            out[o : o + 4] = bytes((r // area, g // area, b // area, a // area))
    return _png(size, size, bytes(out))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        path = OUT / f"icon-{size}.png"
        path.write_bytes(render(size))
        print(f"wrote {path.relative_to(ROOT)} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
