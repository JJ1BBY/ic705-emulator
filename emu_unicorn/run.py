# SPDX-License-Identifier: GPL-2.0-only
"""Run the IC-705 firmware on the RZ/A1H model with Unicorn.

    .venv/Scripts/python -m emu_unicorn.run work/705J140.flash.bin [--steps N]
        [--save work/snap.bin] [--load work/snap.bin]

A snapshot (--save) holds the CPU context, RAM and the pickled peripheral
models (with dill); it is derived from the firmware, so keep it in work/.
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
import zlib
from pathlib import Path

import capstone
import unicorn
from unicorn import arm_const as A

from tools.rza1h import machine as M


def _choice(name: str, c: bool | None) -> str:
    """"on" (required), "off" or "auto" for one C component: an explicit c=True/False argument,
    else the environment variable (IC705_C_BUS / IC705_C_EXC: "1" on, "0" off), else auto."""
    if c is not None:
        return "on" if c else "off"
    return {"1": "on", "0": "off"}.get(os.environ.get(name, ""), "auto")


_warned: set[str] = set()


def _use_c(name: str, c: bool | None, ok_fn) -> bool:
    """C-2.2-7: the C version is the default. Explicitly required ("on") and not usable: raise;
    auto and not usable: one warning line on stderr and the Python version."""
    ch = _choice(name, c)
    if ch == "off":
        return False
    ok, why = ok_fn()
    if ok:
        return True
    if ch == "on":
        raise RuntimeError(f"{name}=1 but the C version is not usable: {why}")
    if name not in _warned:
        _warned.add(name)
        if name == "IC705_C_BUS":
            _warned.add("IC705_C_EXC")        # one line is enough when the C version as a whole is out
        print(f"emu_unicorn: C version not usable ({why}); using the Python version "
              f"(set {name}=0 to silence this)", file=sys.stderr)
    return False


class UnicornMachine:
    def __init__(self, flash: bytes, c: bool | None = None, bus: "M.Bus | None" = None):
        """c: True requires the C version, False the Python version, None (default) the C
        version when it can be built/loaded (environment IC705_C_BUS / IC705_C_EXC: "0" Python,
        "1" required). The Python version is the reference (compare.py) and the only one with
        track_pc, diagnostics and the Bus.seen / code-hook measuring tools.
        bus: another radio's wiring of the models (tools/rza1h/board7300.py); None is the
        IC-705's machine.Bus. The C register space runs another bus only when the bus names its own
        parts and update plan for it (c_parts and c_plan, tools/rza1h/rzabus.py CBus.attach);
        otherwise another bus needs c=False."""
        if len(flash) != M.FLASH_SIZE:
            raise ValueError(f"flash image must be {M.FLASH_SIZE} bytes")
        if bus is not None and c is not False and not (hasattr(bus, "c_parts") and hasattr(bus, "c_plan")):
            raise ValueError("this bus has no C wiring (c_parts, c_plan): it runs only with c=False (Python version)")
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
        # C-2.4 (c): 4 KiB target pages. Unicorn 2.1.4 leaves QEMU's ARM page size at its minimum,
        # 1 KiB (target/arm/cpu.c picks 4 KiB for ARMv7 under #if 0), so a TLB entry covered a quarter
        # of what it can; ARMv7 has no 1 KiB pages, and every mapping here is 4 KiB aligned. Works the
        # same with the patched and the PyPI Unicorn (it must come before the first mapping).
        uc.ctl_set_page_size(4096)
        uc.mem_map(M.FLASH_BASE, M.FLASH_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        uc.mem_write(M.FLASH_BASE, flash)
        uc.mem_map(M.RAM_BASE, M.RAM_SIZE)
        self.bus = M.Bus() if bus is None else bus
        self.bus.mem_read = lambda a, n: bytes(uc.mem_read(a, n))
        self.bus.mem_write = lambda a, d: uc.mem_write(a, d)
        # C-2.2-1: the slice loop and the register space in C (IC705_C_BUS=1);
        # the windows are then mapped by emu_unicorn/cfast/cslice.py
        from emu_unicorn.cfast import cexc as _cexc_probe, cslice as _cslice_probe
        c_bus = _use_c("IC705_C_BUS", c, _cslice_probe.available)
        for base, size, _ in M.PERIPHERAL_WINDOWS:
            if c_bus:
                break
            if self.use_mmio_map:
                # Unicorn 2 MMIO regions: the callbacks return/take the value
                # directly (no backing memory, no generic memory hook)
                uc.mmio_map(base, size, self._mmio_read, base, self._mmio_write, base)
            else:
                uc.mem_map(base, size)
                uc.hook_add(unicorn.UC_HOOK_MEM_READ | unicorn.UC_HOOK_MEM_WRITE,
                            self._mmio, begin=base, end=base + size - 1)
        self.unmapped: list[tuple] = []
        uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, self._unmapped)
        uc.hook_add(unicorn.UC_HOOK_MEM_READ_PROT, self._flash_read_while_manual,
                    begin=M.FLASH_BASE, end=M.FLASH_BASE + M.FLASH_SIZE - 1)
        self._attach_spibsc()
        uc.reg_write(A.UC_ARM_REG_CPSR, M.RESET_CPSR)
        uc.reg_write(A.UC_ARM_REG_C1_C0_2, 0x00F00000)   # CPACR: VFP/NEON access
        uc.reg_write(A.UC_ARM_REG_FPEXC, 0x40000000)     # FPEXC.EN
        self._nsacr_vfp(uc)
        # Exception entry: in C (emu_unicorn/cfast/cexc.c) when the
        # environment variable IC705_C_EXC is not "0", otherwise _exception below.
        # Both give the same registers and the same self.exceptions records.
        self._cexc = None
        self._cexc_mod = None
        self._cs = None
        self.exceptions: list[tuple] = []
        # The records above are for analysis tools only (compare.py, cfast/test_cexc.py); kept
        # only when IC705_KEEP_EXC=1 (those tools set it). Kept always they grew
        # every machine by about 4 MB a second of emulated time (31,000 exceptions a second;
        # 2026-12-18: the window 4.5 GB in 12 minutes, long tests 2-3 GB).
        self.keep_exceptions = os.environ.get("IC705_KEEP_EXC") == "1"
        self.uc = uc
        if c_bus:
            from emu_unicorn.cfast import cslice
            self._cs = cslice.CSlice(self)         # maps the windows; exception entry in C too
            self._cexc, self._cexc_mod = self._cs.exc, cslice
        elif _use_c("IC705_C_EXC", c, _cexc_probe.available):
            from emu_unicorn.cfast import cexc
            self._cexc = cexc.install(uc)
            self._cexc_mod = cexc
        else:
            uc.hook_add(unicorn.UC_HOOK_INTR, self._exception)
        self.cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
        self.cs_thumb = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)

    # Reading the PC through Unicorn costs about as much as the rest of an
    # MMIO access; analysis scripts that need Access.pc set track_pc = True.
    track_pc = False

    mmio_count = 0
    use_mmio_map = True

    # Busy-wait skipping. Peripheral models change state only between slices
    # (Bus.advance) or through accesses, so once the CPU has read the same
    # register POLL_REPEAT times in a row with the same result and no other
    # peripheral access in between, it would read that value until the end
    # of the slice: stop Unicorn there and count the rest of the slice as
    # spent (like WFE). Loops that also count their own iterations (timeouts
    # by loop count) run fewer iterations than they would; set skip_polls =
    # False for exact execution.
    skip_polls = True
    POLL_REPEAT = 32
    _poll_key = None
    _poll_n = 0
    poll_skips = 0

    @staticmethod
    def _fifo_read(addr: int) -> bool:
        """Data registers whose read takes a byte or word out of a FIFO (SD_BUF0, RSPI SPDR, SCIF
        SCFRDR): never counted as polling, because the stop at a polled register runs the reading
        instruction again and the word would be lost (the same test as fifo_read in cfast/cslice.c)."""
        return (addr == 0xE804E030
                or (0xE800C804 <= addr < 0xE800F000 and (addr - 0xE800C804) & 0x7FF == 0)
                or (0xE8007014 <= addr < 0xE800B000 and (addr - 0xE8007014) & 0x7FF == 0))

    def _mmio_read(self, uc, offset, size, base):
        self.mmio_count += 1
        pc = uc.reg_read(A.UC_ARM_REG_PC) if self.track_pc else 0
        v = self.bus.read(pc, base + offset, size)
        if self.skip_polls and not self._fifo_read(base + offset):
            key = (base + offset, size, v)
            if key == self._poll_key:
                self._poll_n += 1
                if self._poll_n == self.POLL_REPEAT:
                    self._polling = True
                    uc.emu_stop()
            else:
                self._poll_key, self._poll_n = key, 1
        return v

    def _mmio_write(self, uc, offset, size, value, base):
        self.mmio_count += 1
        self._poll_key = None
        pc = uc.reg_read(A.UC_ARM_REG_PC) if self.track_pc else 0
        self.bus.write(pc, base + offset, size, value)

    def _mmio(self, uc, access, addr, size, value, user):
        self.mmio_count += 1
        pc = uc.reg_read(A.UC_ARM_REG_PC) if self.track_pc else 0
        if access == unicorn.UC_MEM_READ:
            v = self.bus.read(pc, addr, size)
            uc.mem_write(addr, v.to_bytes(8, "little")[:size])
        else:
            self.bus.write(pc, addr, size, value)

    # Unicorn reports CPU exceptions through UC_HOOK_INTR but does not take them.
    # Take them as an ARMv7-A core would (ARM ARM B1.8): new mode, LR, SPSR,
    # I (and A) masked, T from SCTLR.TE, then PC = VBAR + vector offset.
    # intno: QEMU EXCP_* numbers (1 UDEF, 2 SWI, 3 PREFETCH_ABORT, 4 DATA_ABORT, 5 IRQ, 6 FIQ).
    EXC = {1: (0x1B, 0x04, 0), 2: (0x13, 0x08, 0), 3: (0x17, 0x0C, 4),
           4: (0x17, 0x10, 8), 5: (0x12, 0x18, 4), 6: (0x11, 0x1C, 4)}

    NSACR_VFP = 0x00000C00

    def _nsacr_vfp(self, uc=None) -> None:
        """MODEL_VERSION 15 (C-2.10): NSACR.CP10 / CP11 = 1. Unicorn runs the firmware in Non-secure state
        (SCR.NS = 1); with NSACR = 0 the firmware's CPACR reads gave 0 and its writes were ignored, so the
        RTOS never saved a thread's VFP registers (0x200057AC). With this and Unicorn patch 0007 (a VFP
        instruction is UNDEF while CPACR.cp10 is off) the RTOS's lazy VFP switch works as on the radio:
        a thread's first VFP instruction traps, the UNDEF handler (0x200050DC -> 0x200054DC) turns the VFP
        on and marks the thread, and its d0-d31 are saved and restored from then on."""
        (uc or self.uc).reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 1, 1, 1, 0, 2, self.NSACR_VFP))

    def _vfp_off(self) -> bool:
        """CPACR.cp10 is not full access (a thread the RTOS has not marked as a VFP user)."""
        return (self.cp15(1, 0, 0, 2) >> 20) & 3 != 3

    def _take_undef(self) -> None:
        """MODEL_VERSION 15: Unicorn stops at an UNDEF with UC_ERR_INSN_INVALID (no UC_HOOK_INTR); enter
        the UNDEF exception for the instruction at PC, LR = its address + 4 (ARM) or + 2 (Thumb)."""
        if self._cexc is not None:
            self._cexc_mod.take_undef(self._cexc)          # adds the 4 / 2 itself
            self._drain_exceptions()
        else:
            # (bit 0: Unicorn takes the Thumb state from a PC write)
            self.uc.reg_write(A.UC_ARM_REG_PC, (self.pc() + 3) if self.thumb() else self.pc() + 4)
            self._exception(self.uc, 1, None)
        self.undefs = getattr(self, "undefs", 0) + 1

    def cp15(self, crn: int, crm: int, opc1: int, opc2: int) -> int:
        return self.uc.reg_read(A.UC_ARM_REG_CP_REG, (15, 0, 0, crn, crm, opc1, opc2))

    def _exception(self, uc, intno, user):
        pc = uc.reg_read(A.UC_ARM_REG_PC)
        cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
        if getattr(self, "keep_exceptions", True):
            self.exceptions.append((pc, intno, cpsr))
        if intno not in self.EXC:
            uc.emu_stop()
            return
        mode, offset, lr_adjust = self.EXC[intno]
        thumb = bool(cpsr & 0x20)
        # pc is the preferred return address for SVC/UDEF (next instruction)
        lr = pc + lr_adjust
        sctlr = self.cp15(1, 0, 0, 0)
        new = (cpsr & ~0x1F & ~0x20) | mode | 0x80
        if intno in (3, 4, 5, 6):
            new |= 0x100
        if intno == 6:
            new |= 0x40
        if sctlr & (1 << 30):
            new |= 0x20
        uc.reg_write(A.UC_ARM_REG_CPSR, new)
        uc.reg_write(A.UC_ARM_REG_LR, lr)
        uc.reg_write(A.UC_ARM_REG_SPSR, cpsr)
        vbar = self.cp15(12, 0, 0, 0)
        if sctlr & (1 << 13):          # SCTLR.V: high vectors
            vbar = 0xFFFF0000
        uc.reg_write(A.UC_ARM_REG_PC, (vbar + offset) | (1 if new & 0x20 else 0))
        del thumb

    # While SPIBSC is in SPI operating mode (CMNCR.MD = 1, e.g. while the
    # firmware erases and programs the flash), the flash is not memory-mapped
    # on the real chip. The flash window is made unreadable then; a read
    # is recorded in flash_reads_while_manual and allowed to continue (the
    # emulator still returns the old contents, the real chip would not).
    flash_reads_while_manual: list

    def _attach_spibsc(self) -> None:
        self.flash_reads_while_manual = []
        self.bus.spibsc.on_mode = self._flash_mode

    def _flash_mode(self, manual: bool) -> None:
        prot = unicorn.UC_PROT_EXEC if manual else unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC
        self.uc.mem_protect(M.FLASH_BASE, M.FLASH_SIZE, prot)

    def _flash_read_while_manual(self, uc, access, addr, size, value, user):
        self.flash_reads_while_manual.append((uc.reg_read(A.UC_ARM_REG_PC), addr, size, self.bus.ticks))
        uc.mem_protect(M.FLASH_BASE, M.FLASH_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        self._reprotect = True
        if self._cs is not None:
            self._cs.sh.reprotect = 1
        return True

    _reprotect = False

    def _unmapped(self, uc, access, addr, size, value, user):
        self.unmapped.append((uc.reg_read(A.UC_ARM_REG_PC), access, addr, size, value))
        return False

    def pc(self) -> int:
        return self.uc.reg_read(A.UC_ARM_REG_PC)

    def thumb(self) -> bool:
        return bool(self.uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20)

    def disasm(self, addr: int, count: int = 10, thumb: bool = False) -> str:
        try:
            code = bytes(self.uc.mem_read(addr, count * 4))
        except unicorn.UcError:
            return "  (unreadable)"
        cs = self.cs_thumb if thumb else self.cs
        return "\n".join(f"  {i.address:08x}: {i.mnemonic} {i.op_str}"
                         for i in list(cs.disasm(code, addr))[:count])

    def take_irq(self) -> None:
        """Enter the IRQ exception (as if signalled before the next instruction)."""
        if self._cexc is not None:
            self._cexc_mod.take_irq(self._cexc)
            self._drain_exceptions()
        else:
            self._exception(self.uc, 5, None)
        self.irqs_taken += 1

    def _drain_exceptions(self) -> None:
        """Move the exceptions recorded in C into self.exceptions (in order)."""
        if self._cexc is not None:
            got = self._cexc_mod.drain(self._cexc)          # always emptied in C
            if getattr(self, "keep_exceptions", True):
                self.exceptions.extend(got)

    def _wait_hint(self, pc: int) -> int:
        """Size of the WFE/WFI at pc (0 if it is something else)."""
        try:
            if self.thumb():
                w = int.from_bytes(self.uc.mem_read(pc, 2), "little")
                return 2 if w in (0xBF20, 0xBF30) else 0
            w = int.from_bytes(self.uc.mem_read(pc, 4), "little")
        except unicorn.UcError:
            return 0
        return 4 if w & 0x0FFFFFFE == 0x0320F002 else 0      # WFE 02 / WFI 03, any cond

    SNAPSHOT_MAGIC = b"ic705-cleanroom-snapshot/1\n"

    def save_snapshot(self, path: Path) -> None:
        import pickle

        import dill
        bus_read, bus_write = self.bus.mem_read, self.bus.mem_write
        self.bus.mem_read = self.bus.mem_write = None     # they close over uc
        self.bus.spibsc.on_mode = None
        try:
            state = {
                "context": pickle.dumps(self.uc.context_save()),
                "ram": bytes(self.uc.mem_read(M.RAM_BASE, M.RAM_SIZE)),
                # the peripheral state is in the bus models; the windows'
                # backing memory only exists with use_mmio_map = False
                "windows": ([] if self.use_mmio_map else
                            [bytes(self.uc.mem_read(b, n)) for b, n, _ in M.PERIPHERAL_WINDOWS]),
                "bus": dill.dumps(self.bus),
                "steps_done": self.steps_done,
                "model_version": M.MODEL_VERSION,
            }
        finally:
            self.bus.mem_read, self.bus.mem_write = bus_read, bus_write
            self.bus.spibsc.on_mode = self._flash_mode
        path.write_bytes(self.SNAPSHOT_MAGIC + zlib.compress(pickle.dumps(state), 1))

    def load_snapshot(self, path: Path) -> None:
        """Restore a snapshot made by save_snapshot() on a machine built from the
        same flash image (only load files you made yourself: this unpickles)."""
        import pickle

        import dill
        data = path.read_bytes()
        if not data.startswith(self.SNAPSHOT_MAGIC):
            raise ValueError(f"{path} is not a snapshot")
        state = pickle.loads(zlib.decompress(data[len(self.SNAPSHOT_MAGIC):]))
        ver = state.get("model_version", 1)
        if ver != M.MODEL_VERSION:
            import warnings
            warnings.warn(f"{path}: snapshot from model version {ver}, models are now "
                          f"{M.MODEL_VERSION}; it may behave differently (make a new one)",
                          stacklevel=2)
        self.uc.context_restore(pickle.loads(state["context"]))
        self._nsacr_vfp()                      # snapshots before MODEL_VERSION 15 have NSACR = 0
        self.uc.mem_write(M.RAM_BASE, state["ram"])
        if not self.use_mmio_map:
            for (b, _, _), blob in zip(M.PERIPHERAL_WINDOWS, state["windows"]):
                self.uc.mem_write(b, blob)
        uc = self.uc
        self.bus = dill.loads(state["bus"])
        # analysis scripts may have patched methods on the instance (bus._note,
        # bus.advance); those closures refer to the old machine, so drop them
        for name in list(vars(self.bus)):
            if callable(getattr(type(self.bus), name, None)):
                delattr(self.bus, name)
        self.bus.ensure_models()
        self._attach_spibsc()
        self.bus.mem_read = lambda a, n: bytes(uc.mem_read(a, n))
        self.bus.mem_write = lambda a, d: uc.mem_write(a, d)
        if self._cs is not None:
            self._cs.attach(self.bus)          # the registers move into C
        self.steps_done = state["steps_done"]
        self.resume = True

    steps_done = 0
    resume = False

    _GP_REGS = tuple(getattr(A, f"UC_ARM_REG_R{i}") for i in range(13))

    # Slices: `chunk` instructions while the CPU is using peripherals; when a
    # slice touched none and took no interrupt, the next one is twice as long
    # (up to MAX_CHUNK) but never runs past the next timer/display/GPU event
    # (Bus.next_event), so interrupts are not delivered later than before.
    # A WFE ends a slice early and the rest of it counts as idle time, so
    # long quiet slices also skip idle time up to the next event.
    MAX_CHUNK = 400_000
    INSNS_PER_TICK = 12           # ~400 MHz core vs 32 MHz P0 timer clock
    adaptive = True
    # T-3: after an IRQ was taken, a slice of SHORT_SLICE instructions (at most SHORT_BUDGET in a
    # row) while another interrupt waits behind the running handler, so that it is taken soon
    # after the handler's EOI (a real GIC signals it at once); 0 = off
    SHORT_SLICE = 256
    SHORT_BUDGET = 8
    _tick_rest = 0
    # per-slice statistics printed by main() (pmr_seen, blocked, irq_masked);
    # they cost a few register reads per slice, so they are off by default
    diagnostics = False

    # compare.py: a chain hash over every slice (ticks, pc, IRQ line, IRQ taken);
    # the C slice loop (emu_unicorn/cfast/cslice.c) computes the same
    chain_on = False
    chain_h = 0xCBF29CE484222325

    def run(self, steps: int, chunk: int = 5_000, stall_chunks: int = 400) -> dict:
        r = self._run(steps, chunk, stall_chunks)
        if not getattr(self, "keep_exceptions", True):
            self._empty_gic_trace()
            self._trim_serial()
        return r

    SERIAL_KEEP = 65536                 # bytes of a serial record kept before it is cut
    PANEL_KEEP = 64                     # frames of the panel link's frames_in kept when it is cut

    def _trim_serial(self) -> None:
        """The serial models keep every byte the firmware sent (Rspi.tx, Scif.tx) and the panel link
        every frame (frames_in): about 8.6 KB a second of emulated time, the buffers doubling (the
        window grew 600 MB in 9 hours, 2026-12-19). Nothing reads Rspi.tx while the machine runs (its
        peers get each byte as it goes): cut whole. A Scif.tx is read by its peers from their mark
        `seen`: only what all of them have passed is cut and their marks moved back, and not at all
        when something else holds it (no `seen`: e.g. emu_unicorn/sublink.py counts its length).
        frames_in: the last PANEL_KEEP frames kept, the handshake's mark `frames_at` moved back.
        The DSP link's peer on RSPI3 (bus.dspver) keeps every 4-byte frame in `log` (6.4 KB a second,
        2026-12-19: the 2-hour run still stepped 5, 9, 16 MB): emptied past SERIAL_KEEP bytes, nothing
        reads it while the machine runs.
        Kept whole with IC705_KEEP_EXC=1 (the analysis tools)."""
        bus = self.bus
        dsp = getattr(bus, "dspver", None)
        if dsp is not None:
            cb = getattr(getattr(dsp, "bus", None), "_cbus", None)
            if type(dsp).__name__ == "CDsp" and cb is not None:
                import ctypes
                n = ctypes.c_uint32()
                cb.L.rza_dsp_buf(cb.c, 1, ctypes.byref(n))
                if n.value > self.SERIAL_KEEP:
                    cb.L.rza_dsp_buf_set(cb.c, 1, b"", 0)
            elif isinstance(getattr(dsp, "log", None), list) and len(dsp.log) > self.SERIAL_KEEP // 4:
                dsp.log.clear()
        for r in getattr(bus, "rspi", None) or ():
            if len(r.tx) > self.SERIAL_KEEP:
                r.tx.clear()
        scifs = getattr(bus, "scif", None) or ()
        if any(len(sc.tx) > self.SERIAL_KEEP for sc in scifs):
            holders = [v for v in vars(bus).values() if getattr(v, "scif", None) is not None]
            for sc in scifs:
                n = len(sc.tx)
                if n <= self.SERIAL_KEEP:
                    continue
                mine = [h for h in holders if h.scif is sc]
                if any(not isinstance(getattr(h, "seen", None), int) for h in mine):
                    continue
                cut = min([h.seen for h in mine] + [n])
                if cut <= self.SERIAL_KEEP // 2:
                    continue
                del sc.tx[:cut]
                for h in mine:
                    h.seen -= cut
        panel, hs = getattr(bus, "panel", None), getattr(bus, "panel_hs", None)
        fr = getattr(panel, "frames_in", None)
        if fr is not None and len(fr) > 64 * self.PANEL_KEEP and type(panel).__module__.startswith("tools.rza1h"):
            n = len(fr)
            keep = list(fr)[-self.PANEL_KEEP:]
            panel.frames_in = keep
            if hs is not None and isinstance(getattr(hs, "frames_at", None), int):
                hs.frames_at = max(0, hs.frames_at - (n - len(keep)))

    def _empty_gic_trace(self) -> None:
        """The GIC's record of every raise / ack / eoi (gic.trace; read by compare.py, which sets
        IC705_KEEP_EXC=1). About 60,000 entries a second of emulated time
        (1 MB); kept it grew the window to 4.8 GB in 38 minutes and then took 4 GB more at once
        (the C buffer doubles, 2026-12-18)."""
        g = getattr(self.bus, "gic", None)
        cb = getattr(g, "_cb", None)
        if cb is not None and getattr(cb, "c", None):
            if cb.L.rza_gic_trace_count(cb.c):
                cb.L.rza_gic_trace_clear(cb.c)
        elif g is not None and isinstance(getattr(g, "trace", None), list):
            g.trace.clear()

    def _run(self, steps: int, chunk: int = 5_000, stall_chunks: int = 400) -> dict:
        if self._cs is not None:
            return self._cs.run(steps, chunk, stall_chunks)
        pc = self.pc() if self.resume else M.RESET_PC
        self.resume = True
        done = 0
        self.wait_hints = 0
        self.irqs_taken = 0
        self.irq_masked = collections.Counter()
        self.pmr_seen = collections.Counter()
        self.blocked = collections.Counter()
        history: list[tuple] = []
        slices = 0
        status = "step limit"
        span = chunk
        uc = self.uc
        cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
        diag = self.diagnostics
        budget, short_next = 0, False
        while done < steps:
            n = min(span, steps - done)
            if span > chunk:
                nxt = self.bus.next_event()
                if nxt is not None:
                    n = min(n, max(chunk, (nxt - self.bus.ticks) * self.INSNS_PER_TICK))
            if short_next:
                n = min(n, self.SHORT_SLICE)
            mmio0, irq0 = self.mmio_count, self.irqs_taken
            self._polling = False
            self._poll_key = None
            try:
                uc.emu_start(pc | (1 if cpsr & 0x20 else 0), 0xFFFFFFFF, count=n)
            except unicorn.UcError as e:
                # Unicorn rejects WFE (the RTOS idle task: dsb; sev; wfe; wfe; b).
                # Treat it as a no-op hint: step over it; interrupts are
                # delivered at the end of the slice as usual.
                size = self._wait_hint(self.pc())
                if e.errno == unicorn.UC_ERR_INSN_INVALID and not size and self._vfp_off():
                    self._take_undef()                 # MODEL_VERSION 15: the RTOS's lazy VFP switch
                elif e.errno != unicorn.UC_ERR_INSN_INVALID or not size:
                    status = f"error: {e}"
                    break
                else:
                    uc.reg_write(A.UC_ARM_REG_PC, self.pc() + size)
                    self.wait_hints += 1
            self._drain_exceptions()
            if self._polling:
                self.poll_skips += 1
            if self._reprotect:
                self._reprotect = False
                if self.bus.spibsc.manual:
                    self._flash_mode(True)
            done += n
            t = self._tick_rest + n
            self._tick_rest = t % self.INSNS_PER_TICK
            self.bus.advance(t // self.INSNS_PER_TICK)
            if diag:
                self.pmr_seen[self.bus._get(0xE8202004, 1)] += 1
                g = self.bus.gic
                if g.pending & g.enabled and not g.irq_line():
                    self.blocked[(self.bus._get(g.DIST, 1) & 1, self.bus._get(g.CPU, 1) & 1,
                                  self.bus._get(g.CPU + 4, 1), tuple(g.active))] += 1
            cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
            irq = self.bus.irq_line()
            taken = 0
            if irq:
                if cpsr & 0x80:
                    if diag:
                        self.irq_masked[self.pc() & ~0xFF] += 1
                else:
                    self.take_irq()
                    cpsr = uc.reg_read(A.UC_ARM_REG_CPSR)
                    taken = 1
            pc = uc.reg_read(A.UC_ARM_REG_PC)
            if taken:
                budget = self.SHORT_BUDGET
            short_next = False
            if budget > 0 and self.SHORT_SLICE > 0 and self.bus.gic.waiting():
                short_next = True
                budget -= 1
            if self.chain_on:
                from emu_unicorn.cfast.chain import chain_step
                self.chain_h = chain_step(self.chain_h, self.bus.ticks, pc, 1 if irq else 0, taken)
            if self.adaptive and self.mmio_count == mmio0 and self.irqs_taken == irq0:
                span = min(span * 2, self.MAX_CHUNK)
            else:
                span = chunk
            # stall check: a full register snapshot every 8th slice (reading
            # registers through Unicorn is slow), over the same window length
            slices += 1
            if slices % 8:
                continue
            snap = (pc, self.irqs_taken) + tuple(self.uc.reg_read(r) for r in self._GP_REGS)
            history.append(snap)
            if len(history) > stall_chunks // 8:
                history.pop(0)
                if len(set(history)) <= 3:
                    status = "stalled (same PCs and registers, no interrupt progress)"
                    break
        self.steps_done += done
        return {"status": status, "steps": done, "total": self.steps_done,
                "pc": self.pc(), "thumb": self.thumb()}


# Fields the start-up code compares to decide whether the EEPROM holds valid
# settings (notes/emulator.md). The bytes are copied from the program at run
# time, never stored in this repository. Where they are in the program differs
# between versions (Japanese 1.40: signature block at 0x202E27B9; export 1.41:
# 0x318 bytes later), so they are found by their layout (`eeprom_fields`):
#   signature block  128 bytes starting with "SX4075 V" (compared by 0x20077D78 in 1.40)
#   version string    16 bytes at signature + 0x80, also "SX4075 V..." (0x20077DC8 in 1.40)
#   format name       16 bytes at the address stored at signature - 0x21, a string
#                     starting with "IcomCloneFormat" (0x20077F80 in 1.40)
PROGRAM_BASE = 0x20005000
SIGNATURE_TO_VERSION = 0x80
SIGNATURE_TO_NAME_POINTER = -0x21
EEPROM_CONSTANTS = [(0x355A1, b"\x06")]   # format number, compared with 6 (0x2002D674 in 1.40)


def eeprom_fields(program: bytes) -> list[tuple[int, bytes]]:
    """(logical EEPROM address, bytes) of the fields that mark the EEPROM as formatted, found in
    `program` (the decompressed program, loaded at PROGRAM_BASE)."""
    tag = b"SX4075 V"
    found = []
    i = program.find(tag)
    while i >= 0:
        v, p = i + SIGNATURE_TO_VERSION, i + SIGNATURE_TO_NAME_POINTER
        if p >= 0 and program[v:v + len(tag)] == tag:
            name_at = int.from_bytes(program[p:p + 4], "little") - PROGRAM_BASE
            if 0 <= name_at < len(program) and program[name_at:name_at + 15] == b"IcomCloneFormat":
                found.append((i, v, name_at))
        i = program.find(tag, i + 1)
    if len(found) != 1:
        raise ValueError(f"the EEPROM format fields were not found in the program ({len(found)} candidates)")
    sig, ver, name = found[0]
    return [(0x3FCC0, program[ver:ver + 16]),         # firmware version string
            (0x3FF80, program[sig:sig + 128]),        # signature block
            (0x3D430, program[name:name + 16])]       # format name


def format_eeprom(m: UnicornMachine, flash: bytes) -> None:
    from tools.rza1h.program_image import program_extract
    from tools.rza1h.peers import eeprom_write_logical
    for logical, data in eeprom_fields(program_extract(flash)) + EEPROM_CONSTANTS:
        eeprom_write_logical(m.bus.i2c_bus0, logical, data)


def eeprom_image(m: UnicornMachine) -> bytes:
    """The 2 Mbit EEPROM (I2C 0x50-0x53, 64 KiB each) as one 256 KiB image."""
    mem = m.bus.i2c_bus0
    return b"".join(bytes(mem._mem(dev)) for dev in range(0x50, 0x54))


def load_eeprom(m: UnicornMachine, image: bytes) -> None:
    mem = m.bus.i2c_bus0
    for i, dev in enumerate(range(0x50, 0x54)):
        mem.pointer_bytes[dev] = 2
        mem.memory[dev] = bytearray(image[i * 0x10000:(i + 1) * 0x10000])


def attach_spi_flash(m: UnicornMachine, image: bytes, channel: int = 4):
    """Put a serial flash holding `image` (e.g. work/705J140/part_a.img) on an
    RSPI channel."""
    from tools.rza1h.peers import SpiFlashPeer
    peer = SpiFlashPeer(image)
    m.bus.rspi[channel].peer = peer.byte
    m.bus.rspi[channel].select_end = peer.end
    return peer


def insert_sd(m: UnicornMachine, image_path: Path, size: int = 4 * 1024 ** 3, format_new: bool = True):
    """Insert an SD card whose contents are the image file (created and
    formatted as FAT32 if missing). Returns the card."""
    from tools.rza1h.fat32 import Fat32
    from tools.rza1h.sdhi import SdCard, open_image
    new = not Path(image_path).exists()
    img = open_image(str(image_path), size)
    if new and format_new:
        Fat32.format(img)
        img.flush()
    card = SdCard(img, str(image_path))
    m.bus.sdhi.insert(card)
    return card


def screenshot(m: UnicornMachine, prefix: Path) -> list[str]:
    """Write one PNG per configured VDC5 graphics layer; return a summary."""
    from tools.rza1h import display
    out = []
    for name in display.LAYERS:
        lay = display.layer(m.bus._get, name)
        if not lay.configured:
            out.append(f"{name}: not configured")
            continue
        try:
            img = display.render(lay, lambda a, n: bytes(m.uc.mem_read(a, n)))
        except (ValueError, unicorn.UcError) as e:
            out.append(f"{name}: {e}")
            continue
        path = prefix.with_name(f"{prefix.name}_{name}.png")
        img.save(path)
        out.append(f"{name}: {lay.width}x{lay.lines} {lay.format_name} at 0x{lay.base:08x} -> {path}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flash", type=Path)
    ap.add_argument("--steps", type=int, default=50_000_000)
    ap.add_argument("--log", type=int, default=0, help="print the first N MMIO accesses")
    ap.add_argument("--load", type=Path, help="resume from a snapshot made with --save")
    ap.add_argument("--save", type=Path, help="write a snapshot at the end")
    ap.add_argument("--formatted-eeprom", action="store_true",
                    help="start with the EEPROM fields that mark it as initialised")
    ap.add_argument("--spi4", type=Path, help="part_a image for the serial flash on RSPI channel 4")
    ap.add_argument("--eeprom", type=Path, help="256 KiB EEPROM image to start with (made with --save-eeprom)")
    ap.add_argument("--save-eeprom", type=Path, help="write the EEPROM image at the end")
    ap.add_argument("--screenshot", type=Path, help="write PNGs of the VDC5 layers (path prefix)")
    ap.add_argument("--sd", type=Path, help="SD card image file (created as a 4 GiB FAT32 card if missing)")
    a = ap.parse_args(argv)
    flash = a.flash.read_bytes()
    m = UnicornMachine(flash, c=False)       # diagnostics need the Python version
    if a.formatted_eeprom and not a.load:
        format_eeprom(m, flash)
    if a.spi4:
        attach_spi_flash(m, a.spi4.read_bytes())
    if a.eeprom and not a.load:
        load_eeprom(m, a.eeprom.read_bytes())
    if a.load:
        m.load_snapshot(a.load)
    if a.sd:
        insert_sd(m, a.sd)
    m.diagnostics = True
    r = m.run(a.steps)
    if a.save:
        m.save_snapshot(a.save)
    if a.save_eeprom:
        a.save_eeprom.write_bytes(eeprom_image(m))
    if a.screenshot:
        print("\n".join(screenshot(m, a.screenshot)))
    uc = m.uc
    print(f"status: {r['status']}  steps: {r['steps']} (total {r['total']})  pc: 0x{r['pc']:08x}  thumb: {r['thumb']}")
    regs = ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "sp", "lr", "cpsr")
    print("  " + "  ".join(f"{n}={uc.reg_read(getattr(A, 'UC_ARM_REG_' + n.upper())):08x}" for n in regs))
    print("\nnear pc:")
    print(m.disasm(r["pc"] - (8 if r["thumb"] else 16), 12, r["thumb"]))
    print(f"\nMMIO registers touched: {len(m.bus.seen)}")
    for (kind, addr, size), n in sorted(m.bus.seen.items(), key=lambda x: (x[0][1], x[0][0])):
        print(f"  {kind} {addr:08x}/{size} x{n:<8d} {M.name(addr)}")
    for acc in m.bus.log[:a.log]:
        print(f"  pc={acc.pc:08x} {acc.kind} {acc.addr:08x}/{acc.size} = {acc.value:#x} {M.name(acc.addr)}")
    print(f"\nexceptions taken: {len(m.exceptions)}")
    for pc, intno, cpsr in m.exceptions[:8]:
        print(f"  pc={pc:08x} intno={intno} cpsr={cpsr:08x}")
    print(f"  VBAR={m.cp15(12, 0, 0, 0):08x} SCTLR={m.cp15(1, 0, 0, 0):08x}")
    g = m.bus.gic
    print(f"IRQs taken: {m.irqs_taken}  enabled IDs: {sorted(g.enabled)}")
    print(f"  acknowledged: {dict(g.acks)}  pending: {sorted(g.pending)}  active: {g.active}")
    print(f"  ICCPMR values per slice: {dict(m.pmr_seen)}")
    print(f"  pending but not deliverable (DDCR, CICR, PMR, active): {m.blocked.most_common(6)}")
    print(f"  IRQ pending but CPSR.I set (by 256-byte PC block): {m.irq_masked.most_common(8)}")
    if m.unmapped:
        print("\nunmapped accesses (first 10):")
        for pc, acc, addr, size, val in m.unmapped[:10]:
            print(f"  pc={pc:08x} access={acc} addr={addr:08x} size={size} value={val:#x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
