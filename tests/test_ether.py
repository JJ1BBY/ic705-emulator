# SPDX-License-Identifier: GPL-2.0-only
"""The Ethernet controller, its PHY and the small network at the other end of the cable (tools/rza1h/ether.py,
fakenet.py), in Python and with the C register space: registers and descriptors written as the IC-9700's program
does, the PHY read by hand over PIR."""
import ast
import ctypes
import struct
import unittest
from pathlib import Path

import dill

from tools.rza1h import ether as E
from tools.rza1h import fakenet as N
from tools.rza1h.board9700 import Bus9700

ROOT = Path(__file__).resolve().parents[1]
RING, BUFFERS = 0x20800000, 0x20810000
OWN = bytes.fromhex("0090c7123456")
IP = N.address("192.168.50.130")


class Radio:
    """A bus with plain memory, and the few things the program's driver does."""

    def __init__(self, in_c: bool):
        self.b = b = Bus9700()
        self.ram = bytearray(0x40000)

        def read(a, n):
            return bytes(self.ram[a - RING:a - RING + n])

        def write(a, data):
            self.ram[a - RING:a - RING + len(data)] = data
        b.mem_read, b.mem_write = read, write
        self.cb = None
        if in_c:
            from tools.rza1h import rzabus
            self.cb = rzabus.CBus([(base, size) for base, size, _ in b.windows])
            self.cb.attach(b)
            self.cb.refresh_hooks()
        self.tx = self.rx = 0

    def rd(self, a):
        return self.b.read(0, a, 4)

    def wr(self, a, v):
        self.b.write(0, a, 4, v)

    # --- MDIO by hand: MDC low, high, high, low for each bit
    def bit(self, v, drive=True):
        base = (2 if drive else 0) | v << 2
        for w in (base, base | 1, base | 1, base):
            self.wr(E.PIR, w)

    def head(self, op, reg, phy, ones=32):
        for _ in range(ones):
            self.bit(1)
        for k in range(13, -1, -1):
            self.bit((1 << 12 | op << 10 | phy << 5 | reg) >> k & 1)

    def phy_read(self, reg, phy=0, ones=32):
        self.head(2, reg, phy, ones)
        self.bit(0, False)
        v = 0
        for _ in range(16):
            self.wr(E.PIR, 0)
            self.wr(E.PIR, 1)
            v = v << 1 | self.rd(E.PIR) >> 3 & 1
            self.wr(E.PIR, 0)
        self.bit(0, False)
        return v

    def phy_write(self, reg, v, phy=0):
        self.head(1, reg, phy)
        self.bit(1)
        self.bit(0)
        for k in range(15, -1, -1):
            self.bit(v >> k & 1)
        self.bit(0, False)

    # --- the driver
    def start(self, receive=4, size=1600):
        self.receive = receive
        self.wr(E.EDMR, 3)
        assert self.rd(E.EDMR) & 3 == 0
        for k in range(4):
            self.put(RING + 16 * k, 3 << 28 | (k == 3) << 30, 0, BUFFERS + 0x800 * k)
        for k in range(receive):
            self.put(RING + 0x100 + 16 * k, 1 << 31 | (k == receive - 1) << 30, size << 16, BUFFERS + 0x4000 + 0x800 * k)
        for a, v in ((E.TDLAR, RING), (E.TDFAR, RING), (E.RDLAR, RING + 0x100), (E.RDFAR, RING + 0x100), (E.EDMR, 0x40),
                     (E.MAHR, int.from_bytes(OWN[:4], "big")), (E.MALR, int.from_bytes(OWN[4:], "big")),
                     (E.EESIPR, E.EE_FR | E.EE_TC), (E.ECMR, 0x62), (E.EDRRR, 1)):
            self.wr(a, v)

    def put(self, a, *words):
        self.b.mem_write(a, struct.pack(f"<{len(words)}I", *words))

    def words(self, a):
        return struct.unpack("<3I", self.b.mem_read(a, 12))

    def send(self, frame):
        a = RING + 16 * self.tx
        d, _, buf = self.words(a)
        self.b.mem_write(buf, frame)
        self.put(a, d | 1 << 31, len(frame) << 16)
        self.wr(E.EDTRR, 3)
        self.tx = (self.tx + 1) % 4

    def receive_all(self):
        out = []
        while True:
            a = RING + 0x100 + 16 * self.rx
            d, n, buf = self.words(a)
            if d >> 31 or not d >> 28 & 3:
                return out
            out.append(self.b.mem_read(buf, n & 0xFFFF))
            self.put(a, d & 1 << 30 | 1 << 31)
            self.wr(E.EDRRR, 1)
            self.rx = (self.rx + 1) % self.receive

    def run(self, seconds):
        for _ in range(max(1, round(seconds / 0.001))):
            self.b.advance(32_000)

    def ip(self, proto, dst, body):
        head = struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(body), 1, 0, 64, proto, 0) + IP + dst
        head = head[:10] + N.checksum(head).to_bytes(2, "big") + head[12:]
        self.send(N.FakeNet.MAC + OWN + b"\x08\0" + head + body)

    def tcp(self, dst, port, seq, ack, flags, data=b"", window=4000):
        body = struct.pack(">HHIIBBHHH", 5000, port, seq, ack, 0x50, flags, window, 0, 0) + data
        n = N.checksum(IP + dst + struct.pack(">BBH", 0, 6, len(body)) + body)
        self.ip(6, dst, body[:16] + n.to_bytes(2, "big") + body[18:])

    def tcp_in(self):
        """(seq, ack, flags, data) of the segments that came."""
        out = []
        for f in self.receive_all():
            p = f[14:14 + int.from_bytes(f[16:18], "big")]
            assert N.checksum(p[:20]) == 0 and N.checksum(p[12:20] + struct.pack(">BBH", 0, 6, len(p) - 20) + p[20:]) == 0
            _, _, seq, ack, off, flags = struct.unpack(">HHIIBB", p[20:34])
            out.append((seq, ack, flags, p[20 + (off >> 4) * 4:]))
        return out


class EtherTests(unittest.TestCase):
    in_c = False

    def setUp(self):
        self.r = Radio(self.in_c)

    def test_phy(self):
        r, phy = self.r, self.r.b.ether.phy
        self.assertEqual([r.phy_read(n) for n in (0, 1, 2, 3, 5)], [0x3000, 0x7809, 0x0007, 0xC0F1, 0])
        r.b.ether.plug(N.FakeNet())
        self.assertEqual((r.phy_read(1), r.phy_read(5)), (0x782D, 0x45E1))
        self.assertEqual(r.phy_read(1, phy=1), 0xFFFF)                       # another PHY: nobody drives the line
        self.assertEqual(r.phy_read(1), 0x782D)
        r.phy_write(0, 0x0800)                                               # powered down: no link
        self.assertEqual((r.phy_read(0), r.phy_read(1), r.phy_read(5)), (0x0800, 0x7809, 0))
        r.phy_write(18, 0x00E0)
        r.phy_write(2, 0x1234)                                               # (read only)
        self.assertEqual((r.phy_read(18), r.phy_read(2)), (0x00E0, 0x0007))
        r.phy_write(0, 0x1200)
        self.assertEqual((r.phy_read(0), r.phy_read(1)), (0x1000, 0x782D))
        r.phy_write(0, 0x8000)
        self.assertEqual((r.phy_read(0), r.phy_read(18), r.phy_read(1)), (0x3000, 0, 0x782D))
        r.b.ether.plug(None)
        self.assertEqual((r.phy_read(1), r.phy_read(5)), (0x7809, 0))
        r.bit(0)
        self.assertEqual(r.phy_read(1, ones=20), 0xFFFF)                     # too few ones before the start
        self.assertEqual(phy.state()[E.PH_N], 0)

    def test_state_is_saved(self):
        r = self.r
        r.phy_write(18, 0x00E0)
        r.head(2, 1, 0)                                                      # in the middle of a transfer
        st = r.b.ether.phy.state()
        r.b.mem_read = r.b.mem_write = None                                  # (this test's own memory)
        copy = dill.loads(dill.dumps(r.b))
        self.assertEqual(copy.ether.phy.state()[1:], st[1:])
        self.assertEqual(copy.ether.phy.state()[E.PH_N], 14)

    def test_nothing_without_the_cable(self):
        r = self.r
        r.start()
        r.send(bytes(60))
        r.run(0.01)
        self.assertEqual((r.receive_all(), r.b.ether.sent, r.b.ether.received), ([], 1, 0))
        self.assertTrue(r.rd(E.EESR) & E.EE_TC)
        self.assertIn(E.ETHERI, r.b.gic.pending)
        r.wr(E.EESR, 0xFFFFFFFF)
        self.assertEqual(r.rd(E.EESR), 0)

    def arp(self, last=1):
        return (b"\xff" * 6 + OWN + b"\x08\x06" + bytes((0, 1, 8, 0, 6, 4, 0, 1)) + OWN + IP + bytes(6)
                + IP[:3] + bytes([last]))

    def test_descriptors(self):
        r = self.r
        r.start()
        r.b.ether.plug(net := N.FakeNet())
        for k in range(10):                                                  # round both rings
            r.send(self.arp())
            r.run(0.003)
            self.assertEqual(r.rd(E.EDTRR), 0)
            self.assertEqual(r.rd(E.RDFXR), RING + 0x100 + 16 * (k % 4))
            got = r.receive_all()
            self.assertEqual([len(x) for x in got], [60])
            self.assertEqual(got[0][:22], OWN + net.MAC + bytes.fromhex("08060001080006040002"))
        self.assertTrue(r.rd(E.EESR) & E.EE_FR)
        r.send(self.arp(77))                                                 # nobody has that address
        r.run(0.003)
        self.assertEqual(r.receive_all(), [])

    def test_receive_ring_full(self):
        r = self.r
        r.start()
        r.b.ether.plug(N.FakeNet())
        for _ in range(6):
            r.send(self.arp())
        r.run(0.003)
        self.assertEqual(r.rd(E.EDRRR) & 1, 0)                               # stopped, and said so
        self.assertTrue(r.rd(E.EESR) & E.EE_RDE)
        self.assertEqual(len(r.receive_all()), 4)
        r.run(0.002)
        self.assertEqual(len(r.receive_all()), 2)                            # waited in the FIFO
        for _ in range(80):
            r.send(self.arp())
        r.run(0.003)
        self.assertGreater(r.b.ether.lost, 0)
        self.assertTrue(r.rd(E.EESR) & E.EE_RFOF)

    def test_frame_over_several_buffers(self):
        r = self.r
        r.start(size=32)
        r.b.ether.plug(N.FakeNet())
        r.send(self.arp())
        r.run(0.003)
        first, second = r.words(RING + 0x100), r.words(RING + 0x110)
        self.assertEqual((first[0] >> 28 & 3, second[0] >> 28 & 3, second[1] & 0xFFFF), (2, 1, 60))

    def test_names_and_ping(self):
        r = self.r
        r.start()
        r.b.ether.plug(net := N.FakeNet(names={"Rotate.aprs2.net": "203.0.113.7"}))
        for name, want in (("rotate.aprs2.net", net.names["rotate.aprs2.net"]), ("no.such.name", None)):
            q = b"\x12\x34\1\0\0\1\0\0\0\0\0\0" + b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\0\0\1\0\1"
            r.ip(17, net.gateway, struct.pack(">HHHH", 5353, 53, 8 + len(q), 0) + q)
            r.run(0.003)
            a = r.receive_all()[0][42:]
            self.assertEqual(a[3] & 15, 0 if want else 3)
            self.assertTrue(a.endswith(b"\0\4" + want if want else b"\0\1\0\1"))
        self.assertEqual(net.asked, ["rotate.aprs2.net", "no.such.name"])
        ping = b"\x08\0\0\0\0\1\0\1abcd"
        ping = ping[:2] + N.checksum(ping).to_bytes(2, "big") + ping[4:]
        r.ip(1, net.gateway, ping)
        r.run(0.003)
        got = r.receive_all()[0][34:46]
        self.assertEqual((got[0], got[4:], N.checksum(got)), (0, ping[4:], 0))
        self.assertEqual(net.errors, [])

    def test_tcp(self):
        r, far = self.r, N.address("203.0.113.7")
        r.start(receive=16)
        big = bytes(range(256)) * 20
        r.b.ether.plug(net := N.FakeNet())
        net.serve("203.0.113.7", 14580, lambda: N.Greeting([(0, b"# hello\r\n"), (0.05, big)], then_close=True))
        r.tcp(N.address("203.0.113.9"), 9, 100, 0, N.SYN)
        r.run(0.003)
        self.assertEqual(r.tcp_in(), [])                                     # an address nobody has: silence
        r.tcp(far, 9, 100, 0, N.SYN)
        r.run(0.003)
        self.assertEqual([(x[1], x[2]) for x in r.tcp_in()], [(101, N.RST | N.ACK)])         # nobody at that port
        r.tcp(far, 14580, 100, 0, N.SYN)
        r.run(0.003)
        (seq, ack, flags, _), = r.tcp_in()
        self.assertEqual((ack, flags), (101, N.SYN | N.ACK))
        seq += 1
        r.tcp(far, 14580, 101, seq, N.ACK)
        r.run(0.003)
        self.assertEqual([x[3] for x in r.tcp_in()], [b"# hello\r\n"])
        r.tcp(far, 14580, 101, seq + 9, N.ACK | N.PSH, b"user JJ1")
        r.tcp(far, 14580, 101, seq + 9, N.ACK | N.PSH, b"user JJ1")          # the same again
        r.tcp(far, 14580, 109, seq + 9, N.ACK | N.PSH, b"BBY\r\n")
        r.run(0.003)
        self.assertEqual([x[1] for x in r.tcp_in()], [109, 109, 114])
        self.assertEqual(net.all[-1].server.got, b"user JJ1BBY\r\n")
        r.run(0.06)
        got, at = r.tcp_in(), seq + 9
        self.assertEqual([len(x[3]) for x in got], [1460, 1460, 1080])       # no more than the window of 4000
        r.tcp(far, 14580, 114, at + 1460, N.ACK)                             # the second and third were lost
        r.run(0.003)
        r.tcp_in()
        r.run(1.1)
        got = r.tcp_in()
        self.assertEqual((net.repeated, got[0][0], got[0][3]), (1, at + 1460, big[1460:2920]))
        self.assertEqual((got[-1][0], got[-1][2] & N.FIN), (at + len(big), 1))
        r.tcp(far, 14580, 114, at + len(big) + 1, N.ACK | N.FIN)
        r.run(0.003)
        self.assertEqual([x[1] for x in r.tcp_in()], [115])
        self.assertEqual((net.connections, net.errors), ({}, []))

    def test_echo_and_ticks(self):
        """What tools/nettest/server.py does: the line back, "TICK n" once a second, the end."""
        r, far = self.r, N.address("192.168.50.10")
        r.start()
        r.b.ether.plug(net := N.FakeNet())
        net.serve("192.168.50.10", 7050, lambda: N.EchoTicks(ticks=2))
        r.tcp(far, 7050, 100, 0, N.SYN)
        r.run(0.003)
        at = r.tcp_in()[0][0] + 1
        r.tcp(far, 7050, 101, at, N.ACK | N.PSH, b"hel")
        r.tcp(far, 7050, 104, at, N.ACK | N.PSH, b"lo\n")
        got, ends = b"", 0
        for _ in range(230):
            r.run(0.01)
            for seq, _, flags, data in r.tcp_in():
                if seq == at:
                    got, at = got + data, at + len(data) + (flags & N.FIN)
                    ends += flags & N.FIN
                    if data or flags & N.FIN:
                        r.tcp(far, 7050, 107, at, N.ACK)
            if len(got) == 6 and not ends:
                self.assertEqual(got, b"hello\n")
        self.assertEqual((got, ends, net.repeated, net.errors), (b"hello\nTICK 1\r\nTICK 2\r\n", 1, 0, []))

    def test_a_reset_leaves_the_cable(self):
        r = self.r
        r.b.ether.plug(net := N.FakeNet())
        new = Bus9700()
        new.ether.carry_over(r.b.ether)
        self.assertIs(new.ether.net, net)
        self.assertIs(net.port, new.ether)
        self.assertEqual(new.ether.phy.state()[E.PH_LINK], 1)


class EtherInCTests(EtherTests):
    in_c = True

    def test_the_phy_is_in_c(self):
        r = self.r
        self.assertEqual(r.cb.ph_arr[E.PH_ON], 1)
        ptr = r.cb.L.rza_py_gen_ptr
        ptr.restype, ptr.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        n = ctypes.c_int64.from_address(ptr(r.cb.c))
        was = n.value
        r.phy_read(1)
        self.assertEqual(n.value, was)                                       # not one call into Python


class NoRealNetworkTests(unittest.TestCase):
    def test_no_module_of_the_pcs_network(self):
        for f in ("ether.py", "fakenet.py"):
            tree = ast.parse((ROOT / "tools" / "rza1h" / f).read_text(encoding="utf-8"))
            names = {a.name.split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.Import) for a in x.names}
            names |= {(x.module or "").split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.ImportFrom) and not x.level}
            self.assertLessEqual(names, {"__future__", "collections", "struct"}, f)


if __name__ == "__main__":
    unittest.main()
