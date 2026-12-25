"""tools/rza1h/radio_detect.py: which radio a main flash image is for, from its shape.

The images here are made up: a program that is only an ARM vector table and zeros, stored as an
LZSS stream of literals behind each radio's header. With the user's images in work/ (not in Git)
the real ones are checked too.

Run:  py -3.14 -m unittest tests.test_radio_detect   (from the repo root)
"""

from __future__ import annotations

import struct
import unittest
from pathlib import Path

from tools.rza1h.radio_detect import FLASH_SIZE, SHAPES, TRUETYPE, radio_of

ROOT = Path(__file__).resolve().parents[1]
LDR_PC = 0xE59FF018                 # LDR PC, [PC, #0x18] (ARM encoding)
PROGRAM = struct.pack("<8I", *[LDR_PC] * 8) + bytes(4096)


def literals(data: bytes) -> bytes:
    """An LZSS stream of literals only: a flag byte of eight 1 bits before every 8 bytes."""
    out = bytearray()
    for i in range(0, len(data), 8):
        out.append(0xFF)
        out += data[i:i + 8]
    return bytes(out)


def image(radio: str, program: bytes = PROGRAM, side: int = 0, fonts: bool = True, second=None) -> bytes:
    """The blocks where this radio has them, and fonts that are only their first bytes."""
    shape = SHAPES[radio]
    stream = literals(program)
    stream += bytes(-len(stream) % 4)
    block = struct.pack("<II", len(stream), len(program))[8 - 4 * shape.words:] + stream
    if shape.second_block if second is None else second:
        block += struct.pack("<II", 4, 8) + bytes(4)
    at = shape.sides[side]
    img = bytearray(b"\xff" * FLASH_SIZE)
    img[at:at + len(block)] = block
    for f in shape.fonts if fonts else ():
        img[at + f:at + f + 8] = struct.pack("<I", 1000) + TRUETYPE
    return bytes(img)


class RadioDetect(unittest.TestCase):
    def test_made_up_images(self):
        self.assertEqual(sorted(SHAPES), ["ic705", "ic7300", "ic9700"])
        for radio, shape in SHAPES.items():
            for side in range(len(shape.sides)):
                self.assertEqual(radio_of(image(radio, side=side)), radio, side)

    def test_branches_count_as_vectors(self):
        prog = struct.pack("<8I", *[0xEA000000 | i for i in range(8)]) + bytes(4096)
        for radio in SHAPES:
            self.assertEqual(radio_of(image(radio, prog)), radio)

    def test_not_recognised(self):
        self.assertIsNone(radio_of(bytes(FLASH_SIZE)))
        self.assertIsNone(radio_of(b"\xff" * FLASH_SIZE))
        self.assertIsNone(radio_of(image("ic705")[:-1]))                        # not 16 MiB
        for radio in SHAPES:
            self.assertIsNone(radio_of(image(radio, bytes(4096 + 32))), radio)  # no vector table
            self.assertIsNone(radio_of(image(radio, fonts=False)), radio)
        self.assertIsNone(radio_of(image("ic705", second=True)))
        self.assertIsNone(radio_of(image("ic9700", second=False)))

    def test_users_images(self):
        """The user's own images, when they are in work/ (skipped otherwise)."""
        cases = [(ROOT / "work" / "705J140.flash.bin", "ic705"),
                 (ROOT / "work" / "ic7300" / "7300_143.flash.bin", "ic7300"),
                 (ROOT / "work" / "ic9700" / "9700_150.flash.bin", "ic9700")]
        found = [(p, want) for p, want in cases if p.exists()]
        if not found:
            self.skipTest("no flash images in work/")
        for p, want in found:
            self.assertEqual(radio_of(p.read_bytes()), want, p)


if __name__ == "__main__":
    unittest.main()
