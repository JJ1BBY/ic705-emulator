"""C-2.12: samples_source's raw() gives the bytes Ssif.rx_bytes made from src() (sample << 8, little-endian
32-bit words, left then right), with the lead, unequal left / right lengths, the end of the data and odd
byte counts; both keep the same position."""
from __future__ import annotations

import random
import unittest

from tools.rza1h.ssif import Ssif, samples_source


def old_rx(src, nbytes: int) -> bytes:
    frames = nbytes // 8
    out = bytearray()
    for left, right in src(frames):
        for s in (left, right):
            out += ((s & 0xFFFFFF) << 8).to_bytes(4, "little")
    return bytes(out[:nbytes])


class RawSource(unittest.TestCase):
    def test_same_bytes(self):
        rnd = random.Random(7)
        for case in range(40):
            n = rnd.randint(0, 3000)
            left = [rnd.randint(-(1 << 23), (1 << 23) - 1) for _ in range(n)]
            right = None if case % 3 == 0 else [rnd.randint(-(1 << 24), 1 << 24) for _ in range(rnd.randint(0, 3000))]
            lead = rnd.choice([0, 1, 37, 500])
            a, b = samples_source(left, right, lead), samples_source(left, right, lead)
            ssif = Ssif.__new__(Ssif)
            ssif.sources = {0: b}
            for _ in range(30):
                nbytes = rnd.choice([288, 288, 8, 0, 13, rnd.randint(0, 2000)])
                self.assertEqual(ssif.rx_bytes(0, nbytes), old_rx(a, nbytes))
            self.assertEqual(a(5), b(5))            # the position moved alike

    def test_no_source_is_zeros(self):
        ssif = Ssif.__new__(Ssif)
        ssif.sources = {}
        self.assertEqual(ssif.rx_bytes(0, 24), bytes(24))


if __name__ == "__main__":
    unittest.main()
