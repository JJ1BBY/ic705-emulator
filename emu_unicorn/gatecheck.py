# SPDX-License-Identifier: GPL-2.0-only
"""C-2.2-5 gate check: run with IC705_C_BUS=1 IC705_C_GATE_CHECK=1. Every update() that a gate
skipped is called anyway; any change it makes (model attributes, register writes, GIC
events) is recorded. The record must be empty.

    IC705_C_BUS=1 IC705_C_GATE_CHECK=1 .venv/Scripts/python -m emu_unicorn.gatecheck 300000000 \\
        --flash work/705J140.flash.bin --snap work/snap_main_now.bin
    IC705_C_BUS=1 IC705_C_GATE_CHECK=1 .venv/Scripts/python -m emu_unicorn.gatecheck 200000000 \\
        --flash work/ic9700/9700_150.flash.bin --eeprom work/ic9700/eeprom_after_init.bin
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
    ap.add_argument("steps", type=int)
    ap.add_argument("--flash", required=True, help="flash image; the radio is told from it")
    ap.add_argument("--snap", help="snapshot to start from")
    ap.add_argument("--eeprom", help="EEPROM image, to start from power-on")
    ap.add_argument("--spi4", help="the IC-705's part_a image (power-on)")
    a = ap.parse_args()
    if bool(a.snap) == bool(a.eeprom):
        ap.error("either --snap or --eeprom")
    n = a.steps
    m = compare._build(a).m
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
