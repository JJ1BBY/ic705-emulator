"""The sub-CPU tools without a CPU: frame escaping, the status-table copy, and the C peripheral
models against the Python ones."""

from __future__ import annotations

import unittest

from tools.stm32l0 import master as M


class FrameTests(unittest.TestCase):
    def test_escape_round_trip(self):
        data = bytes(range(0xF0, 0x100)) + b"\x00\x7f"
        esc = M.escape(data)
        self.assertFalse(any(b in (0xFB, 0xFC, 0xFD, 0xFE) for b in esc))
        self.assertEqual(M.unescape(esc), data)

    def test_frames(self):
        self.assertEqual(M.command(0xA4), bytes.fromhex("fba4a4fe"))
        self.assertEqual(M.write(0x0C, b"\x3f"), bytes.fromhex("fc0c3ffe"))
        self.assertEqual(M.write(0, b"\xfe"), bytes.fromhex("fc00ff0efe"))

    def test_status_update(self):
        t = bytearray(54)
        M.status_update(t, bytes.fromhex("fc33ff0908fe"))
        self.assertEqual(t[51:53], b"\xf9\x08")
        with self.assertRaises(M.LinkError):
            M.status_update(t, bytes([0xFC, 50]) + bytes(5) + b"\xfe")


def _c_models():
    """The stand-alone C models (tools/stm32l0/c, built with zig), or the reason they are not usable."""
    try:
        from tools.stm32l0 import cbus
        return cbus.standalone(), ""
    except Exception as e:                        # noqa: BLE001 (no zig, no compiler: skip)
        return None, f"{type(e).__name__}: {e}"


class CModelTests(unittest.TestCase):
    """The C models (tools/stm32l0/c/stm32l0.c) give the same answers and the same state as the Python
    ones (tools/stm32l0/bus.py) for the same random accesses (tools/stm32l0/equiv.py)."""

    def test_same_as_python(self):
        L, why = _c_models()
        if L is None:
            self.skipTest(why)
        from tools.stm32l0 import equiv
        for seed in (1, 2, 3):
            self.assertEqual(equiv.run(15_000, seed, L), [], f"seed {seed}")

    def test_round_trip_of_a_fresh_bus(self):
        L, why = _c_models()
        if L is None:
            self.skipTest(why)
        from tools.stm32l0 import bus as B
        from tools.stm32l0 import cbus, equiv
        c = cbus.CBus(L)
        self.assertEqual(equiv.state(c.to_py()), equiv.state(B.Bus()))


if __name__ == "__main__":
    unittest.main()
