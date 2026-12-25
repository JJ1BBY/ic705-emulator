# SPDX-License-Identifier: GPL-2.0-only
"""Run the IC-7300 firmware.

The flash image comes from tools/ic7300dat (`flash`). The machine is the IC-705's
UnicornMachine with the IC-7300 wiring of the models (tools/rza1h/board7300.py).
Like the IC-705, it runs on the C version of the slice loop and register space when that can be built
(speed stage 3; Bus7300.c_parts / c_plan); IC705_C_BUS=0 (or machine(..., c=False)) runs the Python
version, the reference.

    .venv/Scripts/python -m emu_unicorn.run7300 work/ic7300/7300_143.flash.bin --steps 300000000
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import unicorn

from emu_unicorn import board_run
from emu_unicorn.radio import front_set          # noqa: F401 (also used by name from here)
from emu_unicorn.run import UnicornMachine
from tools.rza1h.board7300 import Bus7300

# The WFI of the "off" loop (0x20029914) in program 1.43.
# The emulator runs a WFI as a no-op, so the program spends almost no time asleep there; the
# power key is pressed when the CPU reaches it, as a key pressed on the real radio while it
# is off would wake it from that WFI.
STANDBY_WFI = 0x20029B14


# The versions the start-up check (0x2002A3C0) expects from the parts behind SCIF5, as 'd.dd' text in
# program 1.43: part 0 at 0x2002A4A8, part 2 at 0x2002A4B8, part 4 at
# 0x2002A4C0. The emulator answers the program's version requests with them, read from the program
# when asked; they are not copied into this file. Without an answer, part 0's version stays blank and
# the program reports the DSP as not working.
EXPECTED_VERSION_ADDRS = {0: 0x2002A4A8, 2: 0x2002A4B8, 4: 0x2002A4C0}


# The external bus space CS0 (0x00000000-) has nothing behind it here. After an SD card is inserted
# the program stores through a pointer that is still 0 (0x2006B470: byte at 0x68); on the radio the
# store goes out on the external bus and the program goes on, so the emulator maps the first 1 MiB
# as plain memory. With cs0_log (machine(..., cs0_log=True) or IC7300_CS0_LOG=1) it also keeps the first
# 10 000 stores there in `m.cs0_writes` (pc, address, size, value). The log is off by default: a memory
# write hook makes Unicorn check every store the program makes, anywhere (the main screen ran about 1.5
# times slower with it). The stores themselves are the same.
CS0_SIZE = 0x00100000               # (mapped as Board.ram, tools/rza1h/board7300.py)


def machine(flash: bytes, c: bool | None = None, cs0_log: bool | None = None) -> UnicornMachine:
    """c: None (default) the C version when usable (IC705_C_BUS: "0" Python, "1" required), True the C
    version, False the Python version (speed stage 3-5). cs0_log: keep the stores to CS0 in m.cs0_writes
    (None: IC7300_CS0_LOG=1 turns it on)."""
    import os
    if cs0_log is None:
        cs0_log = os.environ.get("IC7300_CS0_LOG") == "1"

    def setup(m: UnicornMachine) -> None:
        m.bus.sync_rx.version_addrs = dict(EXPECTED_VERSION_ADDRS)
        m.cs0_log = cs0_log
        m.cs0_writes = []

        def cs0(uc, access, addr, size, value, user):
            if len(m.cs0_writes) < 10000:
                m.cs0_writes.append((uc.reg_read(unicorn.arm_const.UC_ARM_REG_PC), addr, size, value))
        if cs0_log:
            m.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, cs0, begin=0, end=CS0_SIZE - 1)
        sleep_at_standby(m)
    return board_run.machine(flash, Bus7300, c, setup)


reset = board_run.reset


def sleep_at_standby(m: UnicornMachine) -> None:
    """The Python version of the slice loop: make the standby WFI (STANDBY_WFI) wait for an interrupt, as on the
    chip. With no interrupt waiting, the slice ends at the WFI and
    its rest counts as idle time (the run loop's skipped-poll path), and the next slice starts at the WFI
    again; once an interrupt has been taken (the power key's IRQ7, a timer), the WFI lets the program go on,
    as the chip does after the handler returns. The C version does this itself, without a hook and without an
    address (cfast/cslice.c at_wfi): there, nothing is installed here."""
    if m._cs is not None:
        return
    m.woke = False
    take = m.take_irq

    def take_irq() -> None:
        if m.asleep:
            m.woke = True                         # an interrupt taken while asleep at the WFI
        take()
    m.take_irq = take_irq

    def at_wfi(uc, addr, size, user):
        if m.standby_press is not None:
            m.press_power_now()
            m.asleep, m.woke = True, False        # the key's IRQ7 is taken here and wakes the WFI
            uc.emu_stop()
            return
        if m.woke or m.bus.irq_line():
            m.woke = False
            m.asleep = False                      # the WFI runs as a no-op: the program goes on
            return
        m.asleep = True
        m._polling = True                         # the rest of the slice is idle time
        uc.emu_stop()                             # stopped before the WFI: the next slice starts at it
    m.uc.hook_add(unicorn.UC_HOOK_CODE, at_wfi, begin=STANDBY_WFI, end=STANDBY_WFI)


def power_on_at_standby(m: UnicornMachine, hold_ticks: int | None = None) -> None:
    """Press the power key the next time the CPU reaches the standby WFI (once), for hold_ticks P0
    ticks (default: the bus's POWER_HOLD_TICKS, 0.3 s). The slice ends there, so the IRQ7 interrupt is
    taken at the WFI as on the real chip."""
    m.standby_press = (hold_ticks,)


# Front unit status table (tools/rza1h/board7300.py FrontLink), found by changing one byte at a time
# and looking at the screen: 19-23 touch panel, 24-25 main dial
# count (high byte first; one count = one tuning step), 27-28 twin PBT, 29 a second tuning knob,
# 13-18 keys (bit 7 of 15 and 17 seen to act). The other bytes are not known.
TOUCH_STATE, TOUCH_XY, MAIN_DIAL = 19, 20, 24


def touch(m: UnicornMachine, x: int, y: int, down: bool = True) -> None:
    """Touch (or release) the panel at screen pixel (x, y)."""
    front_set(m, {TOUCH_STATE: 0 if down else 1, TOUCH_XY: x >> 8, TOUCH_XY + 1: x,
                  TOUCH_XY + 2: y >> 8, TOUCH_XY + 3: y})


def tap(m: UnicornMachine, x: int, y: int, hold: int = 30_000_000, after: int = 200_000_000) -> None:
    touch(m, x, y, True)
    m.run(hold)
    touch(m, x, y, False)
    m.run(after)


def dial(m: UnicornMachine, steps: int) -> None:
    """Turn the main dial by `steps` counts (negative: the other way) [G: direction not checked]."""
    f = m.bus.front
    n = ((f.table[MAIN_DIAL] << 8) | f.table[MAIN_DIAL + 1]) + steps
    front_set(m, {MAIN_DIAL: (n >> 8) & 0xFF, MAIN_DIAL + 1: n & 0xFF})


# Calling a function of the program from a test (in place of what a resident part would do):
# interrupts masked, a stack in RAM the program does not use, and a
# return address that stops the CPU, in the unused RAM the program's MMU table leaves executable (the
# CS0 space is not executable there: a return to it was a prefetch abort).
CALL_STACK_TOP = 0x207F0000
CALL_RETURN = 0x2038FF00


def call(m: UnicornMachine, addr: int, *args: int, thumb: bool = False, limit: int = 200_000_000) -> int:
    """Run the program's function at addr with r0-r3 = args and return r0. The CPU's registers
    (and the VFP's) are put back afterwards, so the program goes on where it was."""
    from unicorn import arm_const as A
    uc = m.uc
    regs = [A.UC_ARM_REG_R0 + i for i in range(13)] + [A.UC_ARM_REG_SP, A.UC_ARM_REG_LR, A.UC_ARM_REG_PC,
                                                       A.UC_ARM_REG_CPSR]
    saved = [uc.reg_read(r) for r in regs]
    uc.mem_write(CALL_RETURN, (0xEAFFFFFE).to_bytes(4, "little"))      # b .
    for i, v in enumerate(args):
        uc.reg_write(A.UC_ARM_REG_R0 + i, v & 0xFFFFFFFF)
    uc.reg_write(A.UC_ARM_REG_CPSR, (saved[-1] & ~0x20) | 0xC0)       # IRQ/FIQ masked, ARM state
    uc.reg_write(A.UC_ARM_REG_SP, CALL_STACK_TOP)
    uc.reg_write(A.UC_ARM_REG_LR, CALL_RETURN)
    done = {}

    def back(uc_, a, size, user):
        done["r0"] = uc_.reg_read(A.UC_ARM_REG_R0)
        uc_.emu_stop()
    h = uc.hook_add(unicorn.UC_HOOK_CODE, back, begin=CALL_RETURN, end=CALL_RETURN)
    try:
        # in slices, with the peripherals' time going on between them (the flash model's erase and
        # program take time: the writer waits for the status register's busy bit)
        pc, n, chunk = addr | (1 if thumb else 0), 0, 20_000
        while "r0" not in done and n < limit:
            uc.emu_start(pc, 0xFFFFFFFF, count=chunk)
            n += chunk
            m.bus.advance(chunk // m.INSNS_PER_TICK)
            pc = uc.reg_read(A.UC_ARM_REG_PC) | (1 if uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20 else 0)
    finally:
        uc.hook_del(h)
        for r, v in zip(regs, saved):
            uc.reg_write(r, v)
    if "r0" not in done:
        raise RuntimeError(f"the call to {addr:#x} did not return within {limit} instructions")
    return done["r0"]


# The program's own side-mark writer (program 1.43): r0 != 0 copies
# the 16 bytes at r1 to the flash's side mark at 0x7F0000 (the loaders then use side B), r0 = 0 writes
# 0xFF (side A). The version mark it compares with is in the loader at flash 0x4F00.
SIDE_MARK_WRITER = 0x20024D60
VERSION_MARK = 0x18004F00
SIDE_MARK = 0x187F0000
UPDATE_DONE_FLAG = 0x20390306     # set by the update after the mark: the off loop then resets (0x20029A9C)


def choose_side(m: UnicornMachine, side: str) -> None:
    """Write the side mark with the program's own function, as its SD update does, and set the flag
    that makes the program reset by the watchdog the next time it is switched off."""
    call(m, SIDE_MARK_WRITER, 1 if side == "b" else 0, VERSION_MARK)
    m.uc.mem_write(UPDATE_DONE_FLAG, b"\x01")


def report(m: UnicornMachine, top: int = 25) -> str:
    """Where the CPU is, which interrupts the firmware enabled, the most-used peripheral registers."""
    lines = [f"pc {m.pc():#010x} ({'Thumb' if m.thumb() else 'ARM'})  ticks {m.bus.ticks:,}"]
    g = m.bus.gic
    en = sorted(getattr(g, "enabled", ()) or ())
    if en:
        lines.append("GIC enabled: " + " ".join(str(i) for i in en))
    seen = getattr(m.bus, "seen", None)
    if seen:
        lines.append(f"peripheral registers touched: {len(seen)}")
        from tools.rza1h.machine import name
        for (kind, addr, size), n in seen.most_common(top):
            lines.append(f"  {n:>10,}  {kind} {addr:#010x} /{size}  {name(addr)}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flash", type=Path)
    ap.add_argument("--steps", type=int, default=100_000_000)
    ap.add_argument("--save", type=Path, help="snapshot at the end")
    ap.add_argument("--load", type=Path, help="start from a snapshot")
    ap.add_argument("--power", action="store_true",
                    help="press the power key when the program first sleeps in its off loop")
    a = ap.parse_args(argv)
    from emu_unicorn.radio import image_of
    try:
        m = machine(image_of(a.flash, "ic7300"))
    except (OSError, ValueError) as e:
        ap.error(str(e))
    if a.load:
        m.load_snapshot(a.load)
    if a.power:
        power_on_at_standby(m)
    t0 = time.time()
    r = m.run(a.steps)
    print(f"{r.get('status')} after {r.get('total', 0):,} instructions, {time.time() - t0:.1f} s")
    print(report(m))
    if a.save:
        m.save_snapshot(a.save)
        print(f"saved {a.save}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
