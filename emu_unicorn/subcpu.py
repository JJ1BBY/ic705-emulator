# SPDX-License-Identifier: GPL-2.0-only
"""The IC-705 sub-CPU (STM32L051R8, Cortex-M0+) on Unicorn (notes/sub-cpu-emulator.md).

The peripherals are tools/stm32l0/bus.py; this file is the CPU: memory, the MMIO
hooks, exception entry and return, and sleep (WFI/WFE). Unicorn runs M-profile code
but does not deliver interrupts by itself, so an exception is entered here as the
core does it (an 8-word frame, the vector from VTOR) with LR set to a return address
of our own (`RETURN`) instead of an EXC_RETURN value; reaching it pops the frame.

    m = SubCpu(flash_image)
    m.run(cycles)

With emu_unicorn/cfast/subfast.c usable (the default; IC705_SUB_C=0 turns it off) the run loop, the
exception entry and return and the peripheral models (tools/stm32l0/c/stm32l0.c, seen through
tools/stm32l0/cbus.CBus) are all in C; the Python code below is then only the books and the
snapshots, and stays the reference for the C (notes/sub-cpu-in-tools.md 3.8).
"""

from __future__ import annotations

import ctypes
import os
import struct

from unicorn import UC_ARCH_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc, UcError
from unicorn import arm_const as A

from tools.stm32l0 import cbus
from tools.stm32l0.bus import Bus

FLASH_BASE, FLASH_SIZE = 0x08000000, 0x10000
EEPROM_BASE, EEPROM_SIZE = 0x08080000, 0x800
SRAM_BASE, SRAM_SIZE = 0x20000000, 0x2000
GPIO_BASE = 0x50000000
SYSMEM_BASE, SYSMEM_SIZE = 0x1FF00000, 0x100000      # system memory, device info (UID, flash size)
RETURN = 0x1FFFFF00                                   # our exception return address (Thumb: +1)
SLICE = 20_000                                        # instructions between peripheral updates


def _cstate(name: str, idx: int, kind=int, default=0):
    """An attribute of the run loop: in C (subfast.c subcpu_state) when the C version runs, else in
    __dict__ under the same name (so a snapshot holds the same keys either way)."""
    def get(self):
        st = self.__dict__.get("_st")
        if st is None:
            return self.__dict__.get(name, default)
        v = st[idx]
        return bool(v) if kind is bool else v

    def set_(self, v):
        st = self.__dict__.get("_st")
        if st is None:
            self.__dict__[name] = v
        else:
            st[idx] = int(v)
    return property(get, set_)


class SubCpu:
    def __init__(self, flash: bytes, eeprom: bytes | None = None):
        if len(flash) != FLASH_SIZE:
            raise ValueError("the sub-CPU flash image is 64 KiB")
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_M0)
        uc.mem_map(0, FLASH_SIZE)                     # boot from main flash: aliased at 0
        uc.mem_write(0, flash)
        uc.mem_map(FLASH_BASE, FLASH_SIZE)
        uc.mem_write(FLASH_BASE, flash)
        uc.mem_map(EEPROM_BASE, 0x1000)
        if eeprom:
            uc.mem_write(EEPROM_BASE, eeprom[:EEPROM_SIZE])
        uc.mem_map(SYSMEM_BASE, SYSMEM_SIZE)
        uc.mem_write(0x1FF8007C, struct.pack("<H", 64))   # flash size in KiB (RM0377 device signature)
        uc.mem_write(RETURN, b"\x00\xbf" * 8)            # NOPs; never executed (the hook stops first)
        # the RAM: memory of our own, so that the idle skip in C can compare it without a copy
        self._ram = (ctypes.c_uint8 * SRAM_SIZE)()
        uc.mem_map_ptr(SRAM_BASE, SRAM_SIZE, 7, self._ram)
        from emu_unicorn.cfast import subfast
        L = self._L = subfast.usable()
        self._fast = self._sp = None
        self.__dict__["_st"] = None
        if L is not None:
            # everything in C: the block hook that counts instructions (and the idle skip: rounds of the
            # main loop that only poll the GPIO inputs are counted without being executed; IC705_SUB_SKIP=0
            # executes them all), the exception return, the MMIO windows, the models and the run loop
            skip = 0 if os.environ.get("IC705_SUB_SKIP", "1") == "0" else 1
            sp = L.subcpu_create(subfast.handle(uc), ctypes.addressof(self._ram), RETURN, skip, SLICE)
            if not sp:
                raise RuntimeError("subfast: subcpu_create failed")
            self._sp = sp
            self._fast = L.subcpu_fast(sp).contents
            self.bus = cbus.CBus(L, L.subcpu_bus(sp))
            self.__dict__["_st"] = (ctypes.c_int64 * subfast.C_N).from_address(L.subcpu_state(sp))
        else:
            self.bus = Bus()
            for base, size in ((0x40000000, 0x30000), (GPIO_BASE, 0x2000), (0xE0000000, 0x100000)):
                uc.mmio_map(base, size, self._mmio_read, base, self._mmio_write, base)
            self.bus.mem_read = lambda a, n: bytes(uc.mem_read(a, n))
            self.bus.mem_write = self._bus_mem_write
            uc.hook_add(UC_HOOK_BLOCK, self._on_block)
            uc.hook_add(UC_HOOK_CODE, self._on_return, begin=RETURN, end=RETURN + 1)
        from tools.stm32l0 import keys
        keys.release_all(self.bus.adc)                # the board: no key held (ladders at full scale)
        self._pm = None                              # PRIMASK after the last run (None: read it)
        self.executed = 0
        self.active = []                             # exceptions being handled, innermost last
        self.sleeping = False
        self.returning = False
        self.steps = 0
        sp, pc = struct.unpack_from("<II", flash, 0)
        uc.reg_write(A.UC_ARM_REG_SP, sp)
        self.pc = pc | 1

    pc = _cstate("pc", 0)
    sleeping = _cstate("sleeping", 1, bool, False)
    precise = _cstate("precise", 2, bool, False)  # run() stops at the next timer event (set by a link that waits on it)
    steps = _cstate("steps", 3)
    executed = _cstate("executed", 4)

    @property
    def returning(self) -> bool:
        return self.__dict__.get("returning", False)   # (the Python loop only: C pops the frame itself)

    @returning.setter
    def returning(self, v) -> None:
        self.__dict__["returning"] = v

    @property
    def active(self) -> list:
        """The exceptions being handled, innermost last (in C: a copy)."""
        st = self.__dict__.get("_st")
        if st is None:
            return self.__dict__.setdefault("active", [])
        from emu_unicorn.cfast import subfast
        return [st[subfast.C_ACTIVE + i] for i in range(st[subfast.C_NACTIVE])]

    @active.setter
    def active(self, v) -> None:
        st = self.__dict__.get("_st")
        if st is None:
            self.__dict__["active"] = list(v)
            return
        from emu_unicorn.cfast import subfast
        if len(v) > subfast.C_ACTIVE_MAX:
            raise ValueError("SubCpu.active: too many nested exceptions for the C version")
        for i, e in enumerate(v):
            st[subfast.C_ACTIVE + i] = e
        st[subfast.C_NACTIVE] = len(v)

    @property
    def _pm(self):
        st = self.__dict__.get("_st")
        if st is None:
            return self.__dict__.get("_pm")
        return None if st[5] < 0 else st[5]

    @_pm.setter
    def _pm(self, v) -> None:
        st = self.__dict__.get("_st")
        if st is None:
            self.__dict__["_pm"] = v
        else:
            st[5] = -1 if v is None else int(v)

    # ---- snapshots (pickle / dill) -------------------------------------------------------
    # A Unicorn object cannot be pickled: the state is the CPU context, the memory that can
    # change (SRAM, EEPROM, the flash and its alias at 0) and the peripheral models (tools/
    # stm32l0/bus.py, plain Python objects once mem_read / mem_write are taken off; the C models
    # are saved as such a Bus: CBus.to_py / load_py, so a snapshot loads with either version).
    _MEM = ((0, FLASH_SIZE), (FLASH_BASE, FLASH_SIZE), (EEPROM_BASE, 0x1000), (SRAM_BASE, SRAM_SIZE))

    # CONTROL before the stack pointers (it selects which one SP is), XPSR after PRIMASK
    _REGS = (A.UC_ARM_REG_CONTROL, A.UC_ARM_REG_MSP, A.UC_ARM_REG_PSP,
             *(getattr(A, f"UC_ARM_REG_R{i}") for i in range(13)), A.UC_ARM_REG_LR,
             A.UC_ARM_REG_PRIMASK, A.UC_ARM_REG_XPSR)

    def __getstate__(self) -> dict:
        import pickle
        bus = self.bus
        if isinstance(bus, cbus.CBus):
            b = bus.to_py()
            b.mem_read = b.mem_write = b.gpio_sync = None
            bus_blob = pickle.dumps(b)
        else:
            rd, wr, sync = bus.mem_read, bus.mem_write, bus.__dict__.get("gpio_sync")
            bus.mem_read = bus.mem_write = bus.gpio_sync = None
            try:
                bus_blob = pickle.dumps(bus)
            finally:
                bus.mem_read, bus.mem_write, bus.gpio_sync = rd, wr, sync
        # the registers one by one: a Unicorn context of the M-profile core holds pointers of this
        # process (restoring it in another process crashed: access violation)
        return {"regs": [(r, self.uc.reg_read(r)) for r in self._REGS],
                "mem": [bytes(self.uc.mem_read(a, n)) for a, n in self._MEM],
                "bus": bus_blob,
                "vars": {k: getattr(self, k) for k in ("executed", "active", "sleeping", "returning", "steps", "pc")}}

    def __setstate__(self, st: dict) -> None:
        import pickle
        self.__init__(st["mem"][1])                   # a new Unicorn with the same mappings and hooks
        for (a, _), data in zip(self._MEM, st["mem"]):
            self.uc.mem_write(a, data)
        for r, v in st["regs"]:
            self.uc.reg_write(r, v)
        bus = pickle.loads(st["bus"])
        if isinstance(self.bus, cbus.CBus):
            self.bus.load_py(bus)
        else:
            bus.mem_read, bus.mem_write = self.bus.mem_read, self.bus.mem_write
            bus.gpio_sync = None
            self.bus = bus
        self._pm = None
        for k, v in st["vars"].items():
            if k == "returning" and self._fast is not None:
                continue
            setattr(self, k, v)
        self._touch()

    # ---- memory ------------------------------------------------------------------------
    def _touch(self) -> None:
        """Something outside the CPU happened (a change of an input or of RAM made by Python): the idle
        skip starts again (subfast.c `dirty`)."""
        if self._fast is not None:
            self._fast.dirty = 1

    def _bus_mem_write(self, addr: int, data: bytes) -> None:      # DMA into RAM
        self._touch()
        self.uc.mem_write(addr, data)

    def _mmio_read(self, uc, offset, size, base):
        return self.bus.read(base + offset, size)

    def _mmio_write(self, uc, offset, size, value, base):
        self.bus.write(base + offset, size, value)

    @property
    def idle(self) -> bool:
        """The CPU is in a loop that only polls the GPIO inputs (the idle skip has found its period and
        nothing has happened since): it does nothing else until an exception or a change of an input."""
        f = self._fast
        return bool(f is not None and f.skip_on and f.period_known and f.have and not f.dirty and not self.active)

    def _on_block(self, uc, addr, size, ud):
        self.executed += max(1, size // 2)

    def _on_return(self, uc, addr, size, ud):
        self.returning = True
        uc.emu_stop()

    def read(self, addr: int, n: int) -> bytes:
        return bytes(self.uc.mem_read(addr, n))

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    # ---- exceptions (the Python version; subfast.c does the same in C) -------------------------
    def _primask(self) -> int:
        if self._pm is not None:
            return self._pm
        return self.uc.reg_read(A.UC_ARM_REG_PRIMASK) & 1

    def _maybe_take(self) -> bool:
        nv = self.bus.nvic
        exc = nv.next_exception()
        if exc is None or self._primask():
            return False
        if self.active and nv.exception_priority(exc) >= nv.exception_priority(self.active[-1]):
            return False
        self._enter(exc)
        return True

    def _enter(self, exc: int) -> None:
        uc, nv = self.uc, self.bus.nvic
        regs = [uc.reg_read(r) for r in (A.UC_ARM_REG_R0, A.UC_ARM_REG_R1, A.UC_ARM_REG_R2, A.UC_ARM_REG_R3,
                                         A.UC_ARM_REG_R12, A.UC_ARM_REG_LR)]
        xpsr = uc.reg_read(A.UC_ARM_REG_XPSR)
        sp = uc.reg_read(A.UC_ARM_REG_SP)
        pad = sp & 4
        sp = (sp - 32 - pad) & 0xFFFFFFFF
        xpsr_saved = (xpsr | 1 << 24) | (1 << 9 if pad else 0)
        uc.mem_write(sp, struct.pack("<8I", *regs, self.pc & ~1, xpsr_saved))
        uc.reg_write(A.UC_ARM_REG_SP, sp)
        uc.reg_write(A.UC_ARM_REG_LR, RETURN | 1)
        uc.reg_write(A.UC_ARM_REG_XPSR, (xpsr & ~0x1FF) | exc | 1 << 24)
        vec = self.u32(nv.vtor + 4 * exc)
        self.pc = vec | 1
        nv.taken(exc)
        self.active.append(exc)
        self.sleeping = False

    def _return(self) -> None:
        uc = self.uc
        sp = uc.reg_read(A.UC_ARM_REG_SP)
        r0, r1, r2, r3, r12, lr, pc, xpsr = struct.unpack("<8I", self.read(sp, 32))
        for reg, v in zip((A.UC_ARM_REG_R0, A.UC_ARM_REG_R1, A.UC_ARM_REG_R2, A.UC_ARM_REG_R3,
                           A.UC_ARM_REG_R12, A.UC_ARM_REG_LR), (r0, r1, r2, r3, r12, lr)):
            uc.reg_write(reg, v)
        sp += 32 + (4 if xpsr >> 9 & 1 else 0)
        uc.reg_write(A.UC_ARM_REG_SP, sp)
        uc.reg_write(A.UC_ARM_REG_XPSR, xpsr & ~(1 << 9))
        exc = self.active.pop() if self.active else 0
        self.bus.nvic.returned(exc)
        self.pc = pc | 1

    # ---- running -------------------------------------------------------------------------
    @property
    def waiting(self) -> bool:
        """Nothing happens in the CPU until its next timer event or a change from outside: it sleeps
        (WFI) or it is in its polling loop (`idle`), and no exception is pending."""
        if self._sp is not None:
            return bool(self._L.subcpu_waiting(self._sp))
        if self.returning:
            return False
        if self.sleeping:
            if self.bus.wake:
                return False
        elif not self.idle:
            return False
        return self.bus.nvic.next_exception() is None

    def run(self, cycles: int) -> None:
        """Run for about `cycles` core cycles (instructions taken as one cycle each)."""
        if self._sp is not None:
            err = self._L.subcpu_run(self._sp, cycles)
            if err:
                if err < 0:
                    raise RuntimeError(f"sub-CPU: error {err} (more than 32 nested exceptions)")
                raise UcError(err)
            return
        bus = self.bus
        precise = self.precise
        nvic = bus.nvic
        end = bus.cycles + cycles
        while bus.cycles < end:
            if nvic.pending & nvic.enabled or nvic.pend_sv or nvic.pend_systick:
                if self._maybe_take():
                    continue
            if self.sleeping:
                if bus.wake:
                    bus.wake = False
                    self.sleeping = False
                    continue
                step = bus.cycles_to_next_event()
                step = min(end - bus.cycles, step) if step else end - bus.cycles
                bus.advance(max(1, step))
                continue
            n = min(SLICE, end - bus.cycles)
            if precise:                               # stop where the next timer event is due
                ev = bus.cycles_to_next_event()
                if ev and ev < n:
                    n = ev
            self.returning = False
            self.executed = 0
            try:
                self.uc.emu_start(self.pc, 0, count=n)
            finally:
                self.pc = self.uc.reg_read(A.UC_ARM_REG_PC) | 1
            executed = self.executed
            self.steps += 1
            bus.advance(max(1, executed))
            if self.returning:
                self._return()
                continue
            if executed < n and self._at_sleep():
                self.sleeping = True

    def _at_sleep(self) -> bool:
        """Stopped right after a WFI or WFE (Unicorn halts on them)."""
        pc = self.pc & ~1
        try:
            prev = struct.unpack("<H", self.read(pc - 2, 2))[0]
        except Exception:
            return False
        return prev in (0xBF30, 0xBF20)            # WFI, WFE
