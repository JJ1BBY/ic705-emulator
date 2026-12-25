"""Unit tests for peripheral models in tools/rza1h (no CPU emulator needed)."""

from __future__ import annotations

import unittest

from tools.rza1h.machine import Bus

PSR1, PM1 = 0xFCFE3104, 0xFCFE3304


class I2cMaster:
    """Bit-bangs P1_0 (SCL, push-pull via PSR1) and P1_1 (SDA, open drain via
    PM1 bit 1) the way the firmware does."""

    def __init__(self, bus: Bus):
        self.b = bus
        bus.write(0, PSR1, 4, 0x20000)            # SDA latch 0

    def scl(self, v):
        self.b.write(0, PSR1, 4, 0x10000 | v)

    def sda(self, v):
        self.b.write(0, PM1, 2, 0xFFFE if v else 0xFFFC)

    def rd(self):
        return (self.b.ports.level(1) >> 1) & 1

    def start(self):
        self.sda(1); self.scl(1); self.sda(0); self.scl(0)

    def stop(self):
        self.sda(0); self.scl(1); self.sda(1)

    def wbyte(self, x):
        for i in range(8):
            self.sda((x >> (7 - i)) & 1); self.scl(1); self.scl(0)
        self.sda(1); self.scl(1); ack = self.rd(); self.scl(0)
        return ack

    def rbyte(self, ack):
        self.sda(1)
        v = 0
        for _ in range(8):
            self.scl(1); v = v << 1 | self.rd(); self.scl(0)
        self.sda(0 if ack else 1); self.scl(1); self.scl(0); self.sda(1)
        return v


class I2cPeerTests(unittest.TestCase):
    def test_one_byte_pointer_write_then_read(self):
        b = Bus()
        m = I2cMaster(b)
        m.start()
        self.assertEqual([m.wbyte(x) for x in (0x90, 0x10, 0x55, 0x66)], [0, 0, 0, 0])
        m.stop()
        m.start(); m.wbyte(0x90); m.wbyte(0x10); m.start(); m.wbyte(0x91)
        self.assertEqual((m.rbyte(True), m.rbyte(False)), (0x55, 0x66))
        m.stop()
        self.assertEqual(b.i2c1.log[-1], (0x48, "R", b"\x55\x66"))

    def test_two_byte_pointer_eeprom_at_0x53(self):
        b = Bus()
        b.i2c1.memory[0x53] = bytearray(range(256)) * 256
        m = I2cMaster(b)
        m.start(); m.wbyte(0xA6); m.wbyte(0x12); m.wbyte(0x34); m.start(); m.wbyte(0xA7)
        self.assertEqual((m.rbyte(True), m.rbyte(False)), (0x34, 0x35))
        m.stop()
        self.assertEqual(b.i2c1.log[0], (0x53, "W", b"\x12\x34"))


RIIC0 = 0xFCFEE000


class RiicTests(unittest.TestCase):
    def test_write_then_read_shares_memory_with_bit_bang_bus(self):
        b = Bus()
        w = lambda off, v: b.write(0, RIIC0 + off, 4, v)
        w(0x04, 0x02)                                  # ST
        self.assertEqual(b.read(0, RIIC0 + 0x24, 4) & 0x84, 0x84)
        for x in (0xA6, 0x12, 0x34, 0xAB, 0xCD):       # 0x53 W, addr 0x1234, data
            w(0x3C, x)
        w(0x04, 0x08)                                  # SP
        self.assertEqual(b.i2c_bus0.log[-1], (0x53, "W", b"\x12\x34\xab\xcd"))
        # read it back over the bit-banged pins (P1_0 / P1_1 = RIIC0SCL / SDA)
        m = I2cMaster(b)
        m.start(); m.wbyte(0xA6); m.wbyte(0x12); m.wbyte(0x34); m.start(); m.wbyte(0xA7)
        self.assertEqual((m.rbyte(True), m.rbyte(False)), (0xAB, 0xCD))
        m.stop()
        # and through RIIC: the first DRR read is a dummy
        w(0x04, 0x02); w(0x3C, 0xA6); w(0x3C, 0x12); w(0x3C, 0x34)
        w(0x04, 0x04); w(0x3C, 0xA7)                   # RS, 0x53 R
        self.assertEqual(b.read(0, RIIC0 + 0x24, 4) & 0x20, 0)      # byte on the wire
        b.advance(b.riic0.BYTE_TICKS)
        self.assertEqual(b.read(0, RIIC0 + 0x24, 4) & 0x20, 0x20)
        got = [b.read(0, RIIC0 + 0x40, 4) for _ in range(3)]
        self.assertEqual(got[1:], [0xAB, 0xCD])


class EepromMappingTests(unittest.TestCase):
    def test_logical_to_physical(self):
        from tools.rza1h.peers import eeprom_physical
        self.assertEqual(eeprom_physical(0x3FCC0), (0x53, 0xFE40))   # version string read
        self.assertEqual(eeprom_physical(0x3FF70), (0x53, 0xFFB0))   # first read at boot
        self.assertEqual(eeprom_physical(0x3FF80), (0x51, 0xFFC0))
        self.assertEqual(eeprom_physical(0x3FFC0), (0x53, 0xFFC0))
        self.assertEqual(eeprom_physical(0x00000), (0x50, 0x0000))

    def test_write_logical_reads_back_over_the_bus(self):
        from tools.rza1h.peers import eeprom_write_logical
        b = Bus()
        eeprom_write_logical(b.i2c_bus0, 0x3FCC0, b"AB")
        m = I2cMaster(b)
        m.start(); m.wbyte(0xA6); m.wbyte(0xFE); m.wbyte(0x40); m.start(); m.wbyte(0xA7)
        self.assertEqual((m.rbyte(True), m.rbyte(False)), (0x41, 0x42))
        m.stop()


class PanelHandshakeTests(unittest.TestCase):
    def test_p7_9_acknowledges_each_request_write(self):
        b = Bus()
        psr7, ppr7 = 0xFCFE311C, 0xFCFE321C
        p79 = lambda: b.read(0, ppr7, 2) >> 9 & 1
        self.assertEqual(p79(), 1)
        b.write(0, psr7, 4, 0x08000000)                # P7_11 low: request
        self.assertEqual(p79(), 0)
        b.scif[3].tx += b"\xfc\x0c\x3f\xfe"             # the frame reaches the peer
        b.advance(1)
        self.assertEqual(p79(), 1)                     # released after the frame
        b.write(0, psr7, 4, 0x08000000)                # P7_11 written low again
        self.assertEqual(p79(), 0)
        b.write(0, psr7, 4, 0x08000800)                # P7_11 high
        self.assertEqual(p79(), 1)


class RspiTests(unittest.TestCase):
    def test_bytes_in_out_and_receive_interrupt(self):
        b = Bus()
        base = 0xE800E000                              # channel 3
        b.rspi[3].peer = lambda ch, x: x ^ 0xFF
        b.write(0, base + 0x20, 1, 0x02)               # RXTRG = 4 bytes
        b.write(0, base + 0x0A, 1, 1)                  # SPBR = 1, BRDV = 3 (as the firmware sets it):
        b.write(0, base + 0x10, 2, 0xE70C)             # 16 ticks per bit, 128 ticks per byte
        b.write(0, base + 0x00, 1, 0xC8)               # SPRIE | SPE | MSTR
        for x in (0x02, 0x00, 0x00):
            b.write(0, base + 0x04, 1, x)
        self.assertEqual(b.read(0, base + 0x03, 1) & 0x80, 0)
        b.advance(1)
        self.assertNotIn(280, b.gic.pending)
        b.write(0, base + 0x04, 1, 0x90)
        self.assertEqual(b.read(0, base + 0x03, 1) & 0x80, 0)   # still shifting
        b.advance(4 * 128)
        self.assertEqual(b.read(0, base + 0x03, 1) & 0x80, 0x80)
        self.assertIn(280, b.gic.pending)              # SPRI3
        self.assertEqual([b.read(0, base + 0x04, 1) for _ in range(4)], [0xFD, 0xFF, 0xFF, 0x6F])
        self.assertEqual(bytes(b.rspi[3].tx), b"\x02\x00\x00\x90")


class RspiBitRateTests(unittest.TestCase):
    """T-2: the transfer time follows SPBR and BRDV of SPCMD0 (RZ/A1H manual 16.3.8:
    f(RSPCK) = f(P1) / (2 (n + 1) 2^N), P1 = 2 x P0, so one bit takes (n + 1) 2^N ticks)."""

    def test_transfer_time_from_the_bit_rate_registers(self):
        from tools.rza1h.machine import Rspi
        for spbr, spcmd0, size, bits in ((1, 0x0380, 4, 2), (3, 0xE78C, 1, 32), (1, 0xE70C, 4, 16), (0, 0x0000, 2, 1)):
            b = Bus()
            r = b.rspi[4]
            base = r.base
            b.write(0, base + 0x0A, 1, spbr)
            b.write(0, base + 0x10, 2, spcmd0)
            self.assertEqual(r._xfer_ticks(size), 8 * size * bits)
            b.advance(1000)
            t0 = b.ticks
            b.write(0, base + 0x04, size, 0)
            self.assertEqual(r.ready_at, t0 + max(8 * size * bits, Rspi.MIN_FRAME_TICKS))

    def test_slow_bit_rate_is_not_shortened(self):
        b = Bus()
        r = b.rspi[0]
        b.write(0, r.base + 0x0A, 1, 255)           # n = 255, N = 3: 2048 ticks per bit
        b.write(0, r.base + 0x10, 2, 0x000C)
        t0 = b.ticks
        b.write(0, r.base + 0x04, 1, 0x55)
        self.assertEqual(r.ready_at, t0 + 8 * 256 * 8)


class ConfigHandshakeTests(unittest.TestCase):
    def test_p2_3_follows_p2_2(self):
        """T-2: the chip behind P2_2 / P2_3 answers at once (peers.ConfigHandshake)."""
        b = Bus()
        p = 0xFCFE3000
        self.assertEqual(b.read(0, p + 0x208, 2) >> 3 & 1, 1)       # released: pulled up
        b.write(0, p + 0x308, 2, 0xFFFB)                            # PM2: P2_2 is an output
        b.write(0, p + 0x108, 4, 0x00040004)                        # P2_2 high
        self.assertEqual(b.read(0, p + 0x208, 2) >> 3 & 1, 1)
        b.write(0, p + 0x108, 4, 0x00040000)                        # P2_2 low
        self.assertEqual(b.read(0, p + 0x208, 2) >> 3 & 1, 0)
        self.assertEqual(b.read(0, p + 0x208, 2) >> 7 & 1, 1)       # P2_7 stays high
        b.write(0, p + 0x108, 4, 0x00040004)
        self.assertEqual(b.read(0, p + 0x208, 2) >> 3 & 1, 1)


class SpiFlashTests(unittest.TestCase):
    def test_32bit_read_command_on_channel4(self):
        from tools.rza1h.peers import SpiFlashPeer
        b = Bus()
        base = 0xE800E800
        flash = SpiFlashPeer(bytes(range(256)) * 16)
        b.rspi[4].peer, b.rspi[4].select_end = flash.byte, flash.end
        b.write(0, base + 0x00, 1, 0xC8)               # SPE on
        b.write(0, base + 0x04, 4, 0x03000010)         # READ 0x000010
        self.assertEqual(b.read(0, base + 0x04, 4), 0xFFFFFFFF)
        b.write(0, base + 0x04, 4, 0xFFFFFFFF)
        self.assertEqual(b.read(0, base + 0x04, 4), 0x10111213)
        b.write(0, base + 0x00, 1, 0x08)               # SPE off: end
        self.assertEqual(flash.log, [(0x03, 0x10)])
        self.assertIsNone(flash.addr)


class Vdc5Tests(unittest.TestCase):
    def test_gr3_vline_interrupt_each_frame(self):
        b = Bus()
        b.write(0, 0xFCFF7A80, 4, 0x1000)              # accept GR3_VLINE
        b.write(0, 0xFCFF7A8C, 4, 0x1000)              # output on
        self.assertNotIn(78, b.gic.pending)
        b.advance(b.vdc5.frame_ticks)
        self.assertIn(78, b.gic.pending)
        self.assertNotIn(75, b.gic.pending)            # its output is off
        self.assertEqual(b.read(0, 0xFCFF7A80, 4) & 0x1000, 0x1000)
        b.write(0, 0xFCFF7A80, 4, 0x0000)              # clear
        self.assertEqual(b.read(0, 0xFCFF7A80, 4) & 0x1000, 0)


class Mtu2Tests(unittest.TestCase):
    def test_channel0_compare_b_sets_tgfb_for_polling(self):
        b = Bus()
        b.write(0, 0xFCFF0300, 1, 0x00)                # TCR_0: P0/1
        b.write(0, 0xFCFF0306, 2, 100)                 # TCNT_0
        b.write(0, 0xFCFF030A, 2, 500)                 # TGRB_0
        b.write(0, 0xFCFF0305, 1, 0xC0)                # TSR_0: flags clear
        b.write(0, 0xFCFF0280, 1, 0x01)                # CST0
        b.advance(300)
        self.assertEqual(b.read(0, 0xFCFF0305, 1) & 0x02, 0)
        b.advance(200)
        self.assertEqual(b.read(0, 0xFCFF0305, 1) & 0x02, 0x02)


class Mtu2ExtraTests(unittest.TestCase):
    def test_channel0_compare_f_sets_tgff_in_tsr2(self):
        b = Bus()
        b.write(0, 0xFCFF0300, 1, 0x00)                # TCR_0: P0/1
        b.write(0, 0xFCFF0306, 2, 0)
        b.write(0, 0xFCFF0322, 2, 100)                 # TGRF_0
        b.write(0, 0xFCFF0280, 1, 0x01)                # CST0
        b.advance(50)
        self.assertEqual(b.read(0, 0xFCFF0325, 1) & 0x02, 0)
        b.advance(60)
        self.assertEqual(b.read(0, 0xFCFF0325, 1) & 0x02, 0x02)


class SubCpuLinkTests(unittest.TestCase):
    def test_reply_to_a_known_command(self):
        b = Bus()
        b.subcpu.replies[0x0F] = b"ABCDEFGHIJKLMNOP"
        for x in bytes([0xFE, 0xF1, 0x0F, 0xFD, 0xFE, 0xF1, 0x12, 0xFD]):
            b.write(0, 0xE800900C, 1, x)               # SCIF4 SCFTDR
        b.advance(1)                                   # the frame is seen
        b.advance(b.subcpu.delay + 1)                  # the reply is due
        self.assertEqual(bytes(b.scif[4].rx), bytes([0xFE, 0xF1, 0x0F]) + b"ABCDEFGHIJKLMNOP" + bytes([0xFD]))
        self.assertEqual(b.subcpu.frames, [bytes([0xFE, 0xF1, 0x0F, 0xFD]), bytes([0xFE, 0xF1, 0x12, 0xFD])])


class Riic1Tests(unittest.TestCase):
    def test_channel1_has_its_own_bus_and_interrupts(self):
        b = Bus()
        base = 0xFCFEE400
        b.write(0, base + 0x1C, 4, 0x04)               # IER: STIE
        b.write(0, base + 0x04, 4, 0x02)               # CR2: ST
        b.advance(1)
        self.assertIn(201, b.gic.pending)              # STI1
        b.write(0, base + 0x3C, 4, 0x64)               # address 0x32, write
        b.write(0, base + 0x3C, 4, 0x1D)
        b.write(0, base + 0x04, 4, 0x08)               # SP
        self.assertEqual(b.riic1.targets.log[-1], (0x32, "W", bytes([0x1D])))
        self.assertEqual(b.i2c_bus0.log, [])


class GpsPeerTests(unittest.TestCase):
    def test_commands_get_done_replies_and_nmea_follows_gsp(self):
        from tools.rza1h.peers import nmea
        self.assertTrue(nmea("GPGLL,0000.00,N").endswith(bytes([13, 10])))
        b = Bus()
        b.write(0, 0xE8008008, 2, 0x30)                # SCIF2 SCSCR: TE | RE
        for x in b"@GVI" + bytes([13, 10]) + b"@GSP" + bytes([13, 10]):
            b.write(0, 0xE800800C, 1, x)
        b.advance(1)
        paced = bytes(b.scif[2].rx_paced)
        self.assertEqual(paced, b"EMU01,0" + bytes([13, 10]) + b"[GVI] Done" + bytes([13, 10])
                         + b"[GSP] Done" + bytes([13, 10]))
        self.assertTrue(b.gps.running)
        got = bytearray()
        for _ in range(13000):                         # one byte per paced step, > 1 s
            b.advance(b.scif[2].RX_BYTE_TICKS)
            got += b.scif[2].rx
            b.scif[2].rx.clear()
        self.assertTrue(bytes(got).startswith(b"EMU01,0"))
        self.assertIn(b"$GPRMC,", bytes(got))


    def test_rmc_carries_speed_and_course(self):
        b = Bus()
        g = b.gps
        g.lat, g.lon, g.speed_kn, g.course = 35.5, 139.25, 12.34, 450.0
        rmc = g.sentences().split(bytes([13, 10]))[0].decode()
        f = rmc.split(",")
        self.assertEqual(f[0], "$GPRMC")
        self.assertEqual((f[7], f[8]), ("12.3", "90.0"))   # knots, degrees (450 -> 90)
        self.assertEqual(f[3][:4], "3530")              # 35 deg 30 min


class PanelKeyTests(unittest.TestCase):
    def test_press_key_sets_matrix_bit_and_queues_a_frame(self):
        b = Bus()
        p = b.panel
        p.press_key(1, 2)
        self.assertEqual(b.read(0, 0xFCFE3214, 2) >> 4 & 1, 0)   # PPR5: P5_4 low: report ready
        frame = p.status_frame()
        self.assertEqual(frame[0], 0xFC)
        self.assertEqual(frame[2 + 52], 0x04)            # body: offset byte, then data
        p.release_keys()
        self.assertEqual(p.status_frame()[2 + 52], 0)


MADE_UP = {"sub": "9.87-X00", "dsp": "7.65", "dv": "6.54", "fpga": "5.43"}


class DspVersionTests(unittest.TestCase):
    def test_version_query_after_load_and_p7_6(self):
        b = Bus()
        b.versions_are(MADE_UP)
        base, ppr7 = 0xE800E000, 0xFCFE321C
        p76 = lambda: b.read(0, ppr7, 2) >> 6 & 1
        self.assertEqual(p76(), 1)                     # high during the DSP load
        b.write(0, base + 0x00, 1, 0xC8)
        b.write(0, base + 0x04, 4, 0x020000A0)         # end of load
        self.assertEqual(p76(), 0)                     # nothing to send
        b.write(0, base + 0x04, 4, 0xE0000000)         # component 0, half 0
        b.advance(b.dspver.REPLY_DELAY)
        self.assertEqual(p76(), 1)                     # a reply is waiting
        b.read(0, base + 0x04, 4)
        b.read(0, base + 0x04, 4)
        b.write(0, base + 0x04, 4, 0xFFFFFFFF)
        b.advance(b.rspi[3].MIN_FRAME_TICKS * 4)
        self.assertEqual(b.read(0, base + 0x04, 4), 0xF1373635)   # "7.65", digits 01
        self.assertEqual(p76(), 0)


class PanelStatusTests(unittest.TestCase):
    def test_default_status_version_and_temperature(self):
        b = Bus()
        self.assertEqual(b.panel.status[3:15], bytes(12))     # none before the program said what it wants
        b.versions_are(MADE_UP)
        st = b.panel.status
        version = bytes([st[3]]) + b"." + st[4:6] + b"-" + st[6:9]
        self.assertEqual(version, b"9.87-X00")
        b.versions_are({**MADE_UP, "sub": "1.11-Y00"})        # one that is there stays
        self.assertEqual(b.panel.status, st)
        temp = st[43] * 128 + st[44]
        self.assertTrue(7 <= temp <= 982)
        self.assertEqual(st[0:3], bytes([0x61, 0, 0]))        # receives 0.03-146 and 430-440 MHz
        self.assertEqual(st[15:31], bytes(16))                # and no transmit bands of its own

    def test_a_settings_memory_from_before_gets_the_bands(self):
        from tools.rza1h.peers import EEPROM_BANDS, eeprom_match_bands, eeprom_physical, eeprom_write_logical
        t = Bus().i2c_bus0
        read = lambda: bytes(t._mem(d)[a] for d, a in (eeprom_physical(EEPROM_BANDS + i) for i in range(4)))  # noqa: E731
        for before, after in ((b"\xff\xff\xff\xff", b"\xff\xff\xff\xff"), (b"\x01\2\3\0", b"\x01\2\3\0"),
                              (bytes(4), b"\x61\0\0\0")):
            eeprom_write_logical(t, EEPROM_BANDS, before)
            self.assertEqual(eeprom_match_bands(t), before != after)
            self.assertEqual(read(), after)


class DvDspTests(unittest.TestCase):
    def test_version_request_and_reply_by_polling(self):
        from tools.rza1h.peers import DvDspPeer
        d = DvDspPeer(None)
        d.VERSION = b"6.54-000"
        for x in (0x03, 0x00, 0x00, 0xFF):             # host frame: L=3, cmd 0, data 0, end
            self.assertEqual(d.byte(0, x), 0xFF)
        got = bytes(d.byte(0, 0xFF) for _ in range(0x17))
        self.assertEqual(got[:2], bytes([0x16, 0x00]))
        self.assertEqual(got[10:14], b"6.54")           # data bytes 8.. -> struct +0x37
        self.assertEqual(got[-1], 0xFF)
        self.assertEqual(d.byte(0, 0xFF), 0xFF)        # nothing more to send


class DmacScifTests(unittest.TestCase):
    def test_dma_to_scif_and_chctrl_reads_zero(self):
        b = Bus()
        ram = {0x20001000 + i: v for i, v in enumerate(b"\xfb\xa4\xa4\xfe")}
        b.mem_read = lambda a, n: bytes(ram.get(a + i, 0) for i in range(n))
        base = 0xE8200400 + 0x40 * 7                  # channel 15
        b.write(0, base + 0x00, 4, 0x20001000)
        b.write(0, base + 0x04, 4, 0xE800880C)        # SCIF3 SCFTDR
        b.write(0, base + 0x08, 4, 4)
        b.write(0, base + 0x28, 4, 0x09)              # SWRST | SETEN
        self.assertEqual(bytes(b.scif[3].tx), b"\xfb\xa4\xa4\xfe")
        self.assertEqual(b.read(0, base + 0x28, 4), 0)
        self.assertIn(56, b.gic.pending)


class TouchAdcTests(unittest.TestCase):
    """The chip side of the bit-banged touch A/D converter on port 3."""

    class FakePorts:
        def __init__(self):
            self.pull_downs, self.listeners, self.pins = {}, [], {10: 1, 4: 0, 5: 0}

        def driven(self, n, bit):
            return self.pins.get(bit, 0)

        def set(self, **kw):
            for k, v in kw.items():
                self.pins[{"cs": 10, "clk": 4, "din": 5}[k]] = v
            for fn in self.listeners:
                fn(3)

    def convert(self, ports, cmd):
        ports.set(cs=0)
        for i in range(8):                       # command byte, MSB first
            ports.set(din=cmd >> (7 - i) & 1)
            ports.set(clk=1)
            ports.set(clk=0)
        busy = ports.pull_downs[(3, 11)]()
        ports.set(clk=1)
        ports.set(clk=0)                         # BUSY low, MSB on DOUT
        v = 0
        for _ in range(12):
            v = v << 1 | ports.pull_downs[(3, 6)]()
            ports.set(clk=1)
            ports.set(clk=0)
        ports.set(cs=1)
        return busy, v

    def test_conversion_returns_the_touched_axis(self):
        from tools.rza1h.peers import TouchAdcPeer
        ports = self.FakePorts()
        peer = TouchAdcPeer(ports)
        self.assertEqual(ports.pull_downs[(3, 12)](), 1)          # pen up
        peer.touch_raw(0x123, 0xABC)
        self.assertEqual(ports.pull_downs[(3, 12)](), 0)          # pen down
        self.assertEqual(self.convert(ports, 0xD0), (1, 0x123))   # X
        self.assertEqual(self.convert(ports, 0x90), (1, 0xABC))   # Y
        peer.release()
        self.assertEqual(self.convert(ports, 0xD0), (1, 0))

    def test_screen_raw_round_trip(self):
        from tools.rza1h.peers import raw_to_screen, screen_to_raw
        for x, y in ((118, 40), (38, 40), (147, 190), (25, 25), (454, 246)):
            self.assertEqual(raw_to_screen(*screen_to_raw(x, y)), (x, y))

    def test_dma_to_a_port_register_writes_words_at_one_address(self):
        b = Bus()
        mem = {0x20000000: (0x04100010).to_bytes(4, "little") + (0x04100000).to_bytes(4, "little")}
        b.mem_read = lambda a, n: mem[a][:n]
        seen = []
        b.write(0, 0xFCFE330C, 2, 0xEFEF)                           # PM3: P3_4, P3_12 outputs
        b.ports.listeners.append(lambda n: seen.append((n, b.ports.driven(3, 4))))
        base = 0xE8200000 + 0x40 * 2                              # DMAC channel 2
        b.write(0, base + 0x00, 4, 0x20000000)
        b.write(0, base + 0x04, 4, 0xFCFE310C)                    # PSR3
        b.write(0, base + 0x08, 4, 8)
        b.write(0, base + 0x28, 4, 0x01)                          # SETEN
        self.assertIn((3, 1), seen)                               # P3_4 went high
        self.assertEqual(b.ports.driven(3, 4), 0)                 # then low again


class AdcTests(unittest.TestCase):
    def test_key_ladders_idle_at_full_scale(self):
        b = Bus()
        b.write(0, 0xE8005860, 2, 0x2000)                      # ADST
        self.assertEqual(b.read(0, 0xE8005808, 2) >> 6, 0x3FF)  # ch4
        self.assertEqual(b.read(0, 0xE800580C, 2) >> 6, 0x3FF)  # ch6
        self.assertEqual(b.read(0, 0xE8005800, 2) >> 6, 0x200)  # ch0


class IdleInputTests(unittest.TestCase):
    def test_no_transmit_request_and_supply_voltage(self):
        b = Bus()
        self.assertEqual(b.read(0, 0xFCFE3214, 2) & ((1 << 5) | (1 << 1)), 0)   # P5_5, P5_1 low
        st = b.panel.status
        self.assertEqual(st[47] << 7 | st[48], 0x300)


class I2cLumpTests(unittest.TestCase):
    """peers.I2cTargets: data bytes handed over in lumps (the C bit-banged peer) or one by one: the same."""

    def test_same_as_byte_by_byte(self):
        from tools.rza1h.peers import I2cTargets
        a, b = I2cTargets(), I2cTargets()
        for t in (a, b):
            t.pointer_bytes[0x53] = 2
            t.memory[0x53] = bytearray(range(256)) * 256
            t.start(0xA6)
        for x in (0xFF, 0xF8, 1, 2, 3):
            a.write(x)
        b.write_lump(bytes((0xFF, 0xF8, 1, 2, 3)))
        a.start(0xA7), b.start(0xA7)
        one = bytes(a.read() for _ in range(9))                 # over the end of the memory
        got = b.peek(64)
        self.assertEqual(got, one[:5])                          # up to the end
        b.read_lump(5)
        got += b.peek(4)
        b.read_lump(4)
        self.assertEqual(got, one)
        a.end(), b.end()
        self.assertEqual(vars(a), vars(b))
        self.assertEqual(I2cTargets().peek(4), b"")             # nobody addressed


if __name__ == "__main__":
    unittest.main()
