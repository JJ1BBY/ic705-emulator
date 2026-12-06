# SPDX-License-Identifier: GPL-2.0-only
"""C-2.2-5 gate check: run with IC705_C_BUS=1 IC705_C_GATE_CHECK=1. Every update() that a gate
skipped is called anyway; any change it makes (model attributes, register writes, GIC
events) is recorded. The record must be empty.

    IC705_C_BUS=1 IC705_C_GATE_CHECK=1 .venv/Scripts/python -m emu_unicorn.gatecheck snap work/snap_main_now.bin 300000000
    IC705_C_BUS=1 IC705_C_GATE_CHECK=1 .venv/Scripts/python -m emu_unicorn.gatecheck boot 200000000
"""
from __future__ import annotations

import argparse
import collections
import os
import sys
from pathlib import Path

from emu_unicorn import compare


def main() -> int:
    assert os.environ.get("IC705_C_BUS") == "1" and os.environ.get("IC705_C_GATE_CHECK") == "1"
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["snap", "boot"])
    ap.add_argument("rest", nargs="+")
    a = ap.parse_args()
    if a.mode == "snap":
        args = argparse.Namespace(snap=a.rest[0], boot=False, flash="work/705J140.flash.bin", eeprom=None,
                                  spi4=None)
        n = int(a.rest[1])
    else:
        args = argparse.Namespace(snap=None, boot=True, flash="work/705J140.flash.bin",
                                  eeprom="work/eeprom_after_init.bin", spi4="work/705J140/part_a.img")
        n = int(a.rest[0])
    m = compare._build(args)
    done = 0
    while done < n:
        step = min(10_000_000, n - done)
        r = m.run(step)
        if r["status"] != "step limit":
            print("STOPPED", r)
            return 2
        done += step
    log = m.bus._cbus.gate_log
    c = collections.Counter(name for name, _ in log)
    print(f"{done:,} instructions, gate check records: {len(log)}")
    for name, k in c.most_common():
        first = next(t for nme, t in log if nme == name)
        print(f"  {name}: {k} (first at tick {first})")
    return 0 if not log else 1


if __name__ == "__main__":
    sys.exit(main())
