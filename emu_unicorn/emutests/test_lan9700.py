# SPDX-License-Identifier: GPL-2.0-only
"""The IC-9700's [LAN] jack (tools/rza1h/ether.py) with a small network inside this process at the other end
(tools/rza1h/fakenet.py): the stock program 1.50 sees the cable, takes an address by DHCP and looks a name up, by
its own driver and its own TCP/IP library. About 20 seconds. TCP from a module: test_res9700.py.

    IC9700_EMU=1 .venv/Scripts/python -W ignore -m unittest emu_unicorn.emutests.test_lan9700

With the switch a missing file is an error: work/ic9700/9700_150.flash.bin and snap_main.bin (not in Git).
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from emu_unicorn import radio, unicorn_select
from tools.rza1h.fakenet import Connection, FakeNet, Greeting, dotted

WORK = Path(os.environ.get("IC705_WORK", unicorn_select.ROOT / "work")) / "ic9700"
LINK, READY, LEASE = 0x20411198, 0x20410676, 0x2047A4B8         # program 1.50


@unittest.skipUnless(os.environ.get("IC9700_EMU") == "1", "set IC9700_EMU=1")
class LanTests(unittest.TestCase):
    def setUp(self):
        self.r = radio.open(WORK / "9700_150.flash.bin", snapshot=WORK / "snap_main.bin")

    def u8(self, a: int) -> int:
        return self.r.m.uc.mem_read(a, 1)[0]

    def lease(self) -> list[str]:
        raw = bytes(self.r.m.uc.mem_read(LEASE, 20))
        return [dotted(raw[k:k + 4]) for k in range(0, 20, 4)]

    def until(self, what, seconds: float) -> None:
        for _ in range(round(seconds / 0.1)):
            self.r.run_for(0.1)
            if what():
                return
        self.fail(f"not within {seconds} s: link {self.u8(LINK)}, ready {self.u8(READY)}, {self.lease()}")

    def test_the_program_takes_an_address(self):
        ether = self.r.m.bus.ether
        self.r.run_for(0.5)
        self.assertEqual((self.u8(LINK), self.u8(READY), ether.sent), (0, 0, 0))        # nothing plugged in
        net = FakeNet(lease="10.20.30.40", mask="255.255.0.0", gateway="10.20.0.1", dns=("10.20.0.2", "10.20.0.3"))
        ether.plug(net)
        self.until(lambda: self.u8(READY) == 1, 6)
        self.assertEqual(self.u8(LINK), 4)                                             # 100 Mbps, full duplex
        self.assertEqual(self.lease(), ["10.20.30.40", "255.255.0.0", "10.20.0.1", "10.20.0.2", "10.20.0.3"])
        self.until(lambda: net.asked, 3)                                               # its time server's name
        self.assertEqual((net.leases, net.errors, ether.lost), (1, [], 0))
        ether.plug(None)
        self.until(lambda: self.u8(LINK) == 0 and self.u8(READY) == 0, 6)   # (after about 3.5 s)
        ether.plug(FakeNet())                                                          # another network
        self.until(lambda: self.u8(READY) == 1, 8)
        self.assertEqual(self.lease()[0], "192.168.50.130")
        self.assertEqual(self.r.tx_state(), 0)

    def test_a_server_speaks_from_outside(self):
        """send() called by the test, not from opened() or received(): the C version's gate must hear of it, and the
        time counts from now."""
        bus, net = self.r.m.bus, FakeNet()
        bus.ether.plug(net)
        self.until(lambda: self.u8(READY) == 1, 6)
        self.r.run_for(1.5)
        near = net.lease, 5000
        for after in (0, 0.5):                          # connections the radio knows nothing of
            c = Connection(net, Greeting(), near, (net.gateway, 80), 0, 1000)
            c.open = True
            net.connections[c.near, c.far] = c
            self.r.run_for(0.3)                         # nothing to do: the net sleeps
            start = bus.ticks
            c.send(b"hello", after)
            self.r.run_for(after + 0.1)
            at = [t for t, who, f in net.frames if who == "net" and f.endswith(b"hello")]
            self.assertEqual(len(at), 1)
            self.assertAlmostEqual((at[0] - start) / 32e6, after, delta=0.01)
            self.assertTrue(c.dead)                     # the radio refused it (RST)
            net.frames.clear()


if __name__ == "__main__":
    unittest.main()
