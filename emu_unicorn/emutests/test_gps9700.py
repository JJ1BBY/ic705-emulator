# SPDX-License-Identifier: GPL-2.0-only
"""A GPS receiver at the IC-9700's [DATA] jack (tools/rza1h/peers.py ExternalGps): the stock program 1.50 takes the
position and the time from it; without one nothing changes. About 5 seconds.

    IC9700_EMU=1 .venv/Scripts/python -W ignore -m unittest emu_unicorn.emutests.test_gps9700

With the switch a missing file is an error: work/ic9700/9700_150.flash.bin and snap_main.bin (not in Git).
"""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from emu_unicorn import radio, unicorn_select

WORK = Path(os.environ.get("IC705_WORK", unicorn_select.ROOT / "work")) / "ic9700"
FIX, LAT, LON = 0x20665E5F, 0x20665E80, 0x20665E89      # program 1.50


@unittest.skipUnless(os.environ.get("IC9700_EMU") == "1", "set IC9700_EMU=1")
class ExternalGpsTests(unittest.TestCase):
    def setUp(self):
        self.r = radio.open(WORK / "9700_150.flash.bin", snapshot=WORK / "snap_main.bin")

    def text(self, a: int, n: int) -> str:
        return bytes(self.r.m.uc.mem_read(a, n)).decode("latin-1")

    def test_the_program_takes_the_position(self):
        gps = self.r.m.bus.gps
        none = self.text(FIX, 0x40)
        self.r.run_for(2.5)
        self.assertEqual((gps.sent, self.text(FIX, 0x40)), (0, none))        # nothing plugged in
        for lat, lon, want in ((35.681111, 139.767222, ("35408660", "N", "139460330", "E")),
                               (-33.856784, -70.5, ("33514070", "S", "070300000", "W"))):
            gps.lat, gps.lon = lat, lon
            gps.plug()
            self.r.run_for(3.5)
            self.assertEqual(self.text(FIX, 1), "3")                        # as the receiver says: a 3D fix
            got = self.text(LAT, 8), self.text(LAT + 8, 1), self.text(LON, 9), self.text(LON + 9, 1)
            self.assertEqual(got, want)
        gps.fix = False
        self.r.run_for(3.5)
        self.assertEqual(self.text(FIX, 1), "1")                            # the satellites are lost
        self.assertEqual(self.r.tx_state(), 0)


if __name__ == "__main__":
    unittest.main()
