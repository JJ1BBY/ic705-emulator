# SPDX-License-Identifier: GPL-2.0-only
"""C-2.12: CPorts.level (the C arrays read once) gives Ports.level's value, with wires, pull-downs that
pull or release, pins that are outputs or inputs, and calls every pull-down function as line() does."""
from __future__ import annotations

import random
import unittest

from tools.rza1h import rzabus
from tools.rza1h.machine import Ports


class PortsLevel(unittest.TestCase):
    def test_same_as_python(self):
        avail, why = rzabus.available() if hasattr(rzabus, "available") else (True, "")
        if not avail:
            self.skipTest(why)
        from emu_unicorn.run import UnicornMachine
        from pathlib import Path
        flash = Path("work/705J140.flash.bin")
        if not flash.exists():
            self.skipTest("needs work/705J140.flash.bin")
        m = UnicornMachine(flash.read_bytes())
        p = m.bus.ports
        self.assertNotEqual(type(p), Ports, "the C ports are attached")
        rnd = random.Random(3)
        calls_c, calls_py = [], []
        state = {}

        def pd_for(key, log):
            return lambda: (log.append(key), state[key])[1]
        for n in range(12):
            for bit in rnd.sample(range(16), 3):
                if (n, bit) not in p.pull_downs:          # the machine's own pull-downs stay as they are
                    p.pull_downs[(n, bit)] = pd_for((n, bit), calls_c)
                    state[(n, bit)] = 1
        p.wires[(4, 2)] = (6, 5)
        for _ in range(300):
            for key in state:
                state[key] = rnd.randint(0, 1)
            n = rnd.randrange(12)
            a = m.bus._cbus.p_arr
            for k in range(3):
                for i in range(12):
                    a[k][i] = rnd.getrandbits(16)
            pdc = dict(p.pull_downs)
            got = p.level(n)
            for key, f in pdc.items():                  # the same functions, logging into calls_py
                if key in state:
                    p.pull_downs[key] = pd_for(key, calls_py)
            want = Ports.level(p, n)
            for key, f in pdc.items():
                p.pull_downs[key] = f
            self.assertEqual(got, want, (n, sorted(k for k in pdc if k[0] == n), [k for k in pdc if k[0] == n and k not in state]))
        self.assertEqual(calls_c, calls_py)


if __name__ == "__main__":
    unittest.main()
