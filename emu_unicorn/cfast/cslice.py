# SPDX-License-Identifier: GPL-2.0-only
"""C-2.2-1: the slice loop and the MMIO dispatch in C (cslice.dll = cslice.c +
cexc.c + tools/rza1h/c/rzabus.c). Used by UnicornMachine when the environment
variable IC705_C_BUS is not "0" (C-2.2-7: the C version is the default; "0" selects the Python version,
"1" requires the C version).

Models stay Python. Per slice one Python call (Bus.advance + Bus.irq_line);
Python hooks of the models are called back from the C register space.
Build: `python -m emu_unicorn.cfast.cslice`."""
from __future__ import annotations

import collections
import ctypes
import os
import subprocess
import sys
from pathlib import Path

import unicorn

from emu_unicorn.cfast.cexc import handle
from tools.rza1h import machine as M
from tools.rza1h import rzabus

HERE = Path(__file__).resolve().parent
UC_DIR = Path(unicorn.__file__).resolve().parent
DLL = HERE / "cslice.dll"
SOURCES = [HERE / "cslice.c", HERE / "cexc.c", rzabus.CDIR / "rzabus.c", rzabus.CDIR / "rzabus.h"]
_lib = None

from emu_unicorn.cfast.chain import CHAIN_INIT  # noqa: E402


def build() -> Path:
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-shared", "-target", "x86_64-windows-gnu",
           "-I", str(UC_DIR / "include"), str(HERE / "cslice.c"), str(rzabus.CDIR / "rzabus.c"),
           "-o", str(DLL.with_suffix(".new.dll"))]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)
    new = DLL.with_suffix(".new.dll")
    try:
        os.replace(new, DLL)
    except PermissionError:
        # another emulator has the library loaded: Windows lets a loaded file be renamed, not replaced
        os.replace(DLL, DLL.with_suffix(f".old{os.getpid()}.dll"))
        os.replace(new, DLL)
    return DLL


class Shared(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in
                ("mmio_count", "poll_skips", "wait_hints", "irqs_taken", "tick_rest", "done",
                 "chain_h", "ticks_now", "poll_val")] + \
               [(n, ctypes.c_int32) for n in
                ("uc_err", "error", "reprotect", "polling", "skip_polls", "poll_repeat",
                 "adaptive", "chain_on")] + \
               [(n, ctypes.c_uint32) for n in
                ("ins_per_tick", "max_chunk", "pc_out", "poll_addr", "poll_size", "poll_n")] + \
               [(n, ctypes.c_int32) for n in ("poll_valid", "short_n", "short_k", "pad")] + \
               [("irqs_total", ctypes.c_uint64)]          # interrupts taken, never reset (run7300's WFI sleep)


REST = ctypes.CFUNCTYPE(None)
REST_NEXT = ctypes.CFUNCTYPE(ctypes.c_int64)
REST_PART = ctypes.CFUNCTYPE(None, ctypes.c_int)
REPROTECT = ctypes.CFUNCTYPE(None)


def lib() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        os.add_dll_directory(str(UC_DIR / "lib"))
        if not DLL.exists() or DLL.stat().st_mtime < max(p.stat().st_mtime for p in SOURCES):
            build()
        L = rzabus.load(DLL)
        missing = L.cs_init()
        if missing:
            raise RuntimeError(f"cslice: {missing} Unicorn functions not found in unicorn.dll")
        vp = ctypes.c_void_p
        L.cs_create.argtypes = [vp, vp]
        L.cs_create.restype = vp
        L.cs_shared_ptr.argtypes = [vp]
        L.cs_shared_ptr.restype = ctypes.POINTER(Shared)
        L.cs_exc.argtypes = [vp]
        L.cs_exc.restype = vp
        L.cs_map.argtypes = [vp, ctypes.c_uint32, ctypes.c_uint32]
        L.cs_set_callbacks.argtypes = [vp, REST, REST_NEXT, REPROTECT, REST_PART]
        L.cs_run.argtypes = [vp, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint64]
        L.cs_run.restype = ctypes.c_int
        L.cs_rest_next_mode.argtypes = [vp, ctypes.c_int]
        L.cs_rest_next_stats.argtypes = [vp, ctypes.POINTER(ctypes.c_uint64)]
        L.cexc_take_irq.argtypes = [vp]
        L.cexc_pending.argtypes = [vp]
        L.cexc_pending.restype = ctypes.c_uint32
        L.cexc_oom.argtypes = [vp]
        L.cexc_drain.argtypes = [vp, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
        L.cexc_drain.restype = ctypes.c_uint32
        _lib = L
    return _lib


def available() -> tuple[bool, str]:
    """(True, "") when the shared library can be built/loaded here, else (False, reason).
    lib() builds the DLL with zig the first time (or when a source is newer)."""
    try:
        lib()
        return True, ""
    except Exception as e:            # noqa: BLE001 - any failure means "not usable"
        return False, f"{type(e).__name__}: {e}"


# same interface as emu_unicorn.cfast.cexc, for the exception record of this DLL
def take_irq(ctx: int) -> None:
    lib().cexc_take_irq(ctx)


def drain(ctx: int) -> list[tuple[int, int, int]]:
    L = lib()
    n = L.cexc_pending(ctx)
    if not n:
        return []
    if L.cexc_oom(ctx):
        raise MemoryError("cexc: the record buffer could not grow")
    buf = (ctypes.c_uint32 * (3 * n))()
    k = L.cexc_drain(ctx, buf, n)
    return [(buf[3 * i], buf[3 * i + 1], buf[3 * i + 2]) for i in range(k)]


class CSlice:
    def __init__(self, m):
        """m: the UnicornMachine (its uc and bus exist; PERIPHERAL_WINDOWS are not mapped yet)."""
        if not m.use_mmio_map:
            raise NotImplementedError("the C version needs use_mmio_map = True (use c=False)")
        L = lib()
        self.m = m
        self.cb = rzabus.CBus([(b, s) for b, s, _ in M.PERIPHERAL_WINDOWS], lib=L)
        self.cs = L.cs_create(handle(m.uc), self.cb.c)
        if not self.cs:
            raise RuntimeError("cs_create failed")
        self.sh = L.cs_shared_ptr(self.cs).contents
        self.exc = L.cs_exc(self.cs)
        for base, size, _ in M.PERIPHERAL_WINDOWS:
            if L.cs_map(self.cs, base, size):
                raise RuntimeError(f"uc_mmio_map {base:#x} failed")
        self.cb.on_error = self._on_error
        self._cbs = (REST(self._rest), REST_NEXT(self._rest_next), REPROTECT(self._reprotect),
                     REST_PART(self._rest_part))
        L.cs_set_callbacks(self.cs, *self._cbs)
        self.cb.bus = m.bus
        self.cb.attach(m.bus)
        # C-2.9: Bus._next_event_rest is kept in C while no Python code runs (cslice.c, struct cs).
        # IC705_C_REST_NEXT=0: ask Python every time; =check: ask every time and count the answers that
        # differ from the kept one (rest_next_stats). Python hooks in Unicorn other than the machine's own
        # (a test's code hook) run Python outside the C bus, so with them the value is not kept.
        v = os.environ.get("IC705_C_REST_NEXT", "1")
        self.rest_next_mode = 0 if v == "0" else 2 if v == "check" else 1
        self._own_hooks = len(m.uc._callbacks)

    def attach(self, bus) -> None:
        """The machine has a new Bus (a snapshot was loaded)."""
        self.cb.attach(bus)

    def _on_error(self) -> None:
        self.sh.error = 1

    def rest_next_stats(self) -> tuple[int, int, int]:
        """C-2.9: calls of the slice loop for Bus._next_event_rest, answers that could be kept, and (mode
        check) kept answers that differ from Python's."""
        out = (ctypes.c_uint64 * 3)()
        lib().cs_rest_next_stats(self.cs, out)
        return out[0], out[1], out[2]

    # callbacks from C ---------------------------------------------------------------
    def _rest_part(self, part: int) -> None:
        """One half of the part of Bus.advance after OSTM and MTU2 (C-2.2-14): the gated models before (1) or
        after (2) the FIFO update."""
        try:
            self.m.bus._rest_part(part)
        except BaseException as e:            # noqa: BLE001
            self.cb._fail(e)

    def _rest(self) -> None:
        """The part of Bus.advance after OSTM and MTU2 (C does those, rza_advance)."""
        try:
            self.m.bus._advance_rest()
        except BaseException as e:            # noqa: BLE001
            self.cb._fail(e)

    def _rest_next(self) -> int:
        try:
            nxt = self.m.bus._next_event_rest()
            return -1 if nxt is None else nxt
        except BaseException as e:            # noqa: BLE001
            self.cb._fail(e)
            return -1

    def _reprotect(self) -> None:
        try:
            m = self.m
            m._reprotect = False
            if m.bus.spibsc.manual:
                m._flash_mode(True)
        except BaseException as e:            # noqa: BLE001
            self.cb._fail(e)

    # UnicornMachine.run -------------------------------------------------------------
    def run(self, steps: int, chunk: int = 5_000, stall_chunks: int = 400) -> dict:
        m, sh, cb = self.m, self.sh, self.cb
        if m.track_pc or m.diagnostics:
            raise NotImplementedError("the C version does not support track_pc / diagnostics: "
                                      "make the machine with UnicornMachine(flash, c=False)")
        pc = m.pc() if m.resume else M.RESET_PC
        m.resume = True
        m.irq_masked = collections.Counter()
        m.pmr_seen = collections.Counter()
        m.blocked = collections.Counter()
        cb.refresh_hooks()
        sig = cb.hooks_signature()
        cb.pending_exc = None
        sh.error = 0
        sh.mmio_count, sh.poll_skips, sh.tick_rest = m.mmio_count, m.poll_skips, m._tick_rest
        sh.skip_polls, sh.poll_repeat = int(m.skip_polls), m.POLL_REPEAT
        sh.adaptive, sh.ins_per_tick, sh.max_chunk = int(m.adaptive), m.INSNS_PER_TICK, m.MAX_CHUNK
        sh.short_n, sh.short_k = m.SHORT_SLICE, m.SHORT_BUDGET
        sh.chain_on, sh.chain_h = int(getattr(m, "chain_on", False)), getattr(m, "chain_h", CHAIN_INIT)
        mode = self.rest_next_mode
        foreign = len(m.uc._callbacks) != self._own_hooks
        if mode == 1 and foreign:
            mode = 0
        lib().cs_rest_next_mode(self.cs, mode)
        cb.adc_sync(not foreign)                      # C-2.9: ADCSR in C with the values of now
        cb.gp_sync()                                  # C-2.15: the R-GPVG FIFO in C
        if getattr(cb, "_dma_on", False):
            cb._dm_sync()                             # C-2.15: CHCTRL in C (mem_read may have changed)
        status = lib().cs_run(self.cs, steps, pc, chunk, stall_chunks)
        m.mmio_count, m.poll_skips, m._tick_rest = sh.mmio_count, sh.poll_skips, sh.tick_rest
        m.wait_hints, m.irqs_taken = sh.wait_hints, sh.irqs_taken
        if sh.chain_on:
            m.chain_h = sh.chain_h
        if getattr(cb, "lazy_logs", False):
            cb.logs_dirty = True                      # C-2.12: synced when bus.log / bus.seen are read
        else:
            cb.sync_logs()
        if status == 3:
            sh.error = 0
            e, cb.pending_exc = cb.pending_exc, None
            raise e if e is not None else RuntimeError("Python callback failed")
        if cb.hooks_signature() != sig:
            raise RuntimeError("hooks were added while the C slice loop ran (not supported)")
        if status != 2:
            m._drain_exceptions()
        done = sh.done
        if status == 1:
            text = "stalled (same PCs and registers, no interrupt progress)"
        elif status == 2:
            text = f"error: {unicorn.UcError(sh.uc_err)}"
        else:
            text = "step limit"
        m.steps_done += done
        return {"status": text, "steps": done, "total": m.steps_done, "pc": m.pc(), "thumb": m.thumb()}


if __name__ == "__main__":
    build()
