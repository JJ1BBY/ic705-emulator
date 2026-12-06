# SPDX-License-Identifier: GPL-2.0-only
"""C-1 test: two runs of the Python emulator from the same snapshot must be
identical at every cut (the mechanism behind emu_unicorn.compare).

Needs Unicorn, so it runs with the venv Python, not with the system Python
used for tests/ (which must stay Unicorn-free for the license boundary):

    .venv/Scripts/python -m unittest discover -s emu_unicorn -t . -v
"""
from __future__ import annotations

import argparse
import unittest
from pathlib import Path

from emu_unicorn import compare


class TestIdentical(unittest.TestCase):
    SNAP = Path("work/snap_main_now.bin")
    FLASH = Path("work/705J140.flash.bin")
    INSNS = 100_000_000
    EVERY = 10_000_000

    def _args(self) -> argparse.Namespace:
        return argparse.Namespace(snap=str(self.SNAP), boot=False,
                                  flash=str(self.FLASH), eeprom=None,
                                  spi4=None, insns=self.INSNS,
                                  every=self.EVERY)

    def test_two_runs_identical(self):
        """Run the emulator twice from the same snapshot and verify the
        dumps (registers, RAM hash, interrupt record, screen hashes,
        peripheral state hashes) are completely identical."""
        if not (self.SNAP.exists() and self.FLASH.exists()):
            self.skipTest("no snapshot/flash in work/")
        a = compare.run_dump(self._args())
        b = compare.run_dump(self._args())
        rc = compare.diff_dumps(a, b)
        self.assertEqual(rc, 0, "two runs from the same snapshot differ")


if __name__ == "__main__":
    unittest.main()
