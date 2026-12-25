# SPDX-License-Identifier: GPL-2.0-only
"""Boot check, for every radio: power on from the EEPROM to the main screen, and what is there then.

The radio is told from the flash image; its power key, resting inputs and boot length come from emu_unicorn/radio.py.
At each --at instruction count the words the GPU has been given are reported; at the end the values of CHECKS (a
start-up warning is a failure), the RAM's hash (two runs must give the same) and pictures. Run with the venv Python,
from the repository root:

    .venv/Scripts/python -m emu_unicorn.bootcheck work/705J140.flash.bin --eeprom work/eeprom_after_init.bin \\
        --spi4 work/705J140/part_a.img --at 3600000000 --at 4600000000 --shot work/shot
    .venv/Scripts/python -m emu_unicorn.bootcheck work/ic7300/7300_143.flash.bin \\
        --eeprom work/ic7300/eeprom_after_init.bin --shot work/ic7300/boot
    .venv/Scripts/python -m emu_unicorn.bootcheck work/ic9700/9700_150.flash.bin --eeprom ...

--eeprom empty: a blank EEPROM (the program makes its first settings; --save-eeprom keeps them).
Everything written comes from the firmware: keep it under work/ (not in Git).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

from emu_unicorn import radio
from emu_unicorn.gui import frame
from emu_unicorn.run import screenshot
from tools.rza1h.machine import RAM_BASE, RAM_SIZE


# What to look at in RAM once the radio is up: (what, address, length, how to show it, the value it must have or None).
# Stock programs: IC-705 1.40, IC-7300 1.43. A radio
# without entries is checked by its pictures only.
CHECKS = {
    "ic705": [("start-up warning flags", 0x20392F14, 4, bytes.hex, "00000000"),
              ("temperature warning (bit 0)", 0x203806F6, 1, lambda b: str(b[0] & 1), "0"),
              ("side (0 = A, 1 = B)", 0x2038089D, 1, lambda b: str(b[0]), None),
              ("frequency sent to the front CPU (BCD)", 0x2049953D + 6, 5, bytes.hex, None)],
    "ic7300": [("side (1 = A, 0 = B)", 0x20390398, 1, lambda b: str(b[0]), None)],
    "ic9700": [],
}


def surface_png(m, base: int, stride: int, width: int, height: int, path: Path) -> int:
    """Write a RGB565 surface (rows `stride` bytes apart, negative = bottom up) as PNG, unless it is blank; returns
    the number of non-zero pixels."""
    import numpy as np
    from PIL import Image
    rows = [np.frombuffer(bytes(m.uc.mem_read(base + y * stride, width * 2)), dtype="<u2")
            for y in range(height)]
    px = np.stack(rows)
    if not px.any():
        return 0
    img = np.dstack([((px >> 11) & 31) * 255 // 31, ((px >> 5) & 63) * 255 // 63,
                     (px & 31) * 255 // 31]).astype(np.uint8)
    if stride < 0:
        img = img[::-1]
    Image.fromarray(img).save(path)
    return int((px != 0).sum())


def pictures(m, prefix: Path) -> None:
    """The display controller's layers, and every surface the GPU model drew into (bottom up, as the GPU uses them)."""
    prefix.parent.mkdir(parents=True, exist_ok=True)
    for line in screenshot(m, prefix):
        print(f"  {line}")
    for base, (w, h) in sorted(getattr(m.bus.gpu, "extent", {}).items()):
        if w and h:
            name = f"{prefix.name}_gpu_{base:08x}.png"
            n = surface_png(m, base, -2 * w, w, h, prefix.with_name(name))
            print(f"  GPU surface {base:#x} {w} x {h}: " + (f"{n} pixels not 0 -> {name}" if n else "blank"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("flash", type=Path)
    ap.add_argument("--eeprom", required=True, help='EEPROM image, or "empty"')
    ap.add_argument("--spi4", type=Path, help="the IC-705's serial flash (part_a)")
    ap.add_argument("--steps", type=int, help="instructions to run (default: the radio's boot length)")
    ap.add_argument("--at", action="append", type=int, default=[],
                    help="report the GPU's word count at this instruction count (repeatable)")
    ap.add_argument("--shot", type=Path, help="write the pictures here (path prefix)")
    ap.add_argument("--save", type=Path, help="save a snapshot at the end")
    ap.add_argument("--save-eeprom", type=Path, help="write the EEPROM at the end")
    a = ap.parse_args(argv)

    t0 = time.time()
    r = radio.open(a.flash, eeprom=None if a.eeprom == "empty" else Path(a.eeprom),
                   extra={"spi4": a.spi4} if a.spi4 else {})
    m, g = r.m, r.m.bus.gpu
    r.power_on()
    steps = a.steps or r.spec.boot_steps
    late = [p for p in a.at if p > steps]
    if late:
        ap.error(f"--at {late[0]} is after the end ({steps})")
    for p in sorted({*a.at, steps}):
        res = r.run(p - m.steps_done)
        if res["status"] != "step limit":
            print(f"STOPPED: {res['status']} at pc {res['pc']:#010x} after {m.steps_done} instructions")
            return 1
        if p in a.at:
            print(f"gpu total at {p}: {g.total} (kicks {g.kicks})")
    print(f"{r.title}: steps: {m.steps_done}  wall: {time.time() - t0:.1f} s  pc {m.pc():#010x}")
    bad = 0
    for what, addr, n, show, want in CHECKS[r.name]:
        got = show(bytes(m.uc.mem_read(addr, n)))
        wrong = want is not None and got != want
        bad += wrong
        print(f"{what} ({addr:#x}): {got}{f'  WRONG, should be {want}' if wrong else ''}")
    print(f"GPU words {g.total}, list starts {g.kicks}, pixels drawn {g.drawn}")
    shown = frame(m) is not None
    print(f"display configured: {shown}")
    print(f"transmit state: {r.tx_state()}")
    print(f"RAM sha256 {hashlib.sha256(bytes(m.uc.mem_read(RAM_BASE, RAM_SIZE))).hexdigest()}")
    if a.shot:
        pictures(m, a.shot)
    if a.save:
        m.save_snapshot(a.save)
        print(f"snapshot -> {a.save}")
    if a.save_eeprom:
        a.save_eeprom.write_bytes(r.eeprom_image())
        print(f"EEPROM -> {a.save_eeprom}")
    return 1 if bad or not shown else 0


if __name__ == "__main__":
    sys.exit(main())
