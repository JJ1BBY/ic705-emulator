"""tools/rza1h/program_image.py: the program's LZSS stream inside the main flash image (made-up data)."""

from __future__ import annotations

import struct
import unittest

from tools.rza1h.program_image import PROGRAM_OFFSET, program_extract


def image(stream: bytes, size: int) -> bytes:
    stored = (len(stream) + 3) & ~3
    body = struct.pack("<II", stored, size) + stream + bytes(stored - len(stream))
    return bytes(PROGRAM_OFFSET) + body + b"\xff" * 64


class ProgramImageTests(unittest.TestCase):
    def test_literals(self):
        stream = b"\xff" + b"ABCDEFGH" + b"\x03" + b"IJ"
        self.assertEqual(program_extract(image(stream, 10)), b"ABCDEFGHIJ")

    def test_reference_into_the_ring(self):
        # 3 literals at 0xFEE.., then a reference to 0xFEE of length 6 (it overlaps what it writes)
        lo, hi = 0xEE, 0xF0 | (6 - 3)
        stream = bytes([0b0111]) + b"xyz" + bytes([lo, hi])
        self.assertEqual(program_extract(image(stream, 9)), b"xyzxyzxyz")

    def test_reference_to_the_zero_filled_ring(self):
        stream = bytes([0b10]) + bytes([0x00, 0x00 | (4 - 3)]) + b"!"
        self.assertEqual(program_extract(image(stream, 5)), bytes(4) + b"!")

    def test_bad_lengths(self):
        with self.assertRaises(ValueError):
            program_extract(bytes(PROGRAM_OFFSET))
        with self.assertRaises(ValueError):
            program_extract(image(b"\xff" + b"ABCDEFGH", 8 * 1000))


if __name__ == "__main__":
    unittest.main()
