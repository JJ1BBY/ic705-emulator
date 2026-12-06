# SPDX-License-Identifier: GPL-2.0-only
"""emu_unicorn.run.eeprom_fields: the fields that mark the EEPROM as formatted are found in the program
by their layout, wherever a firmware version puts them (made-up program bytes, no firmware)."""

from __future__ import annotations

import struct
import unittest

from emu_unicorn.run import EEPROM_CONSTANTS, PROGRAM_BASE, eeprom_fields


def program(shift: int, version: bytes = b"SX4075 V9.99-T00") -> bytes:
    p = bytearray(0x4000)
    name_at = 0x3000
    p[name_at:name_at + 16] = b"IcomCloneFormat9"
    sig = 0x1000 + shift
    p[sig:sig + 128] = (b"SX4075 V1.00-000Chip" + bytes(108))[:128]
    p[sig + 0x80:sig + 0x90] = version
    struct.pack_into("<I", p, sig - 0x21, PROGRAM_BASE + name_at)
    p[0x50:0x60] = b"SX4075 V9.99-T00"           # another such string elsewhere: not a match
    return bytes(p)


class EepromFieldsTests(unittest.TestCase):
    def test_found_wherever_they_are(self):
        for shift in (0, 0x318, 0x41):
            f = dict(eeprom_fields(program(shift)))
            self.assertEqual(f[0x3FCC0], b"SX4075 V9.99-T00")
            self.assertEqual(f[0x3FF80][:20], b"SX4075 V1.00-000Chip")
            self.assertEqual(len(f[0x3FF80]), 128)
            self.assertEqual(f[0x3D430], b"IcomCloneFormat9")

    def test_format_number(self):
        """The format number the start-up code compares with 6 (it was once lost when the source held
        it as an invisible control character)."""
        self.assertEqual(EEPROM_CONSTANTS, [(0x355A1, bytes([6]))])

    def test_not_found_is_an_error(self):
        p = bytearray(program(0))
        p[0x3000:0x3010] = bytes(16)                  # no format name at the pointer
        with self.assertRaises(ValueError):
            eeprom_fields(bytes(p))


if __name__ == "__main__":
    unittest.main()
