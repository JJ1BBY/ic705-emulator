# SPDX-License-Identifier: GPL-2.0-only
"""The machine of a radio described by a board table (tools/rza1h/board.py): UnicornMachine on its bus, reset by
its watchdog. emu_unicorn/run7300.py and the IC-9700 (emu_unicorn/radio.py) use it."""

from __future__ import annotations

from typing import Callable

from emu_unicorn.run import UnicornMachine


def machine(flash: bytes, make_bus: Callable, c: bool | None = None, setup: Callable | None = None) -> UnicornMachine:
    """make_bus(): a new BoardBus. c: None the C version when usable (IC705_C_BUS), True the C version, False the
    Python version. setup(m) runs on every new machine, also after a reset."""
    m = UnicornMachine(flash, c=c, bus=make_bus())
    m.resets = []                  # (bus ticks, pc) of every watchdog reset
    m.after_reset = []             # callables (machine) run after a reset: hooks do not survive it
    m.remake = lambda flash: machine(flash, make_bus, c=m._cs is not None, setup=setup)
    if setup is not None:
        setup(m)
    m.bus.wdt.on_reset = m.uc.emu_stop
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
# on-chip RAM]: the flash (as written so far), the on-chip RAM, and what BoardBus.carry_over takes along.
def reset(m: UnicornMachine) -> None:
    """Reset the machine in place after a watchdog overflow: a new machine from the flash as it is now,
    with what a reset keeps carried over; `m` stays the same object (its state is replaced)."""
    from tools.rza1h import machine as M
    old = m.bus
    ram = bytes(m.uc.mem_read(M.RAM_BASE, M.RAM_SIZE))
    keep = {k: m.__dict__[k] for k in ("after_reset", "steps_done", "cs0_writes") if k in m.__dict__}
    keep["resets"] = m.resets + [(old.ticks, m.pc())]
    n = m.remake(bytes(m.uc.mem_read(M.FLASH_BASE, M.FLASH_SIZE)))
    n.uc.mem_write(M.RAM_BASE, ram)
    n.bus.carry_over(old)
    n.__dict__.update(keep)
    # the same object for the caller, the new machine inside: m's own attribute dict gets the new
    # machine's contents and the new machine shares it, so every name for the machine (m, and the
    # objects the closures of earlier machine() calls hold) sees the same state after any number
    # of resets
    d = m.__dict__
    d.clear()
    d.update(n.__dict__)
    n.__dict__ = d
    for fn in keep["after_reset"]:
        fn(m)
