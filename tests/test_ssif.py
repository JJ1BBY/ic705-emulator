"""Tests for the SSIF audio stream model and DMA continuous mode."""

from __future__ import annotations

import unittest

from tools.rza1h.machine import Bus
from tools.rza1h.ssif import tone


class SsifDmaTests(unittest.TestCase):
    def test_receive_stream_alternates_register_sets(self):
        b = Bus()
        mem = bytearray(0x2000)
        b.mem_read = lambda a, n: bytes(mem[a - 0x20400000:a - 0x20400000 + n])
        b.mem_write = lambda a, d: mem.__setitem__(slice(a - 0x20400000, a - 0x20400000 + len(d)), d)
        b.ssif.sources[0] = lambda frames: [(i + 1, -(i + 1)) for i in range(frames)]
        base = 0xE8200000 + 0x40 * 3                        # DMA channel 3
        for off, v in ((0x00, 0xE820B01C), (0x04, 0x20400800), (0x08, 288),
                       (0x0C, 0xE820B01C), (0x10, 0x20400920), (0x14, 288), (0x2C, 0x61122263)):
            b.write(0, base + off, 4, v)
        b.write(0, base + 0x28, 4, 1)                       # SETEN
        period = b.ssif.frame_ticks(36)
        b.advance(period)
        first = mem[0x800:0x800 + 8]
        self.assertEqual(int.from_bytes(first[0:4], "little") >> 8, 1)          # left sample 1 in bits 31:8
        self.assertEqual(b.read(0, base + 0x24, 4) >> 7 & 1, 1)                 # now on Next1
        self.assertEqual(b.read(0, base + 0x1C, 4), 0x20400920)                 # CRDA = Next1 destination
        b.advance(period)
        self.assertNotEqual(mem[0x920:0x928], bytes(8))
        self.assertEqual(b.read(0, base + 0x24, 4) >> 7 & 1, 0)

    def test_word_select_on_p2_9(self):
        bus = Bus()
        seen = []
        for t in range(0, 4000, 111):
            bus.ticks = t
            seen.append((bus.read(0, 0xFCFE3208, 2) >> 9) & 1)
        self.assertIn(0, seen)
        self.assertIn(1, seen)
        half = 32_000_000 // (48000 * 2)                # 333 ticks per half period
        bus.ticks = 10 * half
        a = (bus.read(0, 0xFCFE3208, 2) >> 9) & 1
        bus.ticks = 11 * half + 1
        self.assertNotEqual((bus.read(0, 0xFCFE3208, 2) >> 9) & 1, a)

    def test_tone_source_is_continuous(self):
        src = tone(1000, rate=48000)
        a, c = src(47), src(47)
        self.assertEqual(len(a) + len(c), 94)
        self.assertNotEqual(a[0], c[0])


if __name__ == "__main__":
    unittest.main()
