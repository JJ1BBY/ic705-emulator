# SPDX-License-Identifier: GPL-2.0-only
"""The busy-wait skip never treats a FIFO data register as a polled register.

    .venv/Scripts/python -m unittest emu_unicorn.test_fifo_poll

A read of SD_BUF0, an RSPI SPDR or a SCIF SCFRDR takes data out of a FIFO. The stop at a polled
register runs the reading instruction again; there, that dropped a word (the SD host read without
DMA, 32 equal words in a row: the opening picture's black pixels; notes/emulator.md).
"""

from __future__ import annotations

import unittest

from emu_unicorn.run import UnicornMachine


class FifoPoll(unittest.TestCase):
    def test_fifo_data_registers_are_not_polled(self):
        f = UnicornMachine._fifo_read
        for a in (0xE804E030, 0xE800C804, 0xE800E804, 0xE8007014, 0xE800A814):
            self.assertTrue(f(a), hex(a))
        for a in (0xE804E01E, 0xE800C803, 0xE8007010, 0xFCFF0305):          # status registers: polled
            self.assertFalse(f(a), hex(a))


if __name__ == "__main__":
    unittest.main()
