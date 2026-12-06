# SPDX-License-Identifier: GPL-2.0-only
"""Boot check: power on from the EEPROM to the main screen, no warnings
(the check to run after every change of the models).

Conditions are notes/emulator.md item 69: initialised EEPROM and part_a,
A/D channels 4-6 at 1023 (no key pressed), POWER (P3_9) released after
600 M instructions. The run stops at --steps (default 5.1 G); at each
--at instruction count the GPU command-list count is reported, and at
the end the start-up warning flags, the side flag and a screenshot.

Run with the venv Python (Unicorn), from the repository root:

    .venv/Scripts/python -m emu_unicorn.bootcheck work/705J140.flash.bin \
        --eeprom work/eeprom_after_init.bin --spi4 work/705J140/part_a.img \
        --at 3600000000 --at 4100000000 --at 4600000000 --at 5100000000 \
        --shot work/shot
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from emu_unicorn.run import (UnicornMachine, attach_spi_flash, load_eeprom,
                             screenshot)
from emu_unicorn.gui import frame

LADDER_IDLE = 1023              # A/D channels 4-6 idle: no key pressed
POWER_RELEASE = 600_000_000    # POWER held at reset, let go here
WARN_FLAGS = 0x20392F14        # start-up warning flags, 4 bytes (item 62)
TEMP_FLAG = 0x203806F6         # bit0: temperature (item 62)
SIDE_FLAG = 0x2038089D         # boot side (0 = A, 1 = B)
CONTROL_IMG = 0x2049953D       # main's copy of the sub-CPU control image;
                               # offsets 6-10 = frequency, 10 BCD digits (item 65)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flash", type=Path)
    ap.add_argument("--eeprom", type=Path, required=True)
    ap.add_argument("--spi4", type=Path, required=True)
    ap.add_argument("--steps", type=int, default=5_100_000_000)
    ap.add_argument("--at", action="append", type=int, default=[],
                    help="report the GPU FIFO word count (m.bus.gpu.total) "
                         "at this total instruction count (repeatable)")
    ap.add_argument("--shot", type=Path, help="write the screen PNGs here "
                                              "(path prefix)")
    ap.add_argument("--save", type=Path,
                    help="save a snapshot of the finished boot "
                         "(for benchmarking from the main screen)")
    a = ap.parse_args(argv)

    t0 = time.time()
    m = UnicornMachine(a.flash.read_bytes())
    load_eeprom(m, a.eeprom.read_bytes())
    attach_spi_flash(m, a.spi4.read_bytes())
    for ch in (4, 5, 6):
        m.bus.adc.values[ch] = LADDER_IDLE
    # POWER (P3_9) is held low at reset (machine.py). Release it at 600 M.
    points = sorted({POWER_RELEASE, *a.at, a.steps})
    done = 0
    for p in points:
        n = p - done
        r = m.run(n)
        if r["status"] != "step limit":
            print(f"STOPPED: {r['status']} at pc 0x{r['pc']:08x} "
                  f"after {m.steps_done} instructions")
            return 1
        if done < POWER_RELEASE <= m.steps_done:
            m.bus.ports.inputs[3] |= 1 << 9
        done = m.steps_done
        if p in a.at:
            print(f"gpu total at {p}: {m.bus.gpu.total} "
                  f"(kicks {m.bus.gpu.kicks})")
    dt = time.time() - t0
    warn = m.uc.mem_read(WARN_FLAGS, 4)
    temp = m.uc.mem_read(TEMP_FLAG, 1)[0] & 1
    side = m.uc.mem_read(SIDE_FLAG, 1)[0]
    print(f"steps: {m.steps_done}  wall: {dt:.1f} s")
    print(f"warning flags 0x20392F14-17: {warn.hex()} "
          f"({'no warning windows' if not any(warn) else 'WARNING WINDOWS'})")
    print(f"temperature flag (0x203806F6 bit0): {temp}")
    print(f"side (0x2038089D): {side}")
    img = m.uc.mem_read(CONTROL_IMG, 22)
    bcd = img[6:11]                      # 5 bytes = 10 packed BCD digits
    digits = "".join(f"{b >> 4}{b & 0xF}" for b in bcd)
    print(f"control image 0x2049953D: {img.hex()}")
    print(f"frequency BCD (offsets 6-10): {bcd.hex()} digits {digits}")
    print(f"display configured: {frame(m) is not None}")
    if a.shot:
        for line in screenshot(m, a.shot):
            print(f"  {line}")
    if a.save:
        m.save_snapshot(a.save)
        print(f"snapshot -> {a.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
