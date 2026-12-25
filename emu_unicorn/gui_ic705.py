# SPDX-License-Identifier: GPL-2.0-only
"""What the IC-705 has in the emulator window (emu_unicorn/gui.py) and the other radios do not: its real
sub-CPU. Its panel is emu_unicorn/gui_panels/ic705.toml, its keys and knobs emu_unicorn/radio.py's.

Real sub-CPU (opt-in): --subcpu puts the sub-CPU firmware from a 64 KiB flash image
(emu_unicorn/sublink.py) on the panel link instead of the inferred model, so
the keys go through its A/D key ladders. A cold boot then boots both. With
--load a snapshot made with the sub (python -m emu_unicorn.sublink ...)
brings the sub back, even without --subcpu; a snapshot
made with the inferred model gets the real sub-CPU in the model's place
(sublink.switch_in: quick, but the start-up exchange was the model's).
--subcpu --sub-switch does the same on a cold boot: the inferred model boots
the main and the real sub-CPU takes its place at the main screen (5.1e9
instructions, or the number given; again at every power-on).
"""

from __future__ import annotations

import sys

from emu_unicorn import gui


class Ic705(gui.Board):
    def add_arguments(self, ap) -> None:
        super().add_arguments(ap)
        ap.add_argument("--subcpu", nargs="?", const="", default=None, metavar="IMAGE",
                        help="the real sub-CPU on the panel link (its 64 KiB flash image; default work/subcpu_flash.bin)")
        ap.add_argument("--sub-switch", nargs="?", type=float, const=0, default=None, metavar="INSTRUCTIONS",
                        help="with --subcpu and a cold boot: boot with the inferred model and put the real "
                             "sub-CPU in its place after this many instructions (default: at the main screen, "
                             "5.1e9); much quicker than booting with the sub")
        ap.add_argument("--sub-letter", default="J",
                        help="version letter the main is given with --subcpu ('J', default; 'none' = as sent)")

    @staticmethod
    def _sub(a) -> tuple[bytes | None, str | None]:
        """The real sub-CPU's flash (None: the inferred model) and the version letter the main is given."""
        if a.subcpu is None:
            return None, None
        from emu_unicorn import sublink
        return sublink.sub_flash(a.subcpu or None), None if a.sub_letter.lower() == "none" else a.sub_letter

    def attach(self, r, source) -> None:
        super().attach(r, source)
        a = source.args
        if a.load:
            r.power(False)                                 # POWER already let go
        sub, letter = self._sub(a)
        if sub is None:
            return
        from emu_unicorn import sublink
        if a.load:
            if not sublink.has_sub(r.m):                   # made with the inferred model: switch it in here
                print(f"--subcpu: {a.load} was made with the inferred model; the real sub-CPU takes "
                      "its place now (sublink.switch_in)", file=sys.stderr)
                sublink.switch_in(r.m, sub, version_letter=letter)
        elif a.sub_switch is None:
            sublink.attach(r.m, sub, version_letter=letter)

    def sub_switch(self, a):
        sub, letter = self._sub(a)
        if sub is None or a.sub_switch is None or a.load:
            return None
        from emu_unicorn import sublink
        return int(a.sub_switch) or sublink.BOOT_STEPS, lambda m: sublink.switch_in(m, sub, version_letter=letter)

    def status_suffix(self, r) -> str:
        return super().status_suffix(r) + (", real sub-CPU" if type(r.m.bus.panel).__name__ == "SubCpuLink" else "")


BOARD = Ic705
