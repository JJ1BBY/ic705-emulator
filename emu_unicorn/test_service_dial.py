# SPDX-License-Identifier: GPL-2.0-only
"""The emulator service's dial command (D-5b): it turns the dial on the same
path as emu_unicorn.dials.Dials: MULTI one step = one full quadrature cycle on port 8
bits 10/11 (A first going up), back at rest; MAIN adds to its counter."""
import unittest

from emu_unicorn.service import Service


class _Ports:
    def __init__(self):
        self.inputs = [0] * 12


class _Bus:
    def __init__(self):
        self.ports = _Ports()
        self.mem = {0xFCFF0386: 10}

    def _get(self, addr, n):
        return self.mem[addr]

    def _put(self, addr, n, v):
        self.mem[addr] = v


class _Machine:
    def __init__(self):
        self.bus = _Bus()


class DialCommandTests(unittest.TestCase):
    def setUp(self):
        self.s = Service()
        self.s.m = _Machine()
        self.seen = []
        self.s._run_ms = lambda ms: self.seen.append((self.s.m.bus.ports.inputs[8] >> 10 & 3, ms))

    def test_multi_up_one_step(self):
        self.s.cmd_dial({"name": "MULTI", "steps": 1, "after_ms": 100})
        # at rest (both high), then A falls first: (A, B) = (0, 1), (0, 0), (1, 0), (1, 1)
        self.assertEqual([v for v, _ in self.seen], [3, 2, 0, 1, 3, 3])
        self.assertEqual(self.seen[-1][1], 100.0)

    def test_multi_down_keeps_phase(self):
        self.s.cmd_dial({"name": "MULTI", "steps": -1})
        self.assertEqual([v for v, _ in self.seen], [3, 1, 0, 2, 3, 3])
        self.seen.clear()
        self.s.cmd_dial({"name": "MULTI", "steps": 1})   # no new rest step: the phase is kept
        self.assertEqual([v for v, _ in self.seen], [2, 0, 1, 3, 3])

    def test_main_counter(self):
        self.s.cmd_dial({"name": "MAIN", "steps": 5})
        self.assertEqual(self.s.m.bus.mem[0xFCFF0386], 15)


class _Panel:
    def __init__(self):
        self.down = []

    def press_key(self, row, bit):
        self.down.append((row, bit))

    def release_keys(self):
        self.down.clear()


class _Touch:
    pressed = None

    def touch(self, x, y):
        self.pressed = (x, y)

    def release(self):
        self.pressed = None


class _Gps:
    fix, lat, lon, date, start_seconds, seconds = True, 0.0, 0.0, (1, 1, 26), 0, 100


class HoldAndGpsCommandTests(unittest.TestCase):
    """key_down / key_up, touch_down / touch_up: the two halves of key and touch,
    with no emulated time in them; gps with a date and time."""

    def setUp(self):
        self.s = Service()
        self.s.m = m = _Machine()
        m.bus.panel, m.bus.touch, m.bus.gps = _Panel(), _Touch(), _Gps()
        m.bus.adc = type("_Adc", (), {"values": [1023] * 8})()
        self.ran = []
        self.s._run_ms = self.ran.append

    def test_key_down_and_up(self):
        from emu_unicorn.service import KEYS, LADDER_IDLE, MIC
        b = self.s.m.bus
        self.s.cmd_key_down({"name": "QUICK"})
        self.assertEqual(b.panel.down, [KEYS["QUICK"]])          # still down
        self.s.cmd_key_down({"name": "MIC_UP"})
        self.assertEqual(b.adc.values[6], MIC["MIC_UP"])
        self.s.cmd_key_up({})
        self.assertEqual((b.panel.down, b.adc.values[6]), ([], LADDER_IDLE))
        self.assertEqual(self.ran, [])                            # no emulated time passed
        with self.assertRaises(RuntimeError):
            self.s.cmd_key_down({"name": "NOSUCH"})
        self.s.cmd_key({"name": "MENU", "ms": 150})               # the whole press, as before
        self.assertEqual((self.ran, b.panel.down), ([150.0], []))

    def test_touch_down_and_up(self):
        t = self.s.m.bus.touch
        self.s.cmd_touch_down({"x": 118, "y": 40})
        self.assertEqual(t.pressed, (118, 40))
        self.s.cmd_touch_up({})
        self.assertIsNone(t.pressed)
        self.assertEqual(self.ran, [])

    def test_gps_time(self):
        g = self.s.m.bus.gps
        r = self.s.cmd_gps({"lat": 35.5, "lon": 138.25})          # without utc: the clock is not touched
        self.assertEqual((r, g.date, g.start_seconds), ({"fix": True, "lat": 35.5, "lon": 138.25}, (1, 1, 26), 0))
        self.s.cmd_gps({"utc": [2026, 12, 4, 5, 30, 10]})
        self.assertEqual(g.date, (4, 12, 26))
        self.assertEqual(g.seconds + g.start_seconds, 5 * 3600 + 30 * 60 + 10)   # the next sentence's time
        with self.assertRaises(RuntimeError):
            self.s.cmd_gps({"utc": [2026, 13, 4, 5, 30, 10]})


if __name__ == "__main__":
    unittest.main()
