"""The IC-9700's board (tools/rza1h/board9700.py): its partners answer as tools/rza1h/board9700.py
says, on the Python bus and on the C one. The "program" here is made up: version texts of no
real radio, in the forms the board looks for (tests/made_up_program.py)."""
from __future__ import annotations

import pickle
import unittest

from tests import made_up_program as made
from tools.rza1h import board9700 as B
from tools.rza1h import rzabus
from tools.rza1h.board import BoardBus, version_value
from tools.rza1h.board7300 import Bus7300
from tools.rza1h.peers import eeprom_physical
from tools.rza1h.program_form import PROGRAM

try:
    rzabus.load()
    HAVE_DLL = True
except (OSError, AttributeError):
    HAVE_DLL = False

TEXTS = made.IC9700_TEXTS
PLACES = {part: PROGRAM + at for part, at in made.IC9700_PLACES.items()}
SCIF3, SCIF4 = 0xE8009800 - 0x1000, 0xE8009000          # 0xE8007000 + 0x800 n


class Boards:
    """The tests, on a bus made by make()."""
    in_c = False

    def make(self, texts=TEXTS) -> B.Bus9700:
        b = B.Bus9700()
        self.ram = bytearray(0x00A00000)
        program = made.ic9700(texts)
        self.ram[PROGRAM - 0x20000000:PROGRAM - 0x20000000 + len(program)] = program
        b.mem_read = lambda a, n: bytes(self.ram[a - 0x20000000:a - 0x20000000 + n])
        b.mem_write = lambda a, d: self.ram.__setitem__(slice(a - 0x20000000, a - 0x20000000 + len(d)), d)
        if self.in_c:
            self.cb = rzabus.CBus([(base, size) for base, size, _ in b.windows])
            self.cb.attach(b)
            self.cb.refresh_hooks()          # (the slice loop does this before every run)
        return b

    @staticmethod
    def rd(b, a, n=1):
        return b.read(0, a, n)

    @staticmethod
    def wr(b, a, v, n=1):
        b.write(0, a, n, v)

    def configure(self, b) -> None:
        """The program's five steps of the FPGA's configuration."""
        rd, wr = self.rd, self.wr
        wr(b, B.CS2 + 2, 0x11)
        self.assertEqual(rd(b, B.CS2 + 8) & 0x38, 0x10)
        wr(b, B.CS2 + 2, 0x10)
        self.assertEqual(rd(b, B.CS2 + 8) & 0x10, 0)
        wr(b, B.CS2 + 2, 0x11)
        self.assertEqual(rd(b, B.CS2 + 8) & 0x38, 0x10)
        wr(b, B.CS2 + 0xC, 0x40)
        self.assertEqual(rd(b, B.CS2 + 8) & 0x38, 0x30)
        wr(b, B.CS2 + 0xC, 0)
        self.assertEqual(rd(b, B.CS2 + 8) & 0x38, 0x38)

    def test_fpga_configuration_and_versions(self):
        b = self.make()
        self.assertEqual(self.rd(b, B.CS1 + 0x7EC, 4), 0)
        self.configure(b)
        self.assertEqual(self.rd(b, B.CS1 + 0x7F0, 4) & 0xFFFFFF, version_value("6.78") & 0xFFFFFF)
        self.assertEqual(self.rd(b, B.CS1 + 0x7EC, 4).to_bytes(4, "little"), TEXTS["fpga_id"])
        for n in (1, 7, 16, 35):
            self.wr(b, B.CS1 + 0x73C, n, 4)
            self.assertEqual(self.rd(b, B.CS1 + 0x7E8, 4), n & 15)
        self.wr(b, B.CS1 + 0x400, 0x1234, 4)                     # a setting: stored, nothing else
        self.assertEqual(self.rd(b, B.CS1 + 0x740, 4), 0)
        self.wr(b, B.CS2 + 2, 0)                                 # configured again from the start
        self.assertEqual(self.rd(b, B.CS2 + 8) & 0x38, 0)

    def test_inputs_that_look_like_requests_stay_quiet(self):
        b = self.make()
        for off, rest in ((4, 0x0C), (6, 0)):
            for v in (0xFF, 0x02, 0x0F):
                self.wr(b, B.CS2 + off, v)
                self.assertEqual(self.rd(b, B.CS2 + off), rest)
        self.configure(b)
        self.assertEqual(b.panel.status[51] & 3, 3)              # low = active
        self.assertEqual((b.front.table[16] & 1, b.front.table[17]), (0, 0))
        self.assertEqual(b.panel.status[15:39], bytes(24))

    def test_front_unit(self):
        b = self.make()
        for v in b"\xfe\xf0\xfd":
            self.wr(b, SCIF4 + 0x0C, v)
        got = self.receive(b, SCIF4, 3)
        self.assertEqual(got, b"\xfe\xf0\xfd")
        for v in b"\xfe\x00\xfd":
            self.wr(b, SCIF4 + 0x0C, v)
        got = self.receive(b, SCIF4, 35)
        self.assertEqual((got[:2], got[-1:]), (b"\xfe\x00", b"\xfd"))
        self.assertEqual(got[2 + 7:2 + 13], b"912000")
        self.assertEqual(got[2 + 19], 1, "not touched")

    def receive(self, b, base, n) -> bytes:
        out = bytearray()
        for _ in range(40 * n):
            b.advance(3000)
            while self.rd(b, base + 0x1C, 2) & 0x1F:
                out.append(self.rd(b, base + 0x14))
            if len(out) >= n:
                break
        return bytes(out)

    def pin(self, b, port, bit) -> int:
        return self.rd(b, 0xFCFE3200 + 4 * port, 2) >> bit & 1

    def out(self, b, port, bit, v) -> None:
        self.wr(b, 0xFCFE3800 + 4 * port, 1 << (16 + bit), 4)    # PMSR: an output
        self.wr(b, 0xFCFE3100 + 4 * port, 1 << (16 + bit) | v << bit, 4)

    def test_sub_cpu_link(self):
        b = self.make()
        self.configure(b)
        self.out(b, 5, 5, 1)
        self.out(b, 5, 3, 1)
        b.panel.period = 0                                       # no reports by itself here
        b.advance(1)
        self.wr(b, SCIF3 + 0x08, 0x20, 2)
        self.assertEqual(self.pin(b, 0, 5), 1)
        self.out(b, 5, 5, 0)                                     # the request ...
        self.assertEqual(self.pin(b, 0, 5), 0)                   # ... is answered on the other port
        for v in b"\xfc\x00\x01\xfe":
            self.wr(b, SCIF3 + 0x0C, v)
        b.advance(1000)
        self.assertEqual((self.pin(b, 0, 5), self.pin(b, 5, 4)), (1, 0), "frame taken, a report is ready")
        self.out(b, 5, 5, 1)
        self.out(b, 5, 3, 0)                                     # the window
        self.wr(b, SCIF3 + 0x08, 0x50, 2)
        got = self.receive(b, SCIF3, 55)
        self.assertEqual((got[:2], got[-1:], len(got)), (b"\xfc\x00", b"\xfe", 55))
        self.assertEqual(got[2:5], b"\x11\x22\x33")
        self.assertEqual(got[5:11], b"834X00")
        self.assertEqual(self.pin(b, 5, 4), 1)

    def test_dv_dsp(self):
        b = self.make()
        d = b.dvdsp
        self.assertEqual(self.rd(b, B.CS2 + 0xA), 0)
        self.wr(b, B.CS2 + 0xC, 0x80)                            # it may start: it says its version by itself
        self.assertEqual(self.rd(b, B.CS2 + 0xA), 2)
        got = bytes(d.byte(0, 0xFF) for _ in range(23))
        self.assertEqual((got[0], got[1], got[10:18], got[-1]), (22, 0, b"7.56-000", 0xFF))
        self.assertEqual(self.rd(b, B.CS2 + 0xA), 0)
        for ask, says in ((0x12, 0), (0x11, 1), (0x10, 0)):      # the transmit state: the IC-705's answer
            for v in (3, 1, ask, 0xFF):
                d.byte(0, v)
            self.assertEqual(self.rd(b, B.CS2 + 0xA), 2)
            self.assertEqual(bytes(d.byte(0, 0xFF) for _ in range(5)), bytes([4, 2, says, 0, 0xFF]))
            self.assertEqual(self.rd(b, B.CS2 + 0xA), 0)
        for v in b"\x03\x02\x10\xff":                            # command 2: no answer
            d.byte(0, v)
        self.assertEqual((bytes(d.out), self.rd(b, B.CS2 + 0xA)), (b"", 0))

    def test_eeprom_on_both_drivers(self):
        b = self.make()
        self.assertIs(b.riic[0].targets, b.i2c1.targets)
        for dev in range(0x50, 0x54):
            self.assertEqual(b.riic[0].targets.pointer_bytes[dev], 2)
        self.assertEqual(eeprom_physical(0x3FCC0), (0x53, 0xFE40))

    def test_power_key_and_pins(self):
        b = self.make()
        self.assertEqual([self.pin(b, *p) for p in ((4, 11), (1, 5), (1, 6), (1, 4), (0, 5), (5, 4))], [1] * 6)
        b.power_key(hold_ticks=100)
        self.assertEqual(self.pin(b, 1, 5), 0)
        self.assertIn(37, b.gic.pending)
        self.assertTrue(self.rd(b, 0xFCFEF804, 2) >> 5 & 1)
        b.advance(200)
        self.assertEqual(self.pin(b, 1, 5), 1)
        b.power_key(hold_ticks=1 << 60)
        b.advance(10_000_000)
        self.assertEqual(self.pin(b, 1, 5), 0)
        b.power_key_release()
        self.assertEqual(self.pin(b, 1, 5), 1)

    def test_clock(self):
        b = self.make()
        regs = b.riic[1].targets._mem(0x32)
        regs[0:7] = bytes((0x59, 0x59, 0x23, 1 << 6, 0x28, 0x02, 0x28))      # 2028-02-28 (leap year) 23:59:59
        b.advance(32_000_000)
        self.assertEqual(bytes(regs[0:7]), bytes((0, 0, 0, 1 << 2, 0x29, 0x02, 0x28)))
        self.assertTrue(self.rd(b, 0xFCFEF804, 2) >> 4 & 1)

    def test_ready_registers(self):
        b = self.make()
        self.assertEqual(self.rd(b, 0x3FEFB048, 4) & 1, 1)
        self.wr(b, 0xE8203400, 3, 4)
        self.assertEqual(self.rd(b, 0xE8203400, 4) & 3, 0)
        first = self.rd(b, 0x3FFFC054, 4)
        b.advance(64 * 5)
        self.assertNotEqual(self.rd(b, 0x3FFFC054, 4), first)
        self.wr(b, 0xFCFE0034, 0x40)
        self.assertEqual(self.rd(b, 0xFCFE0044), 0x40)

    def test_dma_channel_0_waits_for_ever(self):
        b = self.make()
        for n, base in ((0, 0xE8200000), (6, 0xE8200180)):
            self.wr(b, base, 0x20001000, 4)
            self.wr(b, base + 4, 0x20002000 + 0x100 * n, 4)
            self.wr(b, base + 8, 16, 4)
            self.ram[0x1000:0x1010] = b"0123456789abcdef"
            self.wr(b, base + 0x28, 1, 4)
        self.assertEqual((bytes(self.ram[0x2000:0x2010]), bytes(self.ram[0x2600:0x2610])),
                         (bytes(16), b"0123456789abcdef"))
        self.assertNotIn(41, b.gic.pending)

    def test_a_gps_receiver_at_the_data_jack(self):
        b = self.make()
        base = b.scif[5].base
        self.wr(b, base + 0x08, 0x10, 2)                          # SCSCR RE
        second = 32_000_000
        b.advance(3 * second)
        self.assertEqual((b.gps.sent, bytes(b.scif[5].rx), len(b.scif[5].paced())), (0, b"", 0))   # not plugged in
        b.gps.lat, b.gps.lon = 12.5, -34.25
        b.gps.plug()
        b.advance(second // 2)
        self.assertEqual(b.gps.sent, 0)
        b.advance(second // 2 + 1)
        want = b"$GPRMC,000001.00,A,1230.0000,N,03415.0000,W,"
        self.assertEqual((b.gps.sent, self.receive(b, base, len(want))), (1, want))
        b.gps.plug(False)
        b.advance(3 * second)
        self.assertEqual(b.gps.sent, 1)

    def test_another_program_is_an_error(self):
        b = self.make({**TEXTS, "front": b"garbage!"})
        with self.assertRaisesRegex(ValueError, "0 places .* front CPU"):
            B.expected_version(b, "front")
        b = self.make({**TEXTS, "dv": b"garbage!"})
        with self.assertRaisesRegex(ValueError, "0 places .* row of version texts"):
            B.expected_version(b, "sub")

    def test_the_places_are_found(self):
        b = self.make()
        self.assertEqual({part: B.address_of(b, part) for part in PLACES}, PLACES)
        at = PROGRAM - 0x20000000 + 0x7000                     # a second text of the front CPU's kind
        self.ram[at:at + 9] = b"5.55-000\0"
        self.ram[at - 0x10:at - 0xC] = made.address(0, 0, 0x10).to_bytes(4, "little")
        with self.assertRaisesRegex(ValueError, "2 places .* front CPU"):
            B.address_of(b, "front")

    def test_snapshot(self):
        b = self.make()
        self.configure(b)
        b.advance(1000)
        b.mem_read = b.mem_write = None
        import dill
        c = dill.loads(dill.dumps(b))
        self.assertIsInstance(c, B.Bus9700)
        self.assertEqual((c.board, c.cpld.conf, c.panel.status), ("ic9700", 2, b.panel.status))


class PythonBus(Boards, unittest.TestCase):
    pass


@unittest.skipUnless(HAVE_DLL, "rzabus.dll is not built (.venv/Scripts/python -m tools.rza1h.rzabus)")
class CBus(Boards, unittest.TestCase):
    in_c = True

    def test_the_link_runs_in_c(self):
        b = self.make()
        self.assertEqual((type(b.panel).__name__, type(b.panel_hs).__name__), ("CPanel", "CHs"))


class Tables(unittest.TestCase):
    def test_each_radio_has_its_own_class(self):
        self.assertEqual((Bus7300.board, B.Bus9700.board), ("ic7300", "ic9700"))
        self.assertTrue(issubclass(B.Bus9700, BoardBus))
        self.assertEqual(len(Bus7300().windows) + 2, len(B.Bus9700().windows))
        self.assertEqual(pickle.loads(pickle.dumps(B.IC9700.power_key)), (1, 5, 5))


if __name__ == "__main__":
    unittest.main()
