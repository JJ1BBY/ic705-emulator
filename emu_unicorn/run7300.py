# SPDX-License-Identifier: GPL-2.0-only
"""Run the IC-7300 firmware.

The flash image comes from tools/ic7300dat (`flash`); the tools here also take the DAT itself
(flash_from: side A only, as `flash` writes it). The machine is the IC-705's
UnicornMachine with the IC-7300 wiring of the models (tools/rza1h/board7300.py).
Like the IC-705, it runs on the C version of the slice loop and register space when that can be built
(Bus7300.c_parts / c_plan); IC705_C_BUS=0 (or machine(..., c=False)) runs the Python
version, the reference.

    .venv/Scripts/python -m emu_unicorn.run7300 work/ic7300/7300_143.flash.bin --steps 300000000
    .venv/Scripts/python -m emu_unicorn.run7300 firmware/7300_143.dat --steps 300000000
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import unicorn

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
CS0_SIZE = 0x00100000


def is_dat(data: bytes) -> bool:
    """An IC-7300 update file (its lengths and MD5s check out), not a flash image."""
    from tools.ic7300dat import format as F
    return len(data) != F.FLASH_SIZE and not F.check(data)


def flash_from(path: Path) -> bytes:
    """The 16 MiB flash image from `path`: a flash image as it is, or an IC-7300 DAT made into one
    (tools/ic7300dat main_flash_image, side A)."""
    data = Path(path).read_bytes()
    if is_dat(data):
        from tools.ic7300dat import format as F
        return F.main_flash_image(F.parse(data))
    return data


def machine(flash: bytes, c: bool | None = None, cs0_log: bool | None = None) -> UnicornMachine:
    """c: None (default) the C version when usable (IC705_C_BUS: "0" Python, "1" required), True the C
    version, False the Python version. cs0_log: keep the stores to CS0 in m.cs0_writes
    (None: IC7300_CS0_LOG=1 turns it on)."""
    import os
    if cs0_log is None:
        cs0_log = os.environ.get("IC7300_CS0_LOG") == "1"
    m = UnicornMachine(flash, c=c, bus=Bus7300())
    m.bus.sync_rx.version_addrs = dict(EXPECTED_VERSION_ADDRS)
    m.uc.mem_map(0, CS0_SIZE)
    m.cs0_log = cs0_log
    m.cs0_writes = []
    m.resets = []                  # (bus ticks, pc) of every watchdog reset
    m.after_reset = []             # callables (machine) run after a reset: hooks do not survive it

    def cs0(uc, access, addr, size, value, user):
        if len(m.cs0_writes) < 10000:
            m.cs0_writes.append((uc.reg_read(unicorn.arm_const.UC_ARM_REG_PC), addr, size, value))
    if cs0_log:
        m.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, cs0, begin=0, end=CS0_SIZE - 1)
    m.bus.wdt.on_reset = m.uc.emu_stop
    sleep_at_standby(m)
    run_once = m.run

    def run(steps: int, *args, **kw) -> dict:
        """UnicornMachine.run, and a reset of the machine whenever the watchdog asks for one (the run
        goes on after the reset until `steps` instructions in all)."""
        done = 0
        while True:
            r = run_once(steps - done, *args, **kw)
            done += r["steps"]
            if r["status"].startswith("stalled") and m.asleep and done < steps:
                continue               # asleep at the standby WFI: the same PC and registers, as they should be
            if not m.bus.wdt.reset_requested:
                r["steps"] = done
                return r
            reset(m)
            if done >= steps:
                return {"status": "step limit", "steps": done, "total": m.steps_done, "pc": m.pc(),
                        "thumb": m.thumb()}
    m.run = run
    return m


# What an internal reset by the watchdog keeps [G: the manual's reset chapter is not checked for the
# on-chip RAM]: the flash (as written so far), the on-chip RAM, the EEPROM, the SD card, the levels on
# the pins (keys, lines from other boards), the front unit's table, and WRCSR (WOVF stays set; WRCSR
# is cleared by a power-on reset only, hardware manual 12.3.3).
def reset(m: UnicornMachine) -> None:
    """Reset the machine in place after a watchdog overflow: a new machine from the flash as it is now,
    with what a reset keeps carried over; `m` stays the same object (its state is replaced)."""
    from tools.rza1h import machine as M
    old = m.bus
    flash = bytes(m.uc.mem_read(M.FLASH_BASE, M.FLASH_SIZE))
    ram = bytes(m.uc.mem_read(M.RAM_BASE, M.RAM_SIZE))
    resets = m.resets + [(old.ticks, m.pc())]
    after, cs0_writes, steps = m.after_reset, m.cs0_writes, m.steps_done
    n = machine(flash, c=m._cs is not None, cs0_log=m.cs0_log)
    n.uc.mem_write(M.RAM_BASE, ram)
    nb = n.bus
    nb.riic[2].targets.memory = old.riic[2].targets.memory
    for i, v in enumerate(list(old.ports.inputs)):
        nb.ports.inputs[i] = v                    # in place: with the C version the levels live in C
    nb.front.table[:] = old.front.table
    nb.sync_rx.versions = dict(old.sync_rx.versions)
    nb.wdt.wrcsr = old.wdt.wrcsr
    card = old.sdhi.card
    if card is not None:
        nb.sdhi.insert(card)
    n.resets, n.after_reset, n.cs0_writes, n.steps_done = resets, after, cs0_writes, steps
    # the same object for the caller, the new machine inside: m's own attribute dict gets the new
    # machine's contents and the new machine shares it, so every name for the machine (m, and the
    # objects the closures of earlier machine() calls hold) sees the same state after any number
    # of resets
    d = m.__dict__
    d.clear()
    d.update(n.__dict__)
    n.__dict__ = d
    for fn in after:
        fn(m)


def sleep_at_standby(m: UnicornMachine) -> None:
    """Make the standby WFI (STANDBY_WFI) wait for an interrupt, as on the chip. Unicorn runs a WFI
    as a no-op: switched off, the program then woke at once and waited 10 ms again on OSTM1 before
    the next WFI, reading the timer and port 1 about 900 000 times per emulated second (0.009x of
    real time). Here, with no interrupt waiting, the slice
    ends at the WFI and its rest counts as idle time (the run loop's skipped-poll path), and the next
    slice starts at the WFI again; once an interrupt has been taken (the power key's IRQ7, a timer),
    the WFI lets the program go on, as the chip does after the handler returns."""
    m.asleep = False
    m.woke = False
    m.standby_press = None                        # power_on_at_standby: (hold_ticks,) to press here
    take = m.take_irq

    def take_irq() -> None:
        if m.asleep:
            m.woke = True                         # an interrupt taken while asleep at the WFI
        take()
    m.take_irq = take_irq

    def at_wfi(uc, addr, size, user):
        if m.standby_press is not None:
            (hold,), m.standby_press = m.standby_press, None
            if hold is None:
                m.bus.power_key()
            else:
                m.bus.power_key(hold_ticks=hold)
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

    if m._cs is not None:
        c_sleep(m)
        return
    m.uc.hook_add(unicorn.UC_HOOK_CODE, at_wfi, begin=STANDBY_WFI, end=STANDBY_WFI)


def c_sleep(m: UnicornMachine) -> None:
    """The same WFI sleep on the C version of the slice loop. The C loop takes interrupts
    itself (m.take_irq is not called), so "an interrupt was taken while asleep" is read from its count of
    interrupts taken (cs_shared.irqs_total, never reset) against the count when the CPU went to sleep; and
    the rest of the slice is marked idle with cs_shared.polling, as m._polling marks it in the Python loop."""
    sh = m._cs.sh
    m.sleep_mark = sh.irqs_total

    def sleep(uc) -> None:
        m.asleep, m.woke = True, False
        m.sleep_mark = sh.irqs_total
        uc.emu_stop()

    def at_wfi(uc, addr, size, user):
        if m.standby_press is not None:
            (hold,), m.standby_press = m.standby_press, None
            if hold is None:
                m.bus.power_key()
            else:
                m.bus.power_key(hold_ticks=hold)
            sleep(uc)                             # the key's IRQ7 is taken here and wakes the WFI
            return
        if (m.asleep and sh.irqs_total != m.sleep_mark) or m.woke or m.bus.irq_line():
            m.woke = False
            m.asleep = False                      # the WFI runs as a no-op: the program goes on
            return
        sh.polling = 1                            # the rest of the slice is idle time
        sleep(uc)                                 # stopped before the WFI: the next slice starts at it

    m.uc.hook_add(unicorn.UC_HOOK_CODE, at_wfi, begin=STANDBY_WFI, end=STANDBY_WFI)
    m._cs._own_hooks = len(m.uc._callbacks)       # the machine's own hooks (rest-next keeping stays on)


def power_on_at_standby(m: UnicornMachine, hold_ticks: int | None = None) -> None:
    """Press the power key the next time the CPU reaches the standby WFI (once), for hold_ticks P0
    ticks (default: the bus's POWER_HOLD_TICKS, 0.3 s). The slice ends there, so the IRQ7 interrupt is
    taken at the WFI as on the real chip. The press is made by the WFI's own hook (sleep_at_standby):
    a second code hook at the same address is not called once the first one has stopped the CPU."""
    m.standby_press = (hold_ticks,)


# Front unit status table (tools/rza1h/board7300.py FrontLink), found by changing one byte at a time
# and looking at the screen: 19-23 touch panel, 24-25 main dial
# count (high byte first; one count = one tuning step), 27-28 twin PBT, 29 a second tuning knob,
# 13-18 keys (bit 7 of 15 and 17 seen to act). The other bytes are not known.
TOUCH_STATE, TOUCH_XY, MAIN_DIAL = 19, 20, 24


def front_set(m: UnicornMachine, changes: dict[int, int]) -> None:
    """Change bytes of the front unit's status table and send the whole table to the program."""
    f = m.bus.front
    for k, v in changes.items():
        f.table[k] = v & 0xFF
    f.send(b"\x00" + bytes(f.table))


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
    m = machine(flash_from(a.flash))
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
