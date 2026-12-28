"""tools/rza1h/board7300.py: the IC-7300 wiring, and that the IC-705 Bus keeps its own.

Run:  py -3.14 -m unittest tests.test_board7300   (from the repo root)
"""

from __future__ import annotations

import datetime
import unittest

from tools.rza1h import board7300 as B
from tools.rza1h import machine as M
from tools.rza1h import rzabus
from tools.rza1h.board7300 import Bus7300, SCIF_RXI, SCIF_TXI

try:
    rzabus.load()
    HAVE_DLL = True
except (OSError, AttributeError):
    HAVE_DLL = False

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
        self.assertEqual(b.ports.level(2) & 0x8000, 0)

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


RIIC1, IRQRR, SECOND = 0xFCFEE400, 0xFCFEF804, 32_000_000


def wire(*bcd: int) -> bytes:
    """BCD bytes as they go over the bus: the lowest bit first."""
    return bytes(int(f"{b:08b}"[::-1], 2) for b in bcd)


class Clocks:
    """The clock chip, as the program reaches it: through RIIC1's registers. On a bus made by make()."""
    in_c = False

    def make(self) -> Bus7300:
        b = Bus7300()
        if self.in_c:
            self.cb = rzabus.CBus([(base, size) for base, size, _ in b.windows])
            self.cb.attach(b)
            self.cb.refresh_hooks()          # (the slice loop does this before every run)
        return b

    @staticmethod
    def put(b, addr: int, *data: int) -> None:
        b.write(0, RIIC1 + 0x04, 4, 0x02)                     # CR2: start
        for v in (addr << 1, *data):
            b.write(0, RIIC1 + 0x3C, 4, v)
            b.advance(M.Riic.BYTE_TICKS)
        b.write(0, RIIC1 + 0x04, 4, 0x08)                     # stop

    @staticmethod
    def get(b, addr: int, n: int, wait: int = M.Riic.BYTE_TICKS) -> bytes:
        b.write(0, RIIC1 + 0x04, 4, 0x02)
        b.write(0, RIIC1 + 0x3C, 4, addr << 1 | 1)
        b.advance(M.Riic.BYTE_TICKS)
        b.read(0, RIIC1 + 0x40, 4)                            # the first read is a dummy
        got = bytearray()
        for _ in range(n):
            b.advance(wait)
            got.append(b.read(0, RIIC1 + 0x40, 4))
        b.write(0, RIIC1 + 0x04, 4, 0x08)
        return bytes(got)

    def time(self, b) -> bytes:
        return self.get(b, 0x32, 7)

    def to_the_next_second(self, b) -> None:
        b.advance(b.clock.next_at - b.ticks)

    def test_starts_at_a_time_that_can_be(self):
        b = self.make()
        self.assertEqual(self.time(b), wire(0x26, 0x01, 0x01, 5, 0, 0, 0))       # a Thursday (Saturday is 0)
        self.assertEqual(self.get(b, 0x30, 1), b"\x40")                           # 24 hours, no trouble
        self.assertEqual(self.get(b, 0x37, 1), b"\0")

    def test_carries(self):
        for now, then in (
                ((0x26, 0x03, 0x04, 4, 0x07, 0x08, 0x09), (0x26, 0x03, 0x04, 4, 0x07, 0x08, 0x10)),
                ((0x26, 0x03, 0x04, 4, 0x07, 0x08, 0x59), (0x26, 0x03, 0x04, 4, 0x07, 0x09, 0x00)),
                ((0x26, 0x03, 0x04, 4, 0x09, 0x59, 0x59), (0x26, 0x03, 0x04, 4, 0x10, 0x00, 0x00)),
                ((0x26, 0x03, 0x04, 4, 0x11, 0x59, 0x59), (0x26, 0x03, 0x04, 4, 0x52, 0x00, 0x00)),   # afternoon: 0x40
                ((0x26, 0x03, 0x06, 6, 0x23, 0x59, 0x59), (0x26, 0x03, 0x07, 0, 0x00, 0x00, 0x00)),   # the week's end
                ((0x26, 0x04, 0x30, 5, 0x23, 0x59, 0x59), (0x26, 0x05, 0x01, 6, 0x00, 0x00, 0x00)),
                ((0x27, 0x02, 0x28, 1, 0x23, 0x59, 0x59), (0x27, 0x03, 0x01, 2, 0x00, 0x00, 0x00)),
                ((0x28, 0x02, 0x28, 2, 0x23, 0x59, 0x59), (0x28, 0x02, 0x29, 3, 0x00, 0x00, 0x00)),   # a leap year
                ((0x28, 0x02, 0x29, 3, 0x23, 0x59, 0x59), (0x28, 0x03, 0x01, 4, 0x00, 0x00, 0x00)),
                ((0x26, 0x12, 0x31, 5, 0x23, 0x59, 0x59), (0x27, 0x01, 0x01, 6, 0x00, 0x00, 0x00)),
                ((0x99, 0x12, 0x31, 5, 0x23, 0x59, 0x59), (0x00, 0x01, 0x01, 6, 0x00, 0x00, 0x00))):
            with self.subTest(now=bytes(now).hex()):
                b = self.make()
                self.put(b, 0x32, *wire(*now))
                self.to_the_next_second(b)
                self.assertEqual(self.time(b), wire(*then))
                self.assertLess(b.clock.now.year, 2100)       # (its 00 is a leap year)

    def test_goes_on_a_minute_a_minute(self):
        b = self.make()
        for minute in (1, 2, 3):
            for _ in range(60):
                b.advance(SECOND)
            self.assertEqual(self.time(b)[5], wire(minute)[0])
        b.advance(2 * 3600 * SECOND)                          # one long step: nothing is lost
        self.assertEqual(self.time(b), wire(0x26, 0x01, 0x01, 5, 0x02, 0x03, 0x00))

    def test_a_value_that_cannot_be(self):
        b = self.make()
        self.put(b, 0x32, *b"\xff" * 7)
        self.assertEqual(self.time(b), wire(0x00, 0x01, 0x01, 0, 0, 0, 0))
        self.put(b, 0x32, *wire(0x27, 0x02, 0x29, 1, 0x24, 0x60, 0x5A))
        self.assertEqual(self.time(b), wire(0x27, 0x02, 0x01, 1, 0, 0, 0))
        self.put(b, 0x32, *wire(0x30, 0x05))                  # cut short: nothing is set
        self.assertEqual(self.time(b)[:3], wire(0x27, 0x02, 0x01))

    def test_the_time_does_not_change_while_it_is_read(self):
        b = self.make()
        self.put(b, 0x32, *wire(0x26, 0x12, 0x31, 5, 0x23, 0x59, 0x59))
        self.assertEqual(self.get(b, 0x32, 7, wait=SECOND), wire(0x26, 0x12, 0x31, 5, 0x63, 0x59, 0x59))

    def test_hours_minutes_and_seconds_alone(self):
        b = self.make()
        self.put(b, 0x33, *wire(0x21, 0x43, 0x05))
        self.assertEqual(self.get(b, 0x33, 3), wire(0x61, 0x43, 0x05))
        self.assertEqual(self.time(b)[:4], wire(0x26, 0x01, 0x01, 5))

    def test_the_line_once_a_second_when_asked_for(self):
        b = self.make()
        flag = lambda: b.read(0, IRQRR, 2) >> 1 & 1
        b.advance(2 * SECOND)
        self.assertEqual(flag(), 0)                           # not asked for yet
        self.put(b, 0x31, 0x08)
        self.put(b, 0x35, 0x80)
        for _ in range(3):
            self.to_the_next_second(b)
            self.assertEqual(flag(), 1)
            b.write(0, IRQRR, 2, 0)                           # the program takes it
            self.assertEqual(flag(), 0)
            b.advance(SECOND // 2)
            self.assertEqual(flag(), 0)

    def test_registers_and_reset(self):
        b = self.make()
        for addr, v in ((0x31, 0x08), (0x35, 0x80), (0x36, 0x11), (0x37, 0x5C)):
            self.put(b, addr, v)
            self.assertEqual(self.get(b, addr, 1), bytes((v,)))
        self.put(b, 0x30, 0xC0)
        self.assertEqual(self.time(b), wire(0x00, 0x01, 0x01, 0, 0, 0, 0))
        self.assertEqual([self.get(b, a, 1) for a in (0x30, 0x31, 0x35, 0x36, 0x37)], [b"\x40"] + [b"\0"] * 4)

    def test_a_reset_of_the_processor_leaves_the_clock(self):
        b = self.make()
        self.put(b, 0x37, 0x5C)
        self.put(b, 0x32, *wire(0x26, 0x03, 0x04, 4, 0x07, 0x08, 0x09))
        b.advance(SECOND * 3 // 4)
        n = self.make()
        n.carry_over(b)
        n.advance(SECOND // 4 - 1)
        self.assertEqual(n.clock.now.second, 9)
        n.advance(1)
        self.assertEqual((self.time(n), self.get(n, 0x37, 1)), (wire(0x26, 0x03, 0x04, 4, 0x07, 0x08, 0x10), b"\x5c"))


class ClockPythonBus(Clocks, unittest.TestCase):
    pass


@unittest.skipUnless(HAVE_DLL, "rzabus.dll is not built (.venv/Scripts/python -m tools.rza1h.rzabus)")
class ClockCBus(Clocks, unittest.TestCase):
    in_c = True


class ClockSnapshots(unittest.TestCase):
    def test_a_snapshot_keeps_the_time(self):
        try:
            import dill
        except ImportError:
            self.skipTest("dill not installed (it is in the emulator's venv)")
        b = Bus7300()
        b.clock._set(datetime.datetime(2027, 5, 6, 7, 8, 9), 5)
        c = dill.loads(dill.dumps(b))
        c.ensure_models()
        c.advance(SECOND)
        self.assertEqual(c.clock.now, datetime.datetime(2027, 5, 6, 7, 8, 10))
        self.assertIs(c.riic[1].targets.chip, c.clock)

    def test_an_older_snapshot_gets_a_clock(self):
        from tools.rza1h.peers import I2cTargets
        b = Bus7300()
        b.riic[1].targets = I2cTargets()                      # as it was: every address a store of 0xFF
        Clocks.put(b, 0x30, 0xC0)
        Clocks.put(b, 0x31, 0x08)
        Clocks.put(b, 0x35, 0x80)
        del b.clock
        b.ensure_models()
        self.assertEqual(Clocks.get(b, 0x32, 7), wire(0x26, 0x01, 0x01, 5, 0, 0, 0))
        b.advance(SECOND)
        self.assertTrue(b.read(0, IRQRR, 2) & 2)              # the line it was asked for before
        self.assertIsInstance(b.riic[1].targets, B.ClockTargets)


if __name__ == "__main__":
    unittest.main()
