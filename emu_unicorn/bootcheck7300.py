# SPDX-License-Identifier: GPL-2.0-only
"""IC-7300 boot check: reset, power key, run, report.

Reports whether the program's main loop and key scan run, the GPU and front-unit traffic, a
hash of the RAM (two runs must give the same), and writes pictures: the VDC5 layers and the
GPU's last drawing surface (the GPU model draws it as RGB565).

    .venv/Scripts/python -m emu_unicorn.bootcheck7300 work/ic7300/7300_143.flash.bin \\
        --eeprom work/ic7300/eeprom_after_init.bin --shot work/ic7300/boot

Everything written comes from the firmware: keep it under work/ (not in Git).
"""

from __future__ import annotations

import argparse
import hashlib
import time
from collections import Counter
from pathlib import Path

import unicorn

from emu_unicorn import run7300
from emu_unicorn.run import screenshot

# program 1.43
MAIN_LOOP_PASS = 0x20052F40       # the main loop calls the key/touch step (0x2002FCCC)
KEY_SCAN = 0x2002FD2C             # bl to the key scan: reached only when no touch is seen
EEPROM_DEV = 0x50
SIDE_FLAG = 0x20390398            # the program's side: 1 = side A (mark differs), 0 = side B


def surface_png(m, base: int, stride: int, width: int, height: int, path: Path) -> int:
    """Write a RGB565 surface (rows `stride` bytes apart, negative = bottom up) as PNG; returns the
    number of non-zero pixels."""
    import numpy as np
    from PIL import Image
    rows = [np.frombuffer(bytes(m.uc.mem_read(base + y * stride, width * 2)), dtype="<u2")
            for y in range(height)]
    px = np.stack(rows)
    img = np.dstack([((px >> 11) & 31) * 255 // 31, ((px >> 5) & 63) * 255 // 63,
                     (px & 31) * 255 // 31]).astype(np.uint8)
    if stride < 0:
        img = img[::-1]
    Image.fromarray(img).save(path)
    return int((px != 0).sum())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flash", type=Path, help="flash image, or the IC-7300 DAT itself")
    ap.add_argument("--eeprom", type=Path, help="EEPROM image (RIIC2 0x50); default: empty")
    ap.add_argument("--save-eeprom", type=Path, help="write the EEPROM at the end")
    ap.add_argument("--steps", type=int, default=2_400_000_000)
    ap.add_argument("--shot", type=Path, help="picture path prefix")
    ap.add_argument("--save", type=Path, help="snapshot at the end")
    a = ap.parse_args(argv)

    t0 = time.time()
    m = run7300.machine(run7300.flash_from(a.flash))
    targets = m.bus.riic[2].targets
    if a.eeprom:
        targets.memory[EEPROM_DEV] = bytearray(a.eeprom.read_bytes())
    run7300.power_on_at_standby(m)
    hits = Counter()
    for addr in (MAIN_LOOP_PASS, KEY_SCAN):
        m.uc.hook_add(unicorn.UC_HOOK_CODE, lambda uc, x, s, u: hits.update((x,)), begin=addr, end=addr)
    r = m.run(a.steps)
    g = m.bus.gpu
    print(f"{r['status']} after {r['total']:,} instructions, {time.time() - t0:.1f} s; pc {m.pc():#x}")
    print(f"main loop passes {hits[MAIN_LOOP_PASS]}, key scans {hits[KEY_SCAN]}")
    print(f"GPU words {g.total}, list starts {g.kicks}, pixels drawn {g.drawn}")
    print(f"front unit frames from the program {len(m.bus.front.frames)}, SCIF5 reads {len(m.bus.sync_rx.log)}")
    print(f"side flag ({SIDE_FLAG:#x}): {m.uc.mem_read(SIDE_FLAG, 1)[0]} (1 = A, 0 = B)")
    print(f"EEPROM bytes not 0xFF: {sum(1 for b in targets.memory.get(EEPROM_DEV, b'') if b != 0xFF)}")
    ram = bytes(m.uc.mem_read(0x20000000, 0x00A00000))
    print(f"RAM sha256 {hashlib.sha256(ram).hexdigest()}")
    if a.shot:
        a.shot.parent.mkdir(parents=True, exist_ok=True)
        for line in screenshot(m, a.shot):
            print(line)
        # every RGB565 surface the GPU model drew into (its extent), bottom up as the GPU uses them
        for base, (w, h) in sorted(getattr(g, "extent", {}).items()):
            if not (w and h):
                continue
            name = f"{a.shot.name}_gpu_{base:08x}.png"
            n = surface_png(m, base, -2 * w, w, h, a.shot.with_name(name))
            print(f"GPU surface {base:#x} {w} x {h} (stride {-2 * w}): {n} pixels not 0 -> {name}")
    if a.save_eeprom:
        a.save_eeprom.write_bytes(bytes(targets.memory[EEPROM_DEV]))
        print(f"saved EEPROM {a.save_eeprom}")
    if a.save:
        m.save_snapshot(a.save)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
