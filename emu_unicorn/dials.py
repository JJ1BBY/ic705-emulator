# SPDX-License-Identifier: GPL-2.0-only
"""Turning the radio's dials in the emulated machine (used by emu_unicorn.gui and emu_unicorn.service)."""

from __future__ import annotations


class Dials:
    """The dials as port inputs: MAIN is a counter (MTU2), MULTI, AF and PBT are quadrature
    pairs on port 8. MULTI counts one step a full quadrature cycle, AF and PBT one a half
    cycle (A changing first = up)."""
    DIAL_BITS = {"MULTI": 10, "AF": 8, "PBT": 0}

    def __init__(self, m, run) -> None:
        self.m, self.run, self.phase = m, run, {}

    def dial(self, name: str, steps: int, after: float = 0.3) -> None:
        bus = self.m.bus
        if name == "MAIN":
            bus._put(0xFCFF0386, 2, (bus._get(0xFCFF0386, 2) + steps) & 0xFFFF)
            self.run(after)
            return
        lo = 1 << self.DIAL_BITS[name]
        mask = lo * 3
        cycle = ((1, 1), (0, 1), (0, 0), (1, 0))       # (A, B) going up: A changes first
        ports = bus.ports
        if name not in self.phase:                       # at rest: both high
            self.phase[name] = 0
            ports.inputs[8] = ports.inputs[8] | mask
            self.run(0.02)
        per = 4 if name == "MULTI" else 2
        for _ in range(abs(steps) * per):
            self.phase[name] = (self.phase[name] + (1 if steps > 0 else -1)) % 4
            a, b = cycle[self.phase[name]]
            ports.inputs[8] = (ports.inputs[8] & ~mask) | (a * lo) | (b * lo * 2)
            self.run(0.02)
        self.run(after)
