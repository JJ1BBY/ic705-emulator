# SPDX-License-Identifier: GPL-2.0-only
"""IC-7300 A/B sides in the emulator: the program's own side-mark
writer, then POWER held to switch off, the watchdog reset, and the boot from the other side; A -> B -> A.

Runs only with IC7300_EMU=1 and your own files (not in Git): the DAT (IC7300_DAT, default
work/ic7300/7300_143.dat; program 1.43: the addresses below are that version's) and an EEPROM after
the first start, work/ic7300/eeprom_after_init.bin (bootcheck7300 --save-eeprom).
About a minute on the development PC.

    IC7300_EMU=1 .venv/Scripts/python -m unittest emu_unicorn.test_ic7300_sides
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "ic7300"
DAT = Path(os.environ.get("IC7300_DAT") or WORK / "7300_143.dat")
EEPROM = WORK / "eeprom_after_init.bin"
SIDE_FLAG = 0x20390398            # 1 = side A, 0 = side B
STATE = 0x2039030F                # 1 = on, 2 = off
MAIN_SCREEN_GPU_WORDS = 9874      # GPU words at the main screen after power-on (bootcheck7300)


@unittest.skipUnless(os.environ.get("IC7300_EMU") == "1" and DAT.exists() and EEPROM.exists(),
                     "IC7300_EMU=1 and work/ic7300 files needed")
class SideSwitch(unittest.TestCase):
    def test_a_b_a(self):
        from tools.ic7300dat import format as F
        from emu_unicorn import run7300
        flash = F.main_flash_image(F.parse(DAT.read_bytes()), "ab", "a")
        m = run7300.machine(flash)
        m.bus.riic[2].targets.memory[0x50] = bytearray(EEPROM.read_bytes())
        m.after_reset.append(run7300.power_on_at_standby)        # POWER pressed again after each reset
        byte = lambda a: m.uc.mem_read(a, 1)[0]
        mark_is_version = lambda: (bytes(m.uc.mem_read(run7300.SIDE_MARK, 16))
                                   == bytes(m.uc.mem_read(run7300.VERSION_MARK, 16)))
        m.run(2_400_000_000)
        self.assertEqual((byte(SIDE_FLAG), byte(STATE)), (1, 1))
        for want, flag in (("b", 0), ("a", 1)):
            run7300.choose_side(m, want)
            self.assertEqual(mark_is_version(), want == "b")
            n = len(m.resets)
            m.bus.power_key(hold_ticks=32_000_000 * 3 // 2)        # POWER held 1.5 s: switch off
            for _ in range(60):
                m.run(100_000_000)
                if len(m.resets) > n and byte(STATE) == 1 and m.bus.gpu.total >= MAIN_SCREEN_GPU_WORDS:
                    break
            self.assertEqual(len(m.resets), n + 1, f"no watchdog reset after choosing {want}")
            self.assertEqual(m.resets[-1][1], 0x20029A9C)            # the off loop's reset for 0x20390306
            self.assertEqual((byte(SIDE_FLAG), byte(STATE)), (flag, 1), f"side {want}")
            self.assertGreaterEqual(m.bus.gpu.total, MAIN_SCREEN_GPU_WORDS)


if __name__ == "__main__":
    unittest.main()
