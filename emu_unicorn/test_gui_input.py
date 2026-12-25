# SPDX-License-Identifier: GPL-2.0-only
"""The window's input queue (emu_unicorn/gui.py InputQueue): every click on the screen and every
key press reaches the machine as its own press and release, in order, held for at least the HOLD
of emulated time and with at least the GAP between two, also when the mouse goes up early, the
clicks come faster than that, or the emulation runs slow. No Unicorn and no window: a fake machine
and the worker's loop (Emulator.run: actions, then the timed ones, then a slice)."""

from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace

from emu_unicorn import gui, radio
from emu_unicorn.gui_firmware import board_of

P0 = gui.P0_HZ
SLICE = int(0.005 * P0)                 # about one Emulator slice (2e6 instructions) of bus ticks


class FakeEmu:
    """The parts of Emulator the window uses, with a machine that only counts its bus ticks and
    records what the touch screen and the keys see."""

    def __init__(self):
        self.actions, self.timed = [], []
        self.log = []
        bus = SimpleNamespace(ticks=0)
        bus.touch = SimpleNamespace(touch=lambda x, y: self.log.append((bus.ticks, "down", (x, y))),
                                    release=lambda: self.log.append((bus.ticks, "up", None)))
        bus.panel = SimpleNamespace(press_key=lambda r, c: self.log.append((bus.ticks, "kdown", (r, c))),
                                    release_keys=lambda: self.log.append((bus.ticks, "kup", None)))
        bus.adc = SimpleNamespace(values={})
        bus.ports = SimpleNamespace(inputs={3: 0xFFFF})
        self.board = board_of("ic705")
        self.r = radio.Radio(self.board.spec, SimpleNamespace(bus=bus))

    @property
    def m(self):
        return self.r.m if self.r is not None else None

    def takes_keys(self):
        return True

    def do(self, fn):
        self.actions.append(fn)

    def at(self, tick, fn):
        self.timed.append((tick, fn))

    def slice(self, ticks=SLICE):
        """One pass of Emulator.run: the queued actions, the timed ones that are due, a slice."""
        while self.actions:
            self.actions.pop(0)()
        m = self.m
        if m is None:                   # as Emulator.run: nothing timed runs while switched off
            return
        due = [t for t in self.timed if t[0] <= m.bus.ticks]
        self.timed = [t for t in self.timed if t[0] > m.bus.ticks]
        for _, fn in sorted(due, key=lambda t: t[0]):
            fn()
        m.bus.ticks += ticks

    def run(self, seconds, ticks=SLICE):
        for _ in range(int(seconds * P0 / ticks) + 1):
            self.slice(ticks)


def window(emu, long_press=False):
    w = object.__new__(gui.Window)
    w.emu, w.body = emu, SimpleNamespace(scale=1)
    w.long = SimpleNamespace(get=lambda: long_press)
    w.touches, w.key_presses = gui.input_queues(emu, emu.board)
    return w


def ev(kind, x=10, y=20):
    return SimpleNamespace(x=x, y=y, type=kind)


def presses(log, down="down", up="up"):
    """[(down tick, up tick, data)] from the log; also checks that downs and ups alternate."""
    out, cur = [], None
    for t, what, data in log:
        if what == down:
            assert cur is None, log
            cur = (t, data)
        elif what == up:
            assert cur is not None, log
            out.append((cur[0], t, cur[1]))
            cur = None
    assert cur is None, log
    return out


class InputQueueTests(unittest.TestCase):
    def check(self, got, n, hold, gap):
        self.assertEqual(len(got), n)
        for d, u, _ in got:
            self.assertGreaterEqual(u - d, int(hold * P0))
        for (d0, u0, _), (d1, u1, _) in zip(got, got[1:]):
            self.assertGreaterEqual(d1 - u0, int(gap * P0))

    def test_quick_clicks_are_all_kept_apart(self):
        """50 clicks, each 80 ms down and 80 ms apart (faster than HOLD + GAP), at 1x."""
        emu = FakeEmu()
        w = window(emu)
        for i in range(50):
            w.touch(ev(tk.EventType.ButtonPress, i, 2 * i))
            emu.run(0.08)
            w.untouch(ev(tk.EventType.ButtonRelease))
            emu.run(0.08)
        emu.run(10.0)
        got = presses(emu.log)
        self.check(got, 50, gui.TOUCH_HOLD, gui.TOUCH_GAP)
        self.assertEqual([g[2] for g in got], [(i, 2 * i) for i in range(50)])     # in order, where clicked

    def test_slow_emulation_drops_nothing(self):
        """At 3 % of 1x a click of 80 ms of real time is 2.4 ms emulated: both mouse events come
        between two slices. Each click must still be a press of TOUCH_HOLD, and 20 of them 20."""
        emu = FakeEmu()
        w = window(emu)
        for i in range(20):
            w.touch(ev(tk.EventType.ButtonPress))
            w.untouch(ev(tk.EventType.ButtonRelease))
            emu.slice(int(0.012 * P0))
        emu.run(10.0)
        self.check(presses(emu.log), 20, gui.TOUCH_HOLD, gui.TOUCH_GAP)

    def test_a_long_hold_stays_down(self):
        emu = FakeEmu()
        w = window(emu)
        w.touch(ev(tk.EventType.ButtonPress))
        emu.run(2.0)
        self.assertEqual([e[1] for e in emu.log], ["down"])     # still down while the mouse is
        w.touch(ev(tk.EventType.Motion, 99, 50))                 # dragging moves the finger
        emu.run(0.1)
        w.untouch(ev(tk.EventType.ButtonRelease))
        emu.run(1.0)
        self.assertEqual([e[1] for e in emu.log], ["down", "down", "up"])
        self.assertEqual(emu.log[1][2], (99, 50))
        self.assertGreaterEqual(emu.log[2][0] - emu.log[0][0], int(2.0 * P0))

    def test_long_press_mode(self):
        emu = FakeEmu()
        w = window(emu, long_press=True)
        w.touch(ev(tk.EventType.ButtonPress))
        w.untouch(ev(tk.EventType.ButtonRelease))
        emu.run(3.0)
        (d, u, _), = presses(emu.log)
        self.assertGreaterEqual(u - d, int(emu.board.long_press * P0))

    def test_keys_and_knob_pushes(self):
        """Key presses (and a knob's push, which is a key) the same way: KEY_HOLD, KEY_GAP."""
        emu = FakeEmu()
        w = window(emu)
        for i in range(20):
            w.press("push", "MULTI")
            emu.run(0.05)
            w.release("push", "MULTI")
            emu.run(0.05)
        emu.run(10.0)
        self.check(presses(emu.log, "kdown", "kup"), 20, gui.KEY_HOLD, gui.KEY_GAP)

    def test_switched_off_forgets_what_waits(self):
        emu = FakeEmu()
        w = window(emu)
        for _ in range(5):
            w.touch(ev(tk.EventType.ButtonPress))
            w.untouch(ev(tk.EventType.ButtonRelease))
        emu.slice()
        old, emu.r = emu.r, None        # switched off with clicks waiting
        emu.run(1.0)
        w.touches._tick()               # the queue's next look: it forgets them, no error
        self.assertEqual((w.touches.q, w.touches.cur), ([], None))
        w.touch(ev(tk.EventType.ButtonPress))       # a click while it is off is not kept for later
        w.untouch(ev(tk.EventType.ButtonRelease))
        emu.slice()
        while emu.actions:
            emu.actions.pop(0)()
        self.assertEqual(w.touches.q, [])
        emu.r, emu.timed = old, []
        n = len(emu.log)
        emu.run(1.0)
        self.assertEqual(len(emu.log), n)

    def test_a_new_machine_gets_only_its_own_presses(self):
        """Reset, or another firmware, with presses waiting: Emulator drops what was due, and the queue
        must not wait for it (keys would be dead) nor hand the old presses on."""
        emu = FakeEmu()
        w = window(emu)
        for i in range(3):
            w.press("key", ("VOX/BK-IN", "CALL/DR", "MENU")[i])
            w.release("key", "")
        emu.slice()
        first, new = emu.log, FakeEmu()
        emu.r, emu.timed, emu.log = new.r, [], new.log
        emu.run(1.0)
        self.assertEqual(emu.log, [])
        w.press("key", "QUICK")
        w.release("key", "QUICK")
        emu.run(1.0)
        self.assertEqual([g[2] for g in presses(emu.log, "kdown", "kup")], [(1, 1)])
        emu.board = object()            # another radio: this window's queue is not for it
        w.press("key", "EXIT")
        emu.run(1.0)
        self.assertEqual(len(emu.log), 2)


if __name__ == "__main__":
    unittest.main()
