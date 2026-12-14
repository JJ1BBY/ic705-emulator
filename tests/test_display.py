"""Tests for tools/rza1h/display.py (no CPU emulator needed)."""

from __future__ import annotations

import unittest

from tools.rza1h import display


class DisplayTests(unittest.TestCase):
    def test_layer_fields_and_rgb565_render(self):
        regs = {0xFCFF760C: 0x20100000,                  # GR0_FLM2 base
                0xFCFF7610: 8 << 16,                     # GR0_FLM3 line offset 8 bytes
                0xFCFF7618: (2 - 1) << 16,               # GR0_FLM5 2 lines
                0xFCFF761C: (0 << 28) | ((4 - 1) << 16)}  # GR0_FLM6 RGB565, 4 pixels
        lay = display.layer(lambda a, n: regs.get(a, 0), "GR0")
        self.assertEqual((lay.base, lay.line_offset, lay.lines, lay.width, lay.format_name),
                         (0x20100000, 8, 2, 4, "RGB565"))
        ram = {0x20100000: b"\x00\xf8" + b"\xe0\x07" + b"\x1f\x00" + b"\xff\xff",
               0x20100008: b"\x00\x00" * 4}
        img = display.render(lay, lambda a, n: ram[a][:n])
        self.assertEqual([img.getpixel((x, 0)) for x in range(4)],
                         [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
        self.assertEqual(img.getpixel((0, 1)), (0, 0, 0))


class OverlayTests(unittest.TestCase):
    """The GR3 layer over GR2 as the VDC5 shows it (RZ/A1H hardware manual, chapter 35). The first
    write to a radio (2026-12-03) showed stripes where the model had shown a clean picture: the
    layer was never told to read its frame buffer, its line loop was 0, and its colours were
    written to the table that is not shown."""

    def setup(self, fmt, rd=1, flm1=0x100, loop=0x7FF, rdswa=7):
        from PIL import Image
        regs = {}
        put = regs.__setitem__
        G2, G3 = display.LAYERS["GR2"], display.LAYERS["GR3"]
        put(G2 + 0x24, (12 << 16) | 4); put(G2 + 0x28, (35 << 16) | 8)       # GR2 at (35, 12), 8 x 4
        put(G3 + 0x04, rd); put(G3 + 0x08, flm1)
        put(G3 + 0x0C, 0x1000); put(G3 + 0x10, 8 << 16); put(G3 + 0x18, (1 << 16) | loop)
        put(G3 + 0x1C, (fmt << 28) | (7 << 16) | (rdswa << 10))             # 8 wide, 2 lines
        put(G3 + 0x24, (13 << 16) | 2); put(G3 + 0x28, (36 << 16) | 8)      # one line down, one right
        put(G3 + 0x20, 3)
        return regs, Image.new("RGB", (8, 4), (0, 0, 255))

    def test_clut1_strip_blended_over_gr2(self):
        regs, base = self.setup(7)
        G3 = display.LAYERS["GR3"]
        regs[G3 + 0x44] = 0x00000000                                        # pixel 0: transparent
        regs[G3 + 0x48] = 0xFF0000FF                                        # pixel 1: alpha, G, B, R = red
        mem = {0x1000: bytes([0b10000001, 0, 0, 0, 0, 0, 0, 0]), 0x1008: bytes(8)}
        out = display.overlay(base, lambda a, n: regs.get(a, 0), lambda a, n: mem[a][:n])
        self.assertEqual(out.getpixel((1, 1)), (255, 0, 0))     # GR3 pixel 0 -> GR2 (1, 1)
        self.assertEqual(out.getpixel((7, 1)), (0, 0, 255))     # GR3 pixel 7 falls off the right edge... (x0 + 7 = 8)
        self.assertEqual(out.getpixel((2, 1)), (0, 0, 255))     # transparent entry
        self.assertEqual(out.getpixel((1, 0)), (0, 0, 255))

    def test_clut8_rows_loop_and_byte_order(self):
        regs, base = self.setup(5)
        T = display.CLUT_TABLES["GR3"]
        regs[T + 4 * 1], regs[T + 4 * 2] = 0xFFFF0000, 0xFF00FF00           # 1 red, 2 green (no Vdc5: the registers)
        mem = {0x1000: bytes([1, 0, 0, 0, 0, 0, 0, 0]), 0x1008: bytes([2, 0, 0, 0, 0, 0, 0, 0])}
        rd = lambda a, n: mem[a][:n]
        out = display.overlay(base, lambda a, n: regs.get(a, 0), rd)
        self.assertEqual(out.getpixel((1, 1)), (255, 0, 0))     # line 0
        self.assertEqual(out.getpixel((1, 2)), (0, 255, 0))     # line 1
        regs2, _ = self.setup(5, loop=0)                        # the loop the first build wrote
        regs2.update({k: v for k, v in regs.items() if k >= T and k < T + 0x400})
        out = display.overlay(base, lambda a, n: regs2.get(a, 0), rd)
        self.assertEqual(out.getpixel((1, 2)), (255, 0, 0))     # the first line again on every row
        regs3, _ = self.setup(5, rdswa=0)                       # no swap: each 8 bytes backwards
        regs3.update({k: v for k, v in regs.items() if k >= T and k < T + 0x400})
        out = display.overlay(base, lambda a, n: regs3.get(a, 0), rd)
        self.assertEqual(out.getpixel((1, 1)), (0, 0, 255))     # pixel 0 is the byte at offset 7 (colour 0)
        self.assertEqual(display.read_order(7), [0, 1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(display.read_order(6), [1, 0, 3, 2, 5, 4, 7, 6])   # RGB565 of the firmware's layer: 16-bit units in order

    def test_not_read_is_not_a_clean_picture(self):
        for kw in ({"rd": 0}, {"flm1": 0}):
            regs, base = self.setup(5, **kw)
            mem = {0x1000: bytes(8), 0x1008: bytes(8)}
            out = display.overlay(base, lambda a, n: regs.get(a, 0), lambda a, n: mem[a][:n])
            changed = sum(out.getpixel((x, y)) != (0, 0, 255) for x in range(8) for y in range(4))
            self.assertGreater(changed, 0, kw)

    def test_two_colour_tables(self):
        """What the processor writes goes to the table that is not shown, until CLT_SEL is switched
        and a frame passes (manual 35.1.15)."""
        from tools.rza1h.machine import Bus
        b = Bus()
        v = b.vdc5
        T = v.CLUT3
        b.write(0, T + 4, 4, 0xFFFF0000)
        self.assertEqual(v.shown_clut()[1], 0)                  # not shown yet
        self.assertEqual(b.read(0, T + 4, 4), 0xFFFF0000)       # the processor's side reads back
        b.write(0, v.GR3_CLUT_INT, 4, 0x10000)
        b.write(0, v.GR3_UPDATE, 4, 0x111)
        self.assertEqual(v.shown_clut()[1], 0)                  # only at the frame boundary
        b.advance(v.frame_ticks + 10)
        self.assertEqual(v.shown_clut()[1], 0xFFFF0000)
        self.assertEqual(b.read(0, T + 4, 4), 0)                # now the processor sees the other table



class OverlayNpTests(unittest.TestCase):
    """display.overlay_np (numpy, for the window) gives the same picture as display.overlay, pixel
    for pixel: the layer setups of OverlayTests and random ones (CLUT8 / 4 / 1, blended or not,
    byte orders, line loops, places partly off the picture below)."""

    def same(self, base, get, read):
        a = display.overlay(base, get, read)
        b = display.overlay_np(base, get, read)
        self.assertEqual(a.size, b.size)
        self.assertEqual(list(a.convert("RGB").getdata()), list(b.convert("RGB").getdata()))

    def test_the_fixed_setups(self):
        t = OverlayTests()
        for fmt in (5, 6, 7):
            for kw in ({}, {"loop": 0}, {"rdswa": 0}, {"rdswa": 6}, {"rd": 0}, {"flm1": 0}):
                regs, base = t.setup(fmt, **kw)
                G3, T = display.LAYERS["GR3"], display.CLUT_TABLES["GR3"]
                regs[G3 + 0x44], regs[G3 + 0x48] = 0x80102030, 0xFF0000FF
                for i in range(256):
                    regs[T + 4 * i] = (i * 0x01030507 + 0x40000000) & 0xFFFFFFFF
                mem = {0x1000: bytes(range(1, 9)), 0x1008: bytes(range(200, 208))}
                self.same(base, lambda a, n: regs.get(a, 0), lambda a, n: mem[a][:n])

    def test_random_layers(self):
        import random
        from PIL import Image
        rnd = random.Random(705)
        G2, G3, T = display.LAYERS["GR2"], display.LAYERS["GR3"], display.CLUT_TABLES["GR3"]
        for case in range(300):
            fmt = rnd.choice((5, 6, 7))
            bw, bh = rnd.randint(1, 40), rnd.randint(1, 20)                 # the picture below
            w, h = rnd.randint(1, 48), rnd.randint(1, 24)                   # the layer
            stride = ((w * display.CLUT_BITS[fmt] + 7) // 8 + 7) & ~7
            stride += 8 * rnd.randint(0, 2)
            regs = {G2 + 0x24: (12 << 16) | bh, G2 + 0x28: (35 << 16) | bw,
                    G3 + 0x04: 1, G3 + 0x08: 0x100, G3 + 0x0C: 0x1000, G3 + 0x10: stride << 16,
                    G3 + 0x18: (h << 16) | rnd.choice((0x7FF, rnd.randint(0, h))),
                    G3 + 0x1C: (fmt << 28) | (w << 16) | (rnd.randint(0, 7) << 10),
                    G3 + 0x24: ((12 + rnd.randint(-5, bh)) << 16) | h,
                    G3 + 0x28: ((35 + rnd.randint(-10, bw)) << 16) | w,
                    G3 + 0x20: rnd.choice((2, 3)),
                    G3 + 0x44: rnd.getrandbits(32), G3 + 0x48: rnd.getrandbits(32)}
            for i in range(256):
                regs[T + 4 * i] = rnd.choice((0, 0xFF000000, 0x80000000)) | rnd.getrandbits(24) \
                    if rnd.random() < 0.7 else rnd.getrandbits(32)
            mem = bytes(rnd.getrandbits(8) for _ in range(stride * h))
            base = Image.new("RGB", (bw, bh))
            base.putdata([(rnd.getrandbits(8), rnd.getrandbits(8), rnd.getrandbits(8)) for _ in range(bw * bh)])
            with self.subTest(case=case, fmt=fmt):
                self.same(base, lambda a, n: regs.get(a, 0), lambda a, n: mem[a - 0x1000:a - 0x1000 + n])


if __name__ == "__main__":
    unittest.main()
