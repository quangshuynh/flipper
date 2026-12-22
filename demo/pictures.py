"""Draw the pictures of the demonstration, so that no photo of a real item is needed.

They are flat drawings made of boxes, discs and a few letters, each with the word EXAMPLE under it.
A PNG with a small palette needs nothing but ``zlib``, and it stays below 20 kilobytes.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Callable, Sequence

WIDTH, HEIGHT = 960, 720
CENTER = WIDTH // 2

_PALETTE = (
    PAPER := 0xEDF0F3,
    SHADOW := 0xD3D9DF,
    WHITE := 0xFFFFFF,
    INK := 0x20242A,
    BOARD := 0x343B44,
    STEEL := 0x79838E,
    METAL := 0xB7BFC8,
    SILVER := 0xDCE1E6,
    GREEN := 0x2E6A50,
    GOLD := 0xD6A23E,
    ORANGE := 0xDD7434,
)
_INDEX = {color: number for number, color in enumerate(_PALETTE)}

# Letters of five by seven dots. Each number is a row, and its highest bit is the dot on the left.
_LETTERS = {
    " ": (0, 0, 0, 0, 0, 0, 0),
    "0": (14, 17, 17, 17, 17, 17, 14),
    "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 2, 4, 8, 31),
    "3": (31, 2, 4, 2, 1, 17, 14),
    "4": (2, 6, 10, 18, 31, 2, 2),
    "5": (31, 16, 30, 1, 1, 17, 14),
    "6": (6, 8, 16, 30, 17, 17, 14),
    "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14),
    "9": (14, 17, 17, 15, 1, 2, 12),
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (14, 4, 4, 4, 4, 4, 14),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "X": (17, 17, 10, 4, 10, 17, 17),
}


class _Canvas:
    """A picture as rows of palette numbers. Whatever lies outside is cut off."""

    def __init__(self) -> None:
        self._rows = [bytearray([_INDEX[PAPER]]) * WIDTH for _ in range(HEIGHT)]

    def _span(self, y: int, left: int, right: int, color: int) -> None:
        left, right = max(left, 0), min(right, WIDTH)
        if 0 <= y < HEIGHT and left < right:
            self._rows[y][left:right] = bytes([_INDEX[color]]) * (right - left)

    def box(self, x: int, y: int, width: int, height: int, color: int, corner: int = 0) -> None:
        for row in range(height):
            into_corner = corner - min(row, height - 1 - row)
            inset = 0
            if into_corner > 0:
                inset = corner - math.isqrt(corner**2 - into_corner**2)
            self._span(y + row, x + inset, x + width - inset, color)

    def disc(self, x: int, y: int, radius: int, color: int) -> None:
        for row in range(-radius, radius + 1):
            half = math.isqrt(radius**2 - row**2)
            self._span(y + row, x - half, x + half + 1, color)

    def shape(self, corners: Sequence[tuple[float, float]], color: int) -> None:
        """Fill a shape without holes or dents, row by row."""
        edges = list(zip(corners, (*corners[1:], corners[0]), strict=True))
        heights = [y for _, y in corners]
        for y in range(math.floor(min(heights)), math.ceil(max(heights)) + 1):
            crossings = [
                x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                for (x1, y1), (x2, y2) in edges
                if y1 != y2 and min(y1, y2) <= y <= max(y1, y2)
            ]
            if crossings:
                self._span(y, round(min(crossings)), round(max(crossings)) + 1, color)

    def text(self, middle: int, y: int, text: str, size: int, color: int) -> None:
        """Write one line, centered on ``middle``. A dot is ``size`` pixels wide and high."""
        x = middle - (6 * len(text) - 1) * size // 2
        for letter in text:
            for row, dots in enumerate(_LETTERS[letter]):
                for column in range(5):
                    if dots >> (4 - column) & 1:
                        self.box(x + column * size, y + row * size, size, size, color)
            x += 6 * size

    def png(self) -> bytes:
        colors = b"".join(color.to_bytes(3, "big") for color in _PALETTE)
        # The byte in front of a row says that its values are stored as they are.
        pixels = b"".join(b"\0" + row for row in self._rows)
        return b"".join(
            (
                b"\x89PNG\r\n\x1a\n",
                # Eight bits for each pixel, which is a number in the palette (color type 3).
                _chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 3, 0, 0, 0)),
                _chunk(b"PLTE", colors),
                _chunk(b"IDAT", zlib.compress(pixels, 9)),
                _chunk(b"IEND", b""),
            )
        )


def _chunk(kind: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(kind + data)
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)


def draw(drawing: str, label: str) -> bytes:
    """Return a PNG of one of the ``DRAWINGS``, with ``label`` written on the part."""
    canvas = _Canvas()
    DRAWINGS[drawing](canvas, label)
    canvas.text(CENTER, 606, "EXAMPLE", 12, STEEL)
    return canvas.png()


def _motherboard(canvas: _Canvas, label: str) -> None:
    canvas.box(264, 44, 452, 532, SHADOW, 14)
    canvas.box(254, 34, 452, 532, BOARD, 12)
    canvas.box(266, 46, 72, 250, STEEL, 8)  # cover over the ports
    canvas.box(352, 46, 184, 42, STEEL, 8)
    canvas.box(382, 112, 138, 156, METAL, 8)  # processor socket
    canvas.box(400, 136, 102, 108, SILVER, 4)
    canvas.box(416, 152, 70, 76, GOLD)
    for slot in range(4):
        canvas.box(562 + slot * 26, 58, 14, 236, INK, 4)
        canvas.box(566 + slot * 26, 66, 6, 220, METAL)
    canvas.box(676, 110, 20, 104, SILVER, 4)
    canvas.box(286, 316, 260, 44, STEEL, 8)  # covers over the drives
    canvas.box(286, 412, 260, 44, STEEL, 8)
    canvas.box(280, 376, 280, 20, SILVER, 4)  # slots for cards
    canvas.box(280, 474, 280, 18, INK, 4)
    canvas.box(280, 514, 280, 18, INK, 4)
    canvas.disc(604, 344, 20, METAL)
    canvas.box(584, 404, 104, 104, STEEL, 12)
    canvas.text(636, 446, label, 3, WHITE)
    for port in range(3):
        canvas.box(676, 314 + port * 26, 24, 18, INK)


def _fan(canvas: _Canvas, x: int, y: int, radius: int) -> None:
    canvas.disc(x, y, radius, INK)
    canvas.disc(x, y, radius - 6, BOARD)
    for blade in range(9):
        turn = blade * math.tau / 9
        corners = ((0.28, 0.0), (0.9, 0.22), (0.9, 0.62), (0.28, 0.5))
        canvas.shape(
            [
                (
                    x + distance * radius * math.cos(turn + angle),
                    y + distance * radius * math.sin(turn + angle),
                )
                for distance, angle in corners
            ],
            STEEL,
        )
    canvas.disc(x, y, radius * 3 // 10, INK)
    canvas.disc(x, y, radius // 6, METAL)


def _cooler(canvas: _Canvas, label: str) -> None:
    for start, bend in ((742, 470), (790, 560)):  # two hoses from the radiator to the pump
        for step in range(121):
            t = step / 120
            x = (1 - t) ** 2 * start + 2 * t * (1 - t) * (start + 30) + t**2 * 540
            y = (1 - t) ** 2 * 290 + 2 * t * (1 - t) * bend + t**2 * (bend - 10)
            canvas.disc(round(x), round(y), 13, INK)
    canvas.box(96, 46, 780, 256, SHADOW, 12)
    canvas.box(86, 36, 780, 256, BOARD, 12)
    for fan in range(3):
        canvas.box(104 + fan * 252, 46, 240, 236, STEEL, 16)
        _fan(canvas, 224 + fan * 252, 164, 110)
    canvas.box(386, 398, 186, 186, SHADOW, 34)
    canvas.box(378, 390, 186, 186, INK, 34)
    canvas.disc(471, 483, 78, METAL)
    canvas.disc(471, 483, 70, BOARD)
    canvas.text(471, 470, label, 4, WHITE)


def _card(canvas: _Canvas, color: int, bracket: int, contacts: int) -> None:
    """The outline that both sides of a graphics card share."""
    canvas.box(108, 110, 764, 352, SHADOW, 20)
    canvas.box(contacts, 440, 330, 34, GOLD)
    canvas.box(contacts + 86, 440, 10, 34, PAPER)
    canvas.box(98, 98, 764, 352, color, 18)
    canvas.box(bracket, 78, 20, 430, METAL, 3)


def _gpu_front(canvas: _Canvas, label: str) -> None:
    _card(canvas, BOARD, 82, 250)
    canvas.box(560, 84, 74, 20, INK, 4)  # power connector
    for fan in range(3):
        _fan(canvas, 230 + fan * 250, 238, 112)
    canvas.box(118, 372, 724, 58, INK, 10)
    canvas.text(CENTER, 388, label, 4, SILVER)


def _gpu_back(canvas: _Canvas, label: str) -> None:
    _card(canvas, STEEL, 858, 380)
    canvas.box(326, 84, 74, 20, INK, 4)  # power connector
    for vent in range(6):
        left = 134 + vent * 34
        canvas.shape([(left + 40, 140), (left + 54, 140), (left + 14, 408), (left, 408)], BOARD)
    for x, y in ((560, 180), (760, 180), (560, 368), (760, 368)):
        canvas.disc(x, y, 13, INK)
        canvas.disc(x, y, 7, METAL)
    canvas.text(660, 254, label, 6, WHITE)


def _chip(canvas: _Canvas, label: str) -> None:
    canvas.box(240, 56, 500, 500, SHADOW, 14)
    canvas.box(230, 46, 500, 500, GREEN, 10)
    canvas.box(262, 78, 436, 436, METAL, 14)
    canvas.box(272, 88, 416, 416, SILVER, 12)
    for start in (338, 562):  # the lid has two gaps on every side, with small parts in them
        for edge in (78, 474):
            canvas.box(start, edge, 60, 40, GREEN)
            for part in range(3):
                canvas.box(start + 8 + part * 18, edge + 15, 9, 9, GOLD)
        for edge in (262, 658):
            canvas.box(edge, start - 184, 40, 60, GREEN)
            for part in range(3):
                canvas.box(edge + 15, start - 176 + part * 18, 9, 9, GOLD)
    canvas.shape([(238, 538), (238, 506), (270, 538)], GOLD)
    canvas.text(CENTER, 250, label, 7, BOARD)
    canvas.box(352, 322, 256, 7, METAL)
    canvas.box(352, 340, 256, 7, METAL)
    canvas.box(352, 358, 180, 7, METAL)


def _cpu_box(canvas: _Canvas, label: str) -> None:
    canvas.shape([(310, 60), (720, 60), (720, 572), (310, 572)], SHADOW)
    canvas.shape([(628, 46), (706, 76), (706, 534), (628, 562)], INK)  # the side of the box
    canvas.box(284, 46, 346, 516, BOARD)
    canvas.shape([(284, 366), (630, 216), (630, 300), (284, 450)], ORANGE)
    canvas.shape([(284, 462), (630, 312), (630, 324), (284, 474)], ORANGE)
    canvas.box(392, 84, 130, 130, METAL, 8)
    canvas.box(404, 96, 106, 106, SILVER, 6)
    canvas.text(457, 484, label, 7, WHITE)


def _sealed_box(canvas: _Canvas, label: str) -> None:
    _cpu_box(canvas, label)
    canvas.box(284, 236, 346, 62, GOLD)  # the strip that nobody has cut yet
    canvas.text(457, 249, "SEALED", 5, INK)


DRAWINGS: dict[str, Callable[[_Canvas, str], None]] = {
    "motherboard": _motherboard,
    "cooler": _cooler,
    "gpu_front": _gpu_front,
    "gpu_back": _gpu_back,
    "chip": _chip,
    "cpu_box": _cpu_box,
    "sealed_box": _sealed_box,
}
