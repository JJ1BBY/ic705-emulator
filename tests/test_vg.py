"""Tests for tools/rza1h/vg.py (no CPU emulator needed)."""

from __future__ import annotations

import struct
import unittest

from tools.rza1h import vg


def fw(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


class VgTests(unittest.TestCase):
    def test_square_path_filled_into_bottom_up_surface(self):
        # matrix: identity, translate (2, 1); square (0,0)-(3,0)-(3,2)-(0,2)
        words = [0x19023110, fw(1.0), 0, fw(2.0), 0x19023120, 0, fw(1.0), fw(1.0),
                 0x58000002, fw(0), fw(0), 0x58000004, fw(3), fw(0),
                 0x58000004, fw(3), fw(2), 0x58000004, fw(0), fw(2), 0x58000000,
                 0x14000001, 0x01000000]
        items = vg.parse(words)
        regs = {o: v for k, o, v in [i for i in items if i[0] == "reg"]}
        regs[0x0010], regs[0x0014] = 0x1000 + 3 * 16, (-16) & 0xFFFFFFFF   # 4 rows of 8 px
        mem = bytearray(64)
        n = vg.draw_paths(items, regs, lambda a, d: mem.__setitem__(slice(a - 0x1000, a - 0x1000 + len(d)), d),
                          width=8, height=4)
        self.assertEqual(n, 6)                         # 3 x 2 pixels
        rows = [[struct.unpack_from("<H", mem, r * 16 + 2 * x)[0] for x in range(8)] for r in range(4)]
        # GPU rows 1-2 (y up) are memory rows 2 and 1; columns 2-4
        self.assertEqual(rows[2], [0, 0, 0xFFFF, 0xFFFF, 0xFFFF, 0, 0, 0])
        self.assertEqual(rows[1], rows[2])
        self.assertEqual(rows[0], [0] * 8)
        self.assertEqual(rows[3], [0] * 8)

    def test_image_rows_go_down_the_screen_with_sy_minus_one(self):
        regs = {0x3110: fw(1.0), 0x3118: fw(1.0), 0x3124: fw(-1.0), 0x3128: fw(3.0)}
        rows = [bytes([0xFF, 0x00]), bytes([0x00, 0x80])]           # GPU rows 0 and 1 of the image
        mem = bytearray(4 * 8 * 2)
        base = 3 * 16                                    # bottom row of a 4 x 8 surface
        n = vg.draw_image(rows, regs, 0x1000 + base, (-16) & 0xFFFFFFFF,
                          lambda a, d: mem.__setitem__(slice(a - 0x1000, a - 0x1000 + len(d)), d),
                          width=8, height=4)
        self.assertEqual(n, 2)
        px = lambda gx, gy: struct.unpack_from("<H", mem, base - 16 * gy + 2 * gx)[0]
        self.assertEqual(px(1, 2), 0xFFFF)               # image row 0 at GPU y = 2
        self.assertEqual(px(2, 1), 0x8410)               # image row 1 one row lower
        self.assertEqual(px(2, 2), 0)                    # zero pixels stay transparent

    def test_paint_registers_are_a_r_g_b(self):
        # driver 0x2029EBBA: 0x00F0 = A, 0x00F4 = R, 0x00F8 = G, 0x00FC = B
        regs = {0x00F0: fw(1.0), 0x00F4: fw(1.0), 0x00F8: fw(0.0), 0x00FC: fw(0.0)}
        r, g, b, a = vg.paint_rgba(regs)
        self.assertEqual((r, g, b, a), (1.0, 0.0, 0.0, 1.0))
        self.assertEqual(vg.rgb565(r, g, b), 0xF800)
        self.assertIsNone(vg.paint_rgba({}))

    def test_path_filled_with_the_paint_colour(self):
        words = [0x19023110, fw(1.0), 0, 0, 0x19023120, 0, fw(1.0), 0,
                 0x58000002, fw(0), fw(0), 0x58000004, fw(2), fw(0),
                 0x58000004, fw(2), fw(1), 0x58000004, fw(0), fw(1), 0x58000000, 0x01000000]
        items = vg.parse(words)
        regs = {o: v for k, o, v in [i for i in items if i[0] == "reg"]}
        regs[0x0010], regs[0x0014] = 0x1000, 8
        mem = bytearray(16)
        vg.draw_paths(items, regs, lambda a, d: mem.__setitem__(slice(a - 0x1000, a - 0x1000 + len(d)), d),
                      width=4, height=2, rgba=(0.0, 1.0, 0.0, 1.0))
        self.assertEqual(struct.unpack_from("<4H", mem, 0), (0x07E0, 0x07E0, 0, 0))
    def test_one_pixel_image_stretched_across(self):
        # a 1 x 2 32-bit image (B, G, R, A) with sx = 3, sy = -1, at (1, 2)
        rows = [bytes([0, 0, 255, 255]), bytes([255, 0, 0, 255])]       # red, blue
        regs = {0x3110: fw(3.0), 0x3118: fw(1.0), 0x3124: fw(-1.0), 0x3128: fw(2.0)}
        mem = bytearray(2 * 6 * 3)
        n = vg.draw_image_argb(rows, regs, 0x1000, 12,
                               lambda a, k: bytes(mem[a - 0x1000:a - 0x1000 + k]),
                               lambda a, d: mem.__setitem__(slice(a - 0x1000, a - 0x1000 + len(d)), d),
                               width=6, height=3)
        self.assertEqual(n, 6)
        row = lambda y: struct.unpack_from("<6H", mem, 12 * y)
        self.assertEqual(row(1), (0, 0xF800, 0xF800, 0xF800, 0, 0))      # source row 0 at y 1
        self.assertEqual(row(0), (0, 0x001F, 0x001F, 0x001F, 0, 0))      # source row 1 at y 0
        self.assertEqual(row(2), (0,) * 6)

if __name__ == "__main__":
    unittest.main()
