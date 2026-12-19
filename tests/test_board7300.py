"""tools/rza1h/board7300.py: the IC-7300 wiring, and that the IC-705 Bus keeps its own.

Run:  py -3.14 -m unittest tests.test_board7300   (from the repo root)
"""

from __future__ import annotations

import unittest

from tools.rza1h import machine as M
from tools.rza1h.board7300 import Bus7300, SCIF_RXI, SCIF_TXI

IC705_PARTNERS = ("panel", "panel_hs", "subcpu", "gps", "dspver", "dvdsp", "touch", "i2c_bus0", "riic0", "riic1")


class Board7300(unittest.TestCase):
    def test_no_ic705_partners(self):
        b = Bus7300()
        for name in IC705_PARTNERS:
            self.assertFalse(hasattr(b, name), name)
        self.assertEqual(sorted(b.riic), [1, 2])
        self.assertEqual(b.riic[2].BASE, 0xFCFEE800)
        self.assertEqual(b.riic[2].IRQ[6], 205)           # TEI2 (manual table 7.3)
        self.assertEqual(len(b.scif), 8)
        self.assertEqual((SCIF_RXI[2], SCIF_TXI[4], SCIF_RXI[7]), (231, 240, 251))
        self.assertEqual(b.board, "ic7300")

    def test_pins_start_high(self):
        b = Bus7300()
        want = [0xFFFF] * 12
        want[2] &= ~0x8000                                    # P2_15 low: no transmit request
        self.assertEqual(b.ports.inputs, want)               # not the IC-705's P5_4 / P3_9 / P5_5 / P5_1
        self.assertFalse(hasattr(b, "send_line"))             # no transmit control in the emulator

    def test_power_key(self):
        b = Bus7300()
        b.power_key(hold_ticks=1000)
        self.assertEqual(b.ports.level(1) & 0x80, 0)          # P1_7 low while held
        self.assertIn(39, b.gic.pending)                      # IRQ7
        self.assertTrue(b._get(0xFCFEF804, 2) & 0x80)         # IRQRR bit 7
        b.advance(999)
        self.assertEqual(b.ports.level(1) & 0x80, 0)
        b.advance(1)
        self.assertEqual(b.ports.level(1) & 0x80, 0x80)       # released

    def test_sync_rx(self):
        b = Bus7300()
        base = b.scif[5].base
        b.write(0, base + 0x08, 2, 0x10)                      # RE in asynchronous mode: nothing
        self.assertEqual(len(b.scif[5].rx), 0)
        b.write(0, base + 0x08, 2, 0)
        b.write(0, base + 0x00, 2, 0x80)                      # clock-synchronous
        b.write(0, base + 0x08, 2, 0x50)                      # RE (and RIE) on
        self.assertEqual(bytes(b.scif[5].rx), bytes((0x04, 0, 0, 0)))      # a type-2 value
        b.write(0, base + 0x08, 2, 0x50)                      # still on: no more bytes
        self.assertEqual(len(b.scif[5].rx), 4)
        self.assertEqual(len(b.sync_rx.log), 1)

    def test_front_link(self):
        from tools.rza1h.board7300 import front_frame
        self.assertEqual(front_frame(bytes((0x01, 0xFD, 0xFF))), bytes((0xFE, 0x01, 0xFF, 0x0D, 0xFF, 0x0F, 0xFD)))
        b = Bus7300()
        f = b.front
        self.assertEqual(f.table[19], 1)                      # touch panel not touched
        b.scif[3].tx.extend(b"\xfe\xf0\xfd")                  # the program's call
        f.update()
        self.assertEqual(bytes(b.scif[3].paced()), b"\xfe\xf0\xfd")
        b.scif[3].paced().clear()
        b.scif[3].tx.extend(b"\xfe\x01\x05\xfd")              # a position frame: answered with the table
        f.update()
        self.assertEqual(f.frames[-1], b"\x01\x05")
        self.assertEqual(bytes(b.scif[3].paced()), front_frame(b"\x00" + bytes(f.table)))

    def test_version_request(self):
        from tools.rza1h.board7300 import sync_word, version_value, rbit32
        self.assertEqual(rbit32(1), 0x80000000)
        v = version_value("9.87", 5)
        self.assertEqual(v >> 28, 0xF)
        self.assertEqual(v & 0xFFFFFF, (ord("9") << 16) | (ord("8") << 8) | ord("7"))
        b = Bus7300()
        mem = {0x1000: b"9.87"}
        b.mem_read = lambda a, n: mem[a][:n]
        b.sync_rx.version_addrs = {0: 0x1000}
        base = b.scif[5].base
        b.write(0, base + 0x00, 2, 0x80)                      # clock-synchronous
        b.scif[5].tx.extend(sync_word(0xE0000000))            # the program asks part 0
        answers = []
        for _ in range(4):
            b.write(0, base + 0x08, 2, 0x50)                  # RE on: one read
            answers.append(bytes(b.scif[5].rx)); b.scif[5].rx.clear()
            b.write(0, base + 0x08, 2, 0)
        self.assertEqual(b.sync_rx.commands, [0xE0000000])
        self.assertEqual(answers[2], sync_word(version_value("9.87")))
        self.assertEqual(answers[0], answers[3])              # before and after: the default answer
        mem[0x2000] = b"x.yz"                                 # not a version: not answered
        b.sync_rx.version_addrs[1] = 0x2000
        b.scif[5].tx.extend(sync_word(0xE0000001))
        b.write(0, base + 0x08, 2, 0x50)
        self.assertNotIn(1, b.sync_rx.versions)

    def test_watchdog_reset(self):
        b = Bus7300()
        asked = []
        b.wdt.on_reset = lambda: asked.append(b.ticks)
        b.write(0, 0xFCFE0004, 2, 0x5A5F)                     # RSTE
        b.write(0, 0xFCFE0002, 2, 0x5AFE)                     # count from 0xFE
        b.write(0, 0xFCFE0000, 2, 0xA57F)                     # watchdog mode, running, clock / 16384
        b.advance(16384)
        self.assertFalse(b.wdt.reset_requested)               # 0xFF: not over yet
        b.advance(16384)
        self.assertTrue(b.wdt.reset_requested)
        self.assertEqual(len(asked), 1)
        self.assertEqual(b.read(0, 0xFCFE0004, 2) & 0xC0, 0xC0)   # WOVF, RSTE

    def test_watchdog_interval_mode_never_resets(self):
        b = Bus7300()
        b.write(0, 0xFCFE0004, 2, 0x5A5F)
        b.write(0, 0xFCFE0002, 2, 0x5AFE)
        b.write(0, 0xFCFE0000, 2, 0xA53F)                     # TME but WT/IT = 0 (the standby wake-up use)
        b.advance(10_000_000)
        self.assertFalse(b.wdt.reset_requested)
        b.write(0, 0xFCFE0000, 2, 0x5A7F)                     # wrong key: ignored
        b.advance(10_000_000)
        self.assertFalse(b.wdt.reset_requested)

    def test_standby_acknowledge(self):
        b = Bus7300()
        b.write(0, 0xFCFE0034, 1, 0x01)                       # STBREQ2 bit 0
        self.assertEqual(b.read(0, 0xFCFE0044, 1), 0x01)      # STBACK2 answers at once

    def test_eeprom_two_byte_address(self):
        b = Bus7300()
        self.assertEqual(b.riic[2].targets.pointer_bytes.get(0x50), 2)

    def test_ic705_bus_unchanged(self):
        b = M.Bus()
        for name in IC705_PARTNERS:
            self.assertTrue(hasattr(b, name), name)
        self.assertEqual(len(b.scif), 5)
        self.assertEqual(M.Scif.RXI, {2: 231, 3: 235, 4: 239})   # class tables not touched

    def test_advance_and_snapshot(self):
        try:
            import dill                     # snapshots use dill (the models hold lambdas)
        except ImportError:
            self.skipTest("dill not installed (it is in the emulator's venv)")
        b = Bus7300()
        b.advance(100_000)
        c = dill.loads(dill.dumps(b))
        self.assertIsInstance(c, Bus7300)
        self.assertEqual(c.ticks, 100_000)
        c.ensure_models()
        c.advance(1000)
        self.assertEqual(c.ticks, 101_000)


if __name__ == "__main__":
    unittest.main()
