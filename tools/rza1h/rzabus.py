"""C-2.2-1: the register space and the MMIO dispatch of machine.Bus in C
(tools/rza1h/c/rzabus.c). No Unicorn here: the CPU front end only has to call
`rza_read` / `rza_write` (the front end in emu_unicorn/cfast does that from its
Unicorn MMIO callbacks).

`CBus.attach(bus)` moves the registers of a machine.Bus into C and replaces
bus._get / _put / read / write by versions that go through C. The models stay
Python: their hooks are called back from C. A pickle of the Bus
(Bus.__getstate__) is the same as with the Python version.
"""
from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CDIR = HERE / "c"
DLL = CDIR / "rzabus.dll"

M64 = (1 << 64) - 1
PAGE = 16                          # windows are 64 KiB aligned: addr >> 16 selects the window page
MTU2_NOTIFY = (0xFCFF0200, 0xFCFF0330)


def build() -> Path:
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-shared", "-target", "x86_64-windows-gnu",
           str(CDIR / "rzabus.c"), "-o", str(DLL)]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)
    return DLL


class HookRow(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint32), ("width", ctypes.c_uint32),
                ("handler", ctypes.c_uint32), ("arg", ctypes.c_uint32)]


class TraceEnt(ctypes.Structure):
    _fields_ = [("ticks", ctypes.c_int64), ("id", ctypes.c_uint16), ("ev", ctypes.c_uint8)]


class LogEnt(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint32), ("kind", ctypes.c_uint8), ("size", ctypes.c_uint8),
                ("value", ctypes.c_uint64)]


RD = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint32)
WR = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint64)
SRD = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32)
SWR = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint32)
NOTIFY = ctypes.CFUNCTYPE(None)
PEER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_int)
PORT_FN = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32)   # C-2.2-15
I2C_FN = ctypes.CFUNCTYPE(ctypes.c_int64, ctypes.c_int, ctypes.c_int)
DMA_FN = ctypes.CFUNCTYPE(ctypes.c_int64, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p,
                          ctypes.c_uint32)                                                  # C-2.3
END = ctypes.CFUNCTYPE(None, ctypes.c_int)


def load(path: Path | None = None) -> ctypes.CDLL:
    p = Path(path) if path else DLL
    if p == DLL and DLL.exists() and DLL.stat().st_mtime < (CDIR / "rzabus.c").stat().st_mtime:
        build()                          # the source is newer (C-2.2-14: a function was added)
    if not p.exists():
        raise FileNotFoundError(f"{p} is missing: run python -m tools.rza1h.rzabus")
    L = ctypes.PyDLL(str(p))            # keeps the GIL: the hooks are Python
    u32, u64, vp = ctypes.c_uint32, ctypes.c_uint64, ctypes.c_void_p
    L.rza_create.argtypes = [ctypes.c_int, ctypes.POINTER(u32), ctypes.POINTER(u32)]
    L.rza_create.restype = vp
    L.rza_destroy.argtypes = [vp]
    L.rza_window_ptr.argtypes = [vp, ctypes.c_int]
    L.rza_window_ptr.restype = vp
    L.rza_set_callbacks.argtypes = [vp, RD, WR, SRD, SWR, NOTIFY]
    L.rza_set_hooks.argtypes = [vp, ctypes.POINTER(HookRow), ctypes.c_int, ctypes.POINTER(HookRow),
                                ctypes.c_int, ctypes.POINTER(u32), ctypes.c_int,
                                ctypes.POINTER(u32), ctypes.c_int]
    L.rza_set_notify_range.argtypes = [vp, u32, u32]
    L.rza_get.argtypes = [vp, u32, u32]
    L.rza_get.restype = u64
    L.rza_put.argtypes = [vp, u32, u32, u64]
    L.rza_read.argtypes = [vp, u32, u32]
    L.rza_read.restype = u64
    L.rza_write.argtypes = [vp, u32, u32, u64]
    L.rza_log_config.argtypes = [vp, u32, u32]
    L.rza_log_count.argtypes = [vp]
    L.rza_log_count.restype = u32
    L.rza_log_ptr.argtypes = [vp]
    L.rza_log_ptr.restype = ctypes.POINTER(LogEnt)
    L.rza_seen_add.argtypes = [vp, ctypes.c_int, u32, u32, u64]
    L.rza_seen_count.argtypes = [vp]
    L.rza_seen_count.restype = u32
    L.rza_seen_export.argtypes = [vp, ctypes.POINTER(u64), ctypes.POINTER(u64), u32]
    L.rza_seen_export.restype = u32
    L.rza_gate_add.argtypes = [vp, u32, u32]
    L.rza_gate_set_due.argtypes = [vp, ctypes.c_int, ctypes.c_int64]
    L.rza_gate_run.argtypes = [vp, ctypes.c_int]
    L.rza_gate_reset.argtypes = [vp]
    L.rza_fifo_set_callbacks.argtypes = [vp, PEER, END]
    L.rza_port_ptr.argtypes = [vp, ctypes.c_int]
    L.rza_port_ptr.restype = vp
    L.rza_i2c_ptr.argtypes = [vp]
    L.rza_i2c_ptr.restype = vp
    L.rza_port_config.argtypes = [vp, u32, u32, ctypes.c_int]
    L.rza_dmac_config.argtypes = [vp, ctypes.c_int]
    L.rza_dmac_stats.argtypes = [vp, ctypes.POINTER(ctypes.c_uint64)]
    L.rza_adc_config.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint16)]
    L.rza_adc_stats.argtypes = [vp, ctypes.POINTER(ctypes.c_uint64)]
    L.rza_port_set_callbacks.argtypes = [vp, PORT_FN, I2C_FN]
    L.rza_i2c_changed.argtypes = [vp]
    L.rza_i2c_flush.argtypes = [vp]
    L.rza_i2c_lumps.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    L.rza_i2c_lumps.restype = vp
    L.rza_port_set_pd.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int64]
    L.rza_port_set_npd.argtypes = [vp, ctypes.c_int]
    L.rza_in_window.argtypes = [vp, u32]
    L.rza_in_window.restype = ctypes.c_int
    L.rza_port_peek.argtypes = [vp, ctypes.c_int]                               # C-2.9 stage 4
    L.rza_port_peek.restype = u32
    L.rza_panel_update.argtypes = [vp]
    L.rza_panel_due.argtypes = [vp]
    L.rza_panel_due.restype = ctypes.c_int64
    L.rza_panel_set_attn.argtypes = [vp, ctypes.c_int]
    L.rza_panel_ptr.argtypes = [vp]
    L.rza_panel_ptr.restype = vp
    L.rza_panel_status_ptr.argtypes = [vp]
    L.rza_panel_status_ptr.restype = vp
    L.rza_panel_frames.argtypes = [vp, ctypes.POINTER(u32)]
    L.rza_panel_frames.restype = vp
    L.rza_panel_frames_set.argtypes = [vp, ctypes.c_char_p, u32, ctypes.c_int64]
    L.rza_panel_frames_set.restype = ctypes.c_int
    L.rza_panel_set_pd.argtypes = [vp, ctypes.c_int]
    L.rza_gate_set_pre.argtypes = [vp, ctypes.c_int]
    L.rza_gate_set_ext.argtypes = [vp, ctypes.c_int, vp, vp, ctypes.c_int]
    L.rza_gate_pre.argtypes = [vp]
    L.rza_gate_pre.restype = ctypes.c_int
    L.rza_gate_pre_run.argtypes = [vp]
    L.rza_dsp_update.argtypes = [vp]                                            # C-2.13 stage 1
    L.rza_dsp_due.argtypes = [vp]
    L.rza_dsp_due.restype = ctypes.c_int64
    L.rza_dsp_byte.argtypes = [vp, ctypes.c_int]
    L.rza_dsp_byte.restype = ctypes.c_int
    L.rza_dsp_ptr.argtypes = [vp]
    L.rza_dsp_ptr.restype = vp
    L.rza_dsp_bytes_ptr.argtypes = [vp]
    L.rza_dsp_bytes_ptr.restype = vp
    L.rza_dsp_buf.argtypes = [vp, ctypes.c_int, ctypes.POINTER(u32)]
    L.rza_dsp_buf.restype = vp
    L.rza_dsp_buf_set.argtypes = [vp, ctypes.c_int, ctypes.c_char_p, u32]
    L.rza_dsp_buf_set.restype = ctypes.c_int
    L.rza_dsp_set_pd.argtypes = [vp, ctypes.c_int]
    L.rza_dsp_sync_pd.argtypes = [vp]
    L.rza_hs_write.argtypes = [vp, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32]   # C-2.13 stage 2
    L.rza_hs_update.argtypes = [vp]
    L.rza_hs_due.argtypes = [vp]
    L.rza_hs_due.restype = ctypes.c_int64
    L.rza_hs_ptr.argtypes = [vp]
    L.rza_hs_ptr.restype = vp
    L.rza_hs_set_pd.argtypes = [vp, ctypes.c_int]
    L.rza_hs_sync_pd.argtypes = [vp]
    L.rza_gate_set_cmask.argtypes = [vp, ctypes.c_uint32]
    L.rza_gate_read_range.argtypes = [vp, ctypes.c_int, u32, u32]                 # C-2.13 stage 3
    L.rza_gp_ptr.argtypes = [vp]                                                    # C-2.15 stage 1
    L.rza_gp_ptr.restype = vp
    L.rza_gp_regs.argtypes = [vp, ctypes.POINTER(u32)]
    L.rza_gp_regs.restype = vp
    L.rza_gp_regs_clear.argtypes = [vp]
    L.rza_gp_fifo.argtypes = [vp, u32]
    L.rza_gp_fifo.restype = ctypes.c_int
    L.rza_dmac_fast_config.argtypes = [vp, ctypes.c_int, ctypes.c_int]             # C-2.15 stage 2
    L.rza_dmac_predict.argtypes = [vp, u32, u32, ctypes.POINTER(u32), ctypes.c_char_p, ctypes.POINTER(u32)]
    L.rza_dmac_predict.restype = ctypes.c_int
    L.rza_dmac_tr.argtypes = [vp, ctypes.POINTER(u32)]
    L.rza_dmac_tr.restype = vp
    L.rza_dmac_tr_clear.argtypes = [vp]
    L.rza_dmac_fastn.argtypes = [vp]
    L.rza_dmac_fastn.restype = ctypes.c_uint64
    L.rza_gate_part.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    L.rza_gate_part.restype = ctypes.c_int
    i64, i32 = ctypes.c_int64, ctypes.c_int                                       # C-2.3
    L.rza_dma_update.argtypes = [vp]
    L.rza_dma_update.restype = i32
    L.rza_dma_next.argtypes = [vp]
    L.rza_dma_next.restype = i64
    L.rza_dma_set.argtypes = [vp, i32, i32, u32, i32, i64]
    L.rza_dma_set_order.argtypes = [vp, ctypes.POINTER(ctypes.c_int32), i32]
    L.rza_dma_get.argtypes = [vp, i32, ctypes.POINTER(i64)]
    L.rza_dma_config.argtypes = [vp, u32, ctypes.c_double, u32, i32]
    L.rza_dma_set_callbacks.argtypes = [vp, DMA_FN]
    L.rza_dma_set_mem.argtypes = [vp, vp, vp, vp]
    L.rza_tx_pending.argtypes = [vp, ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(u32), ctypes.POINTER(u64)]
    L.rza_tx_pending.restype = i32
    L.rza_tx_take.argtypes = [vp, i32, vp]
    L.rza_tx_clear.argtypes = [vp]
    L.rza_dma_log.argtypes = [vp, ctypes.POINTER(u32)]
    L.rza_dma_log.restype = vp
    L.rza_dma_log_clear.argtypes = [vp]
    L.rza_gate_set_split2.argtypes = [vp, i32]
    L.rza_gate_split2.argtypes = [vp]
    L.rza_gate_split2.restype = i32
    L.rza_fifo_enable.argtypes = [vp, ctypes.c_int]
    L.rza_scif_config.argtypes = [vp, ctypes.c_int, ctypes.POINTER(u32), ctypes.POINTER(u32)]
    L.rza_sync_ptr.argtypes = [vp]                                          # 4-3
    L.rza_sync_ptr.restype = ctypes.c_void_p
    L.rza_sync_cmds.argtypes = [vp, ctypes.POINTER(u32)]
    L.rza_sync_cmds.restype = ctypes.c_void_p
    L.rza_sync_clear.argtypes = [vp]
    L.rza_phy_ptr.argtypes = [vp]
    L.rza_phy_ptr.restype = ctypes.c_void_p
    L.rza_scif_config.restype = ctypes.c_int
    L.rza_scal_ptr.argtypes = [vp]
    L.rza_scal_ptr.restype = ctypes.c_void_p
    L.rza_buf_len.argtypes = [vp, ctypes.c_int]
    L.rza_buf_len.restype = u32
    L.rza_buf_ptr.argtypes = [vp, ctypes.c_int]
    L.rza_buf_ptr.restype = ctypes.c_void_p
    L.rza_buf_append.argtypes = [vp, ctypes.c_int, ctypes.c_char_p, u32]
    L.rza_buf_del.argtypes = [vp, ctypes.c_int, u32, u32]
    L.rza_buf_clear.argtypes = [vp, ctypes.c_int]
    L.rza_fifo_update.argtypes = [vp]
    L.rza_scif_update.argtypes = [vp, ctypes.c_int]
    L.rza_rspi_update.argtypes = [vp, ctypes.c_int]
    L.rza_gate_scan.argtypes = [vp, ctypes.c_int]
    L.rza_gate_scan.restype = ctypes.c_uint32
    L.rza_gate_touch.argtypes = [vp, u32]
    L.rza_gate_set_split.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    L.rza_gate_split.argtypes = [vp]
    L.rza_gate_check.argtypes = [vp]
    L.rza_ngate.argtypes = [vp]
    L.rza_gate_pending.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    L.rza_gate_scan_range.argtypes = [vp, ctypes.c_int, ctypes.c_int]
    L.rza_gate_scan_range.restype = ctypes.c_uint32
    L.rza_gate_extend.argtypes = [vp, ctypes.c_int, u32, u32]
    L.rza_gate_extend.restype = ctypes.c_int
    L.rza_gate_gen_ptr.argtypes = [vp]
    L.rza_gate_gen_ptr.restype = ctypes.c_void_p
    L.rza_set_ticks_ptr.argtypes = [vp, vp]
    L.rza_advance.argtypes = [vp, ctypes.c_int64]
    L.rza_now.argtypes = [vp]
    L.rza_now.restype = ctypes.c_int64
    L.rza_next_event.argtypes = [vp]
    L.rza_next_event.restype = ctypes.c_int64
    L.rza_ostm_export.argtypes = [vp, ctypes.c_int, vp]
    L.rza_ostm_import.argtypes = [vp, ctypes.c_int, vp]
    L.rza_mtu2_export.argtypes = [vp, vp]
    L.rza_mtu2_import.argtypes = [vp, vp]
    L.rza_gic_raise.argtypes = [vp, u32]
    L.rza_gic_waiting.argtypes = [vp]
    L.rza_gic_irq_line.argtypes = [vp]
    L.rza_gic_is_active.argtypes = [vp, u32]
    L.rza_gic_is_enabled.argtypes = [vp, u32]
    L.rza_gic_export.argtypes = [vp, vp, vp, ctypes.POINTER(u32), vp]
    L.rza_gic_import.argtypes = [vp, vp, vp, u32, vp]
    L.rza_gic_overflow.argtypes = [vp]
    L.rza_gic_overflow.restype = u32
    L.rza_gic_trace_count.argtypes = [vp]
    L.rza_gic_trace_count.restype = u32
    L.rza_gic_trace_ptr.argtypes = [vp]
    L.rza_gic_trace_ptr.restype = ctypes.POINTER(TraceEnt)
    L.rza_gic_trace_add.argtypes = [vp, ctypes.c_int64, ctypes.c_int, u32]
    L.rza_gic_trace_clear.argtypes = [vp]
    L.rza_seen_clear.argtypes = [vp]
    for f in (L.rza_row_argb, L.rza_row_grey):
        f.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32),
                      ctypes.c_int]
        f.restype = ctypes.c_int
    return L


# --- the GIC in C -------------------------------------------------------------------
GIC_DIST, GIC_CPU, GIC_WORDS = 0xE8201000, 0xE8202000, 19
EV = ("raise", "ack", "eoi")


# 3-2: the C side keeps 8 SCIF channels (the IC-705 has 0..4, the IC-7300 0..7) and 5 RSPI channels.
# Buffer ids: SCIF i -> 3 i (tx), 3 i + 1 (rx), 3 i + 2 (rx_paced); RSPI j -> RSPI_BUF + 2 j (tx), + 1 (rx).
# scal rows: SCIF i -> i, RSPI j -> NSCIF + j.
NSCIF, NRSPI = 8, 5
RSPI_BUF = 3 * NSCIF


def fifo_rows(nscif: int = 5) -> dict[tuple[str, int], tuple[int, int, int]]:
    """(kind, register) -> (width, handler, arg) of the hooks of machine.Scif (channels 0..nscif-1)
    and machine.Rspi."""
    rows = {}
    for i in range(nscif):
        b = 0xE8007000 + 0x800 * i
        rows[("W", b + 0x0C)] = (1, 4, i << 8 | 0)         # SCFTDR
        rows[("R", b + 0x10)] = (2, 4, i << 8 | 1)         # SCFSR
        rows[("R", b + 0x14)] = (1, 4, i << 8 | 2)         # SCFRDR
        rows[("R", b + 0x1C)] = (2, 4, i << 8 | 3)         # SCFDR
    for i in range(NRSPI):
        r = 0xE800C800 + 0x800 * i
        rows[("W", r + 0x00)] = (1, 5, i << 8 | 0)         # SPCR
        rows[("R", r + 0x03)] = (1, 5, i << 8 | 0)         # SPSR
        rows[("W", r + 0x20)] = (1, 5, i << 8 | 1)         # SPBFCR
        rows[("R", r + 0x22)] = (2, 5, i << 8 | 1)         # SPBFDR
    return rows


def gic_rows() -> dict[tuple[str, int], tuple[int, int]]:
    """(kind, register) -> (handler arg) of every hook of machine.Gic.__init__."""
    rows = {}
    for n in range(GIC_WORDS):
        for off, rk, wk in ((0x100, 0, 0), (0x180, 0, 1), (0x200, 1, 2), (0x280, 1, 3)):
            rows[("W", GIC_DIST + off + 4 * n)] = wk << 8 | n
            rows[("R", GIC_DIST + off + 4 * n)] = rk << 8 | n
        rows[("R", GIC_DIST + 0x300 + 4 * n)] = 2 << 8 | n
    rows[("W", GIC_DIST + 0xF00)] = 4 << 8
    rows[("R", GIC_CPU + 0x0C)] = 3 << 8
    rows[("W", GIC_CPU + 0x10)] = 5 << 8
    rows[("R", GIC_CPU + 0x18)] = 4 << 8
    rows[("R", GIC_CPU + 0x14)] = 5 << 8
    return rows


def timer_rows() -> dict[tuple[str, int], tuple[int, int, int]]:
    """(kind, register) -> (width, handler, arg) of the hooks of machine.Ostm and machine.Mtu2."""
    rows = {}
    for i, base in enumerate((0xFCFEC000, 0xFCFEC400)):
        rows[("W", base + 0x14)] = (1, 2, i << 8 | 0)        # TS
        rows[("W", base + 0x18)] = (1, 2, i << 8 | 1)        # TT
        rows[("R", base + 0x04)] = (4, 2, i << 8 | 2)        # CNT
        rows[("R", base + 0x10)] = (1, 2, i << 8 | 3)        # TE
    for k, tcnt in enumerate((0xFCFF0306, 0xFCFF0210, 0xFCFF0212)):
        rows[("R", tcnt)] = (2, 3, k << 8)
    rows[("W", 0xFCFF0280)] = (1, 3, 0)                       # TSTR
    return rows


_TICKS_CLASSES: dict = {}


def ticks_class(cls):
    """CTicksBus for the IC-705's machine.Bus; for another radio's bus class (a subclass of Bus, such as
    board7300.Bus7300) a class with CTicksBus's methods first and that class's own after them (3-3): its
    pickle, models and keys stay its own, time and the gated updates come from C."""
    from .machine import Bus
    ct = classes()[0]
    if cls is Bus or issubclass(cls, ct):
        return ct if cls is Bus else cls
    k = _TICKS_CLASSES.get(cls)
    if k is None:
        k = _TICKS_CLASSES[cls] = type("C" + cls.__name__, (ct, cls), {"__module__": __name__})
    return k


def _make_classes():
    from .machine import Bus, Gic, Mtu2, Ostm, Rspi, Scif, _new_gic, _new_mtu2, _new_ostm, _new_rspi, _new_scif

    class CTicksBus(Bus):
        """A Bus whose time lives in C (the GIC trace needs it there). Pickles as a Bus."""
        @property
        def ticks(self) -> int:
            return self._tk.value

        # C-2.12: bus.log / bus.seen are synced from C when read (CBus.sync_logs), not after every run of
        # the slice loop. The values stay in __dict__, so the pickle and its key order are the same.
        @property
        def log(self):
            cb = self.__dict__.get("_cbus")
            if cb is not None and cb.logs_dirty:
                cb.sync_logs()
            return self.__dict__["log"]

        @log.setter
        def log(self, v) -> None:
            self.__dict__["log"] = v

        @property
        def seen(self):
            cb = self.__dict__.get("_cbus")
            if cb is not None and cb.logs_dirty:
                cb.sync_logs()
            return self.__dict__["seen"]

        @seen.setter
        def seen(self, v) -> None:
            self.__dict__["seen"] = v

        def advance(self, ticks: int) -> None:
            cb = self._cbus
            cb.L.rza_advance(cb.c, ticks)           # time, OSTM, MTU2
            self._advance_rest()

        def _advance_rest(self) -> None:
            """Bus._advance_rest, but the gated models run only when their gate says so (C-2.2-5)."""
            cb = self._cbus
            c = cb.c
            if not cb.gate_check:
                scan, gen = cb.L.rza_gate_scan, cb.gen
                mask, seen = scan(c, 0), gen.value
                for fn, g, due, nxt in cb.plan:
                    if g < 0:
                        fn()
                    elif mask >> g & 1:
                        fn()
                        cb.L.rza_gate_set_due(c, g, due())
                    else:
                        continue
                    if gen.value != seen:             # some update() touched a gate: look again
                        seen = gen.value
                        mask |= scan(c, nxt)
                cb._sync_pd()                         # C-2.2-15: mirrored pull-downs
                return
            run = cb.L.rza_gate_run
            for fn, g, due, _ in cb.plan:
                if g < 0:
                    fn()
                elif run(c, g):
                    fn()
                    cb.L.rza_gate_set_due(c, g, due())
                elif cb.gate_check:
                    cb.check_skipped(fn, g)
            cb._sync_pd()

        def _rest_part(self, part: int) -> None:
            """Half of _advance_rest for the C slice loop (C-2.2-14): part 1 = the gated entries before the
            FIFO update, part 2 = those after it. C runs the FIFO update itself between them and calls a part
            only if a gate of it has to run; each part scans only its own gates."""
            cb = self._cbus
            c = cb.c
            k, g1, n = cb.split
            s2 = cb.split2
            if part == 1:                             # gates [0, pre): in C (the panel, C-2.9 stage 4)
                entries, lo, hi = cb.plan[:k], cb.pre, g1
            elif s2 is None:
                entries, lo, hi = cb.plan[k + 1:], g1, n
            elif part == 2:                           # C-2.3: up to the DMA streams
                entries, lo, hi = cb.plan[k + 1:s2[0]], g1, s2[1]
            else:
                entries, lo, hi = cb.plan[s2[0] + 1:], s2[1], n
            scan, gen = cb.L.rza_gate_scan_range, cb.gen
            mask, seen = scan(c, lo, hi), gen.value
            mo, ran = getattr(cb, "_mir_objs", ()), False
            for fn, g, due, nxt in entries:
                if mask >> g & 1:
                    fn()
                    cb.L.rza_gate_set_due(c, g, due())
                    o = getattr(fn, "__self__", None)
                    ran = ran or o is None or id(o) in mo      # (a wrapped fn: sync to be safe)
                else:
                    continue
                if gen.value != seen:                 # some update() touched a gate: look again
                    seen = gen.value
                    mask |= scan(c, nxt, hi)
            if ran:
                cb._sync_pd()                         # C-2.2-15: mirrored pull-downs

        def gate_touch(self, addr: int) -> None:
            cb = self._cbus
            cb.L.rza_gate_touch(cb.c, addr)

        def next_event(self):
            cb = self._cbus
            a = cb.L.rza_next_event(cb.c)
            b = self._next_event_rest()
            c = [x for x in (None if a < 0 else a, b) if x is not None]
            return min(c) if c else None

        @ticks.setter
        def ticks(self, v: int) -> None:
            self._tk.value = v

    class COstm(Ostm):
        """The state of an OSTM channel is in C."""
        _i = 0

        def _st(self):
            cb = self.bus._cbus
            out = (ctypes.c_int64 * 3)()
            cb.L.rza_ostm_export(cb.c, self._i, out)
            return out

        @property
        def running(self) -> bool:
            return bool(self._st()[0])

        @property
        def start(self) -> int:
            return self._st()[1]

        @property
        def periods_signalled(self) -> int:
            return self._st()[2]

        def update(self) -> None:           # only called by Python code that does not know about C
            raise RuntimeError("OSTM is in C (use Bus.advance)")

        def next_event(self):
            raise RuntimeError("OSTM is in C (use Bus.next_event)")

        def compare_state(self) -> dict:
            return {"running": self.running, "start": self.start,
                    "periods_signalled": self.periods_signalled}

        def __reduce__(self):
            d = dict(self.__dict__)
            d.pop("_i", None)
            d.update(self.compare_state())
            return (_new_ostm, (), d)

    class CMtu2(Mtu2):
        """The state of MTU2 is in C."""

        def _st(self):
            cb = self.bus._cbus
            out = (ctypes.c_int64 * 28)()
            cb.L.rza_mtu2_export(cb.c, out)
            return out

        CHS = (0, 3, 4)

        @property
        def running(self) -> set:
            m = self._st()[0]
            return {ch for k, ch in enumerate(self.CHS) if m >> k & 1}

        @property
        def tcnt(self) -> dict:
            o = self._st()
            return {ch: o[1 + k] for k, ch in enumerate(self.CHS) if o[27] >> k & 1}

        @property
        def stamp(self) -> dict:
            o = self._st()
            return {ch: o[4 + k] for k, ch in enumerate(self.CHS) if o[27] >> k & 1}

        def update(self) -> None:
            raise RuntimeError("MTU2 is in C (use Bus.advance)")

        def next_event(self):
            raise RuntimeError("MTU2 is in C (use Bus.next_event)")

        def compare_state(self) -> dict:
            return {"running": self.running, "tcnt": self.tcnt, "stamp": self.stamp}

        def __reduce__(self):
            d = dict(self.__dict__)
            o = self._st()
            d.update(running=sorted(self.running), tcnt=self.tcnt, stamp=self.stamp)
            # the caches (_due, _pend) are not saved: they are rebuilt, and compare.py leaves them out
            return (_new_mtu2, (), d)

    class CBuf:
        """A bytearray-like view of a FIFO that lives in C (Scif.tx / rx / rx_paced, Rspi.tx / rx)."""
        __slots__ = ("cb", "id")

        def __init__(self, cb, id_):
            self.cb, self.id = cb, id_

        def __len__(self) -> int:
            return self.cb.L.rza_buf_len(self.cb.c, self.id)

        __bool__ = lambda self: self.cb.L.rza_buf_len(self.cb.c, self.id) > 0

        def _range(self, a: int, b: int) -> bytes:
            cb = self.cb
            n = cb.L.rza_buf_len(cb.c, self.id)
            b = min(b, n)
            if a >= b:
                return b""
            return ctypes.string_at(cb.L.rza_buf_ptr(cb.c, self.id) + a, b - a)

        def __bytes__(self) -> bytes:
            return self._range(0, 1 << 62)

        def __iter__(self):
            return iter(self._range(0, 1 << 62))

        def __eq__(self, other) -> bool:
            return bytes(self) == bytes(other)

        __hash__ = None

        def __repr__(self) -> str:
            return f"CBuf({bytes(self)!r})"

        def __getitem__(self, k):
            n = len(self)
            if isinstance(k, slice):
                a, b, st = k.indices(n)
                if st != 1:
                    return bytearray(bytes(self)[k])
                return bytearray(self._range(a, b))
            if k < 0:
                k += n
            if not 0 <= k < n:
                raise IndexError("index out of range")
            return self._range(k, k + 1)[0]

        def __delitem__(self, k) -> None:
            n = len(self)
            if not isinstance(k, slice):
                k = slice(k, k + 1 if k != -1 else None)
            a, b, st = k.indices(n)
            if st != 1:
                raise NotImplementedError("CBuf: stepped delete")
            self.cb.L.rza_buf_del(self.cb.c, self.id, a, b)

        def find(self, sub, start: int = 0, end: int | None = None) -> int:
            n = len(self)
            a, b, _ = slice(start, end).indices(n)
            i = self._range(a, b).find(sub)
            return -1 if i < 0 else i + a

        def append(self, v: int) -> None:
            self.extend(bytes([v]))

        def extend(self, data) -> None:
            data = bytes(data)
            if data and self.cb.L.rza_buf_append(self.cb.c, self.id, data, len(data)):
                raise MemoryError("CBuf")

        def __iadd__(self, data):
            self.extend(data)
            return self

        def pop(self, i: int = -1) -> int:
            n = len(self)
            if not n:
                raise IndexError("pop from empty bytearray")
            if i < 0:
                i += n
            v = self[i]
            self.cb.L.rza_buf_del(self.cb.c, self.id, i, i + 1)
            return v

        def clear(self) -> None:
            self.cb.L.rza_buf_clear(self.cb.c, self.id)

    def _fifo(idn):
        """A property giving the CBuf of the FIFO `idn(self)`; assigning replaces its contents."""
        def get(self):
            return CBuf(self.bus._cbus, idn(self))

        def set_(self, v):
            cur = get(self)
            if isinstance(v, CBuf) and v.cb is cur.cb and v.id == cur.id:
                return                              # `x.rx += data`
            cur.clear()
            cur.extend(v)
        return property(get, set_)

    def _scalar(k, flag=None):
        """A property of the int64 scal[dev][k] (and its 'is set' flag scal[dev][flag])."""
        def get(self):
            return self.bus._cbus.scal[self._dev * 8 + k]

        def set_(self, v):
            sc = self.bus._cbus.scal
            sc[self._dev * 8 + k] = v
            if flag is not None:
                sc[self._dev * 8 + flag] = 1
        return property(get, set_)

    class CScif(Scif):
        """The FIFOs and timing of a SCIF channel are in C; update() and the register hooks too."""
        tx = _fifo(lambda s: 3 * s.n)
        rx = _fifo(lambda s: 3 * s.n + 1)
        tx_ready_at = _scalar(0, 1)
        rx_next_at = _scalar(2, 3)

        @property
        def _dev(self) -> int:
            return self.n

        @property
        def rx_paced(self):
            return CBuf(self.bus._cbus, 3 * self.n + 2)

        def paced(self):
            self.bus._cbus.scal[self.n * 8 + 4] = 1
            return CBuf(self.bus._cbus, 3 * self.n + 2)

        def update(self) -> None:
            cb = self.bus._cbus
            cb.L.rza_scif_update(cb.c, self.n)

        def compare_state(self) -> dict:
            sc = self.bus._cbus.scal
            k = self.n * 8
            d = {"tx": bytearray(bytes(self.tx)), "rx": bytearray(bytes(self.rx))}
            if sc[k + 4]:
                d["rx_paced"] = bytearray(bytes(self.rx_paced))
            if sc[k + 1]:
                d["tx_ready_at"] = sc[k]
            if sc[k + 3]:
                d["rx_next_at"] = sc[k + 2]
            return d

        def __reduce__(self):
            d = dict(self.__dict__)
            d.update(self.compare_state())
            return (_new_scif, (), dict(sorted(d.items())))

    class CRspi(Rspi):
        """The FIFOs and timing of an RSPI channel are in C; the peer is called from C."""
        tx = _fifo(lambda s: RSPI_BUF + 2 * s.n)
        rx = _fifo(lambda s: RSPI_BUF + 1 + 2 * s.n)
        ready_at = _scalar(0)
        fill = _scalar(3)

        @property
        def _dev(self) -> int:
            return NSCIF + self.n

        @property
        def idle_poll_ticks(self) -> int:
            return self.bus._cbus.scal[self._dev * 8 + 1]

        @idle_poll_ticks.setter
        def idle_poll_ticks(self, v: int) -> None:
            sc = self.bus._cbus.scal
            sc[self._dev * 8 + 1] = v
            sc[self._dev * 8 + 2] = 1

        @property
        def peer(self):
            return self.__dict__.get("peer")

        @peer.setter
        def peer(self, v) -> None:
            self.__dict__["peer"] = v
            cb = self.bus._cbus
            cb.scal[self._dev * 8 + 4] = int(v is not None)
            cb._dsp_route()                               # C-2.13: is the C DSP peer still this channel's peer?

        @property
        def select_end(self):
            return self.__dict__.get("select_end")

        @select_end.setter
        def select_end(self, v) -> None:
            self.__dict__["select_end"] = v
            self.bus._cbus.scal[self._dev * 8 + 5] = int(v is not None)

        def update(self) -> None:
            cb = self.bus._cbus
            cb.L.rza_rspi_update(cb.c, self.n)

        def compare_state(self) -> dict:
            sc = self.bus._cbus.scal
            k = self._dev * 8
            d = {"tx": bytearray(bytes(self.tx)), "rx": bytearray(bytes(self.rx)),
                 "ready_at": sc[k], "fill": sc[k + 3]}
            if sc[k + 2]:
                d["idle_poll_ticks"] = sc[k + 1]
            return d

        def __reduce__(self):
            d = dict(self.__dict__)
            d.update(self.compare_state())
            return (_new_rspi, (), dict(sorted(d.items())))

    class CGic(Gic):
        """The GIC state is in C; the attributes the Python code reads are rebuilt from it."""
        _trace_hidden = False
        _norm = False            # compare.py: pickle the sets as sorted lists

        @property
        def _cb(self):
            return self.bus._cbus

        def raise_irq(self, irq: int) -> None:
            cb = self._cb
            cb.L.rza_gic_raise(cb.c, irq)

        def irq_line(self) -> bool:
            cb = self._cb
            return bool(cb.L.rza_gic_irq_line(cb.c))

        def waiting(self) -> bool:
            cb = self._cb
            return bool(cb.L.rza_gic_waiting(cb.c))

        def is_active(self, irq: int) -> bool:
            cb = self._cb
            return bool(cb.L.rza_gic_is_active(cb.c, irq))

        def is_enabled(self, irq: int) -> bool:
            cb = self._cb
            return bool(cb.L.rza_gic_is_enabled(cb.c, irq))

        def _export(self):
            cb = self._cb
            flags = (ctypes.c_uint8 * 1024)()
            active = (ctypes.c_uint16 * 256)()
            n = ctypes.c_uint32()
            acks = (ctypes.c_uint64 * 1024)()
            cb.L.rza_gic_export(cb.c, flags, active, ctypes.byref(n), acks)
            if cb.L.rza_gic_overflow(cb.c):
                raise RuntimeError("GIC: more than 256 active interrupts")
            return flags, list(active[:n.value]), acks

        @property
        def enabled(self) -> set:
            return {i for i, f in enumerate(self._export()[0]) if f & 1}

        @property
        def pending(self) -> set:
            return {i for i, f in enumerate(self._export()[0]) if f & 2}

        @property
        def active(self) -> list:
            return self._export()[1]

        @property
        def acks(self):
            import collections
            return collections.Counter({i: a for i, a in enumerate(self._export()[2]) if a})

        @property
        def trace(self) -> list:
            if self._trace_hidden:
                return []
            cb = self._cb
            n = cb.L.rza_gic_trace_count(cb.c)
            p = cb.L.rza_gic_trace_ptr(cb.c)
            return [(p[i].ticks, EV[p[i].ev], p[i].id) for i in range(n)]

        @trace.setter
        def trace(self, value) -> None:
            # compare.py hides the trace while it hashes the Bus (and puts the list back)
            cb = self._cb
            if (not value) and cb.L.rza_gic_trace_count(cb.c) > 0:
                self.__dict__["_trace_hidden"] = True
            else:
                self.__dict__.pop("_trace_hidden", None)       # (not state: keep it out of vars())

        def compare_state(self) -> dict:
            return {"enabled": self.enabled, "pending": self.pending, "active": self.active,
                    "acks": self.acks}

        def __reduce__(self):
            d = dict(self.__dict__)
            d.pop("_trace_hidden", None)
            d.pop("_norm", None)
            en, pe = self.enabled, self.pending
            if self._norm:
                en, pe = sorted(en), sorted(pe)
            d.update(enabled=en, pending=pe, active=self.active, acks=self.acks, trace=self.trace)
            return (_new_gic, (), d)

    return CTicksBus, CGic, COstm, CMtu2, CScif, CRspi, CBuf


_CLASSES = None


def classes():
    global _CLASSES
    if _CLASSES is None:
        _CLASSES = _make_classes()
    return _CLASSES


# ---- C-2.2-15: ports and the bit-banged I2C peer in C ------------------------------------------------
I2C_PHASES = ("idle", "addr", "write", "read", "ack_out", "ack_in", "read_next", "idle_read")
I2C_FIELDS = ("drive", "scl", "sda", "phase", "bits", "nbits", "out_byte", "next_phase")
I2C_INDEX = {"drive": 4, "scl": 5, "sda": 6, "phase": 7, "bits": 8, "nbits": 9, "out_byte": 10, "next_phase": 11}


def dmac_rows() -> dict[tuple[str, int], tuple[int, int, int]]:
    """(kind, register) -> (width, handler, arg) of the CHCTRL hooks of machine.Dmac (C-2.9; arg = the
    channel's register base)."""
    rows = {}
    for n in range(16):
        base = (0xE8200000 + 0x40 * n) if n < 8 else (0xE8200400 + 0x40 * (n - 8))
        rows[("W", base + 0x28)] = (4, 7, base)
        rows[("R", base + 0x28)] = (4, 7, base)
    return rows


def port_rows() -> dict[tuple[str, int], tuple[int, int, int]]:
    """(kind, register) -> (width, handler, arg) of the hooks of machine.Ports (C-2.2-15)."""
    rows = {}
    for n in range(12):
        rows[("W", 0xFCFE3000 + 4 * n)] = (2, 6, 0 << 8 | n)      # Pn
        rows[("W", 0xFCFE3100 + 4 * n)] = (4, 6, 1 << 8 | n)      # PSRn
        rows[("W", 0xFCFE3300 + 4 * n)] = (2, 6, 2 << 8 | n)      # PMn
        rows[("W", 0xFCFE3800 + 4 * n)] = (4, 6, 3 << 8 | n)      # PMSRn
        rows[("R", 0xFCFE3200 + 4 * n)] = (2, 6, 4 << 8 | n)      # PPRn
    return rows


class _PortArray:
    """ports.inputs / out / pm of the C version: a list-like view of a uint16[12] in C (inputs[3] |= 1 << 9
    works). compare_state() and pickles give real lists."""
    __slots__ = ("a",)

    def __init__(self, a):
        self.a = a

    def _i(self, i: int) -> int:
        if i < 0:
            i += 12
        if not 0 <= i < 12:
            raise IndexError(i)
        return i

    def __getitem__(self, i):
        if isinstance(i, slice):
            return list(self.a)[i]
        return self.a[self._i(i)]

    def __setitem__(self, i, v) -> None:
        if isinstance(i, slice):
            vals = list(self.a)
            vals[i] = v
            if len(vals) != 12:
                raise ValueError("12 ports")
            for k, x in enumerate(vals):
                self.a[k] = x & 0xFFFF
            return
        self.a[self._i(i)] = v & 0xFFFF

    def __len__(self) -> int:
        return 12

    def __iter__(self):
        return iter(list(self.a))

    def __eq__(self, other) -> bool:
        try:
            return list(self) == list(other)
        except TypeError:
            return NotImplemented

    def __repr__(self) -> str:
        return repr(list(self))

    def copy(self) -> list:
        return list(self)


class _NDict(dict):
    """ports.pull_downs of the C version: tells C which ports have a Python pull-down when it changes."""
    __slots__ = ("_on_change",)

    def _changed(self):
        f = getattr(self, "_on_change", None)
        if f:
            f()

    def __setitem__(self, k, v):
        super().__setitem__(k, v); self._changed()

    def __delitem__(self, k):
        super().__delitem__(k); self._changed()

    def pop(self, *a):
        r = super().pop(*a); self._changed(); return r

    def update(self, *a, **k):
        super().update(*a, **k); self._changed()

    def setdefault(self, *a):
        r = super().setdefault(*a); self._changed(); return r

    def clear(self):
        super().clear(); self._changed()

    def __ior__(self, other):
        r = super().__ior__(other); self._changed(); return r


class _NList(list):
    """ports.listeners / out_writes of the C version: tells C which ports call Python when it changes."""
    __slots__ = ("_on_change",)

    def _changed(self):
        f = getattr(self, "_on_change", None)
        if f:
            f()

    def append(self, x):
        super().append(x); self._changed()

    def extend(self, x):
        super().extend(x); self._changed()

    def insert(self, i, x):
        super().insert(i, x); self._changed()

    def remove(self, x):
        super().remove(x); self._changed()

    def pop(self, *a):
        r = super().pop(*a); self._changed(); return r

    def clear(self):
        super().clear(); self._changed()

    def __setitem__(self, i, x):
        super().__setitem__(i, x); self._changed()

    def __delitem__(self, i):
        super().__delitem__(i); self._changed()

    def __iadd__(self, other):
        r = super().__iadd__(other); self._changed(); return r


def _make_port_classes():
    from .machine import Ports, _new_ports
    from .peers import I2cBitBangPeer, _new_i2cbb

    class CPorts(Ports):
        """Ports whose pin state (inputs, out, pm) is in C (C-2.2-15). Pickles as a Ports."""
        @property
        def inputs(self):
            return _PortArray(self.bus._cbus.p_arr[0])

        @property
        def out(self):
            return _PortArray(self.bus._cbus.p_arr[1])

        @property
        def pm(self):
            return _PortArray(self.bus._cbus.p_arr[2])

        def level(self, n: int) -> int:
            """Ports.level with the C arrays read directly (C-2.12; Ports.line / driven went through
            _PortArray for every bit). Every pull-down function of port n is still called, in the same
            order, as line() did."""
            a = self.bus._cbus.p_arr
            v, out, pm = a[0][n], a[1], a[2]
            for (port, bit), (oport, obit) in self.wires.items():
                if port == n:
                    v = (v & ~(1 << bit)) | (((out[oport] >> obit) & 1) << bit)
            pmn, outn = pm[n], out[n]
            for (port, bit), pd in self.pull_downs.items():
                if port == n:
                    d = 1 if (pmn >> bit) & 1 else (outn >> bit) & 1
                    if pd is not None and not pd():
                        d = 0
                    v = (v & ~(1 << bit)) | (d << bit)
            return v

        def compare_state(self) -> dict:
            a = self.bus._cbus.p_arr
            return {"inputs": list(a[0]), "out": list(a[1]), "pm": list(a[2])}

        def __reduce__(self):
            d = dict(self.__dict__)
            for k, t in (("pull_downs", dict), ("listeners", list), ("out_writes", list)):
                if k in d:
                    d[k] = t(d[k])
            d.update(self.compare_state())
            return (_new_ports, (), dict(sorted(d.items())))

    def _field(name):
        i = I2C_INDEX[name]

        flag = {"phase": 12, "next_phase": 13}.get(name)

        def get(self):
            cb = self.ports.bus._cbus
            v = cb.i2c_arr[i]
            if flag is None:
                return v
            # the same str object as the Python version would hold: the one from the snapshot until the
            # first assignment, then the literal (only the identity differs; it shows in a pickle's memo)
            return cb.i2c_orig[name] if not cb.i2c_arr[flag] else I2C_PHASES[v]

        def set_(self, v):
            cb = self.ports.bus._cbus
            if flag is not None:
                v = I2C_PHASES.index(v)
                cb.i2c_arr[flag] = 1
            cb.i2c_arr[i] = v
        return property(get, set_)

    class CI2c(I2cBitBangPeer):
        """The bit-banged I2C peer with its state machine in C (C-2.2-15). Pickles as an I2cBitBangPeer."""
        drive = _field("drive")
        scl = _field("scl")
        sda = _field("sda")
        phase = _field("phase")
        bits = _field("bits")
        nbits = _field("nbits")
        out_byte = _field("out_byte")
        next_phase = _field("next_phase")

        def _changed(self, n: int) -> None:
            if n == self.port:
                cb = self.ports.bus._cbus
                cb.L.rza_i2c_changed(cb.c)

        def compare_state(self) -> dict:
            return {k: getattr(self, k) for k in I2C_FIELDS}

        def __reduce__(self):
            d = dict(self.__dict__)
            d.update(self.compare_state())
            return (_new_i2cbb, (), dict(sorted(d.items())))

    return CPorts, CI2c


def _make_dma_classes():
    from .machine import Dmac, _new_dmac
    from .ssif import Ssif

    class CDmac(Dmac):
        """Dmac whose continuous streams (update) run in C (C-2.3). `streams` in __dict__ is brought up to
        date from C before Python reads it (_dma_pull) and copied to C after Python changed it (_dma_push);
        the dicts and their key strings stay the same objects. Pickles as a Dmac."""
        def _ctrl(self, n: int, base: int, v: int) -> None:
            cb = self.bus._cbus
            cb._dma_pull()
            if cb.__dict__.get("dm_fast_check"):
                cb._dm_checked(n, base, v)
            else:
                Dmac._ctrl(self, n, base, v)
            cb._dma_push()
            cb._dm_pend()

        def complete_pending(self) -> None:
            had = bool(self.__dict__.get("pending"))
            Dmac.complete_pending(self)
            if had and not self.__dict__.get("pending"):   # (called every slice while something waits)
                self.bus._cbus._dm_pend()

        @property
        def transfers(self):
            """C-2.15 stage 2: the transfers C made (CHCTRL in C) are added when Python reads the list."""
            self.bus._cbus._dm_flush()
            return self.__dict__["transfers"]

        @transfers.setter
        def transfers(self, v):
            self.bus._cbus._dm_flush()
            self.__dict__["transfers"] = v

        def update(self) -> None:
            self.bus._cbus._dma_run()

        def resume_streams(self) -> None:
            cb = self.bus._cbus
            cb._dma_pull()
            Dmac.resume_streams(self)
            cb._dma_push()

        def next_event(self):
            return None                        # the streams are in rza_next_event

        def compare_state(self) -> dict:
            cb = self.bus._cbus
            cb._dma_pull()
            cb._dm_flush()
            return {}

        def __reduce__(self):
            cb = self.bus._cbus
            cb._dma_pull()
            cb._dm_flush()
            return (_new_dmac, (), dict(sorted(self.__dict__.items())))

    class CSsif(Ssif):
        """Ssif whose transmit frames wait in C until Python reads `sinks` (C-2.3); `sources` tells C which
        receive channels have a Python source. Pickles as an Ssif."""
        @property
        def sinks(self):
            self.bus._cbus._tx_flush()
            return self.__dict__["sinks"]

        @sinks.setter
        def sinks(self, v):
            self.bus._cbus._tx_flush()
            self.__dict__["sinks"] = v

        @property
        def sink_limit(self):
            return self.__dict__["sink_limit"]

        @sink_limit.setter
        def sink_limit(self, v):
            cb = self.bus._cbus
            cb._tx_flush()
            self.__dict__["sink_limit"] = v
            cb._dma_config()

        @property
        def rate(self):
            return self.__dict__["rate"]

        @rate.setter
        def rate(self, v):
            self.__dict__["rate"] = v
            self.bus._cbus._dma_config()

        @property
        def sources(self):
            return self.__dict__["sources"]

        @sources.setter
        def sources(self, v):
            d = _NDict(v)
            d._on_change = self.bus._cbus._dma_config
            self.__dict__["sources"] = d
            self.bus._cbus._dma_config()

        def compare_state(self) -> dict:
            return {"sinks": self.sinks, "sources": dict(self.__dict__["sources"])}

        def __reduce__(self):
            self.bus._cbus._tx_flush()
            d = dict(self.__dict__)
            d["sources"] = dict(d["sources"])
            py = getattr(self.bus._cbus, "_ssif_py", Ssif)          # the board's own class (board.py Ssif16)
            return (py.__reduce__(py.__new__(py))[0], (), dict(sorted(d.items())))

    return CDmac, CSsif


_C_SSIF_SUB: dict = {}


def _c_ssif_for(csif, py):
    """CSsif with the receive bytes of an Ssif subclass (the IC-7300's Ssif7300, 16-byte frames)."""
    k = (csif, py)
    if k not in _C_SSIF_SUB:
        _C_SSIF_SUB[k] = type("C" + py.__name__, (csif, py), {"__module__": __name__})
    return _C_SSIF_SUB[k]


_DMA_CLASSES = None


_SYNC_CLASSES: dict = {}
SY_ON, SY_CH, SY_PREV, SY_SEEN, SY_PYNEED, SY_NLOG, SY_DEF, SY_PYCALLS, SY_CCALLS = range(9)


def sync_class(cls):
    """4-3: the C version of a synchronous receive peer class (board7300.SyncRx): its usual receives are done in C
    (rzabus.c sync_write); prev, seen, log and commands stay in the object's __dict__ and take what C did when they
    are read (and before Python handles a write); queue and source tell C when Python must answer. Pickles as cls."""
    k = _SYNC_CLASSES.get(cls)
    if k is not None:
        return k
    import copyreg

    def field(name, mirror=None):
        def get(self):
            self._drain()
            return self.__dict__[name]

        def set_(self, v):
            self.__dict__[name] = v
            cb = self.__dict__.get("_cb")
            if mirror is not None and cb is not None:
                cb.sy_arr[mirror] = v
        return property(get, set_)

    def flag(name):
        def get(self):
            return self.__dict__[name]

        def set_(self, v):
            self.__dict__[name] = v
            self._need()
        return property(get, set_)

    class CSync(cls):
        prev = field("prev", SY_PREV)
        seen = field("seen", SY_SEEN)
        log = field("log")
        commands = field("commands")
        queue = flag("queue")
        source = flag("source")

        def _drain(self) -> None:
            cb = self.__dict__.get("_cb")
            if cb is None:
                return
            a, d = cb.sy_arr, self.__dict__
            d["prev"], d["seen"] = int(a[SY_PREV]), int(a[SY_SEEN])
            n = ctypes.c_uint32()
            p = cb.L.rza_sync_cmds(cb.c, ctypes.byref(n))
            if n.value:
                d["commands"].extend(struct.unpack(f"<{n.value // 4}I", ctypes.string_at(p, n.value)))
            if a[SY_NLOG]:
                # the very object Python's _scr keeps (bytes(SYNC_RX_DEFAULT) is that object): the same pickle
                d["log"].extend([cb.sy_default] * int(a[SY_NLOG]))
            if n.value or a[SY_NLOG]:
                cb.L.rza_sync_clear(cb.c)

        def compare_state(self) -> dict:
            self._drain()
            return {k: self.__dict__[k] for k in ("prev", "seen", "log", "commands")}

        def _need(self) -> None:
            cb = self.__dict__.get("_cb")
            if cb is not None:
                cb.sy_arr[SY_PYNEED] = int(bool(self.__dict__.get("queue")) or self.__dict__.get("source") is not None)

        def _scr(self, v: int) -> None:
            self._drain()
            cls._scr(self, v)
            self._need()

        def __reduce_ex__(self, protocol):
            # the same pickle as the Python object's (copyreg.__newobj__ of cls, its __dict__ in its order): the
            # pickler checks obj.__class__ against cls, so __class__ reads as cls (type() still gives this class)
            self._drain()
            d = {k: v for k, v in self.__dict__.items() if k != "_cb"}
            return (copyreg.__newobj__, (cls,), d)

        @property
        def __class__(self):
            return cls

        @__class__.setter
        def __class__(self, v):
            object.__dict__["__class__"].__set__(self, v)

    CSync.__name__ = "C" + cls.__name__
    _SYNC_CLASSES[cls] = CSync
    return CSync


def dma_classes():
    global _DMA_CLASSES
    if _DMA_CLASSES is None:
        _DMA_CLASSES = _make_dma_classes()
    return _DMA_CLASSES


_PORT_CLASSES = None

# --- C-2.9 stage 4: peers.PanelLink in C (rzabus.c PN_* / PF_*) ---------------------------------------
PANEL_FIELDS = ("attn", "period", "next_report_at", "window_served", "reports_requested", "delay", "ready_at",
                "seen", "replies", "fill", "status")
PN_ON, PN_SCIF, PN_BASE, PN_GATE, PN_PD, PN_SEQ, PN_READY_NONE, PN_STATUS_NONE, PN_STATUS_LEN, PN_NFRAMES, \
    PN_RUNS, PN_WPORT, PN_WBIT = range(13)
PN_V, PN_S = 16, 32
_PANEL_BOOL = ("attn", "window_served")


def panel_get(cb, name):
    """A field of the C PanelLink of CBus cb, as the Python object holds it."""
    a = cb.pn_arr
    f = PANEL_FIELDS.index(name)
    if name == "ready_at":
        return None if a[PN_READY_NONE] else a[PN_V + f]
    if name == "status":
        return None if a[PN_STATUS_NONE] else ctypes.string_at(cb.pn_st, a[PN_STATUS_LEN])
    v = a[PN_V + f]
    return bool(v) if name in _PANEL_BOOL else v


def panel_frames(cb) -> list:
    """frames_in of the C PanelLink of cb (a new list; the bytes objects are kept between calls)."""
    a = cb.pn_arr
    n = a[PN_NFRAMES]
    cache = cb.__dict__.setdefault("_pf_cache", [[], 0])           # frames, bytes parsed
    fr, off = cache
    if len(fr) > n:                                                 # (replaced: parse again)
        fr, off = [], 0
    if len(fr) < n:
        ln = ctypes.c_uint32()
        p = cb.L.rza_panel_frames(cb.c, ctypes.byref(ln))
        raw = ctypes.string_at(p + off, ln.value - off) if ln.value > off else b""
        i = 0
        while len(fr) < n:
            e = raw.index(0xFE, i)
            fr.append(raw[i:e + 1])
            i = e + 1
        off += i
        cache[0], cache[1] = fr, off
    return list(fr)


class _Frames:
    """PanelLink.frames_in when the panel is in C: a read-only list of bytes whose len() is cheap
    (PanelHandshake looks at it every update)."""
    __slots__ = ("cb",)

    def __init__(self, cb):
        self.cb = cb

    def __len__(self) -> int:
        return self.cb.pn_arr[PN_NFRAMES]

    def __iter__(self):
        return iter(panel_frames(self.cb))

    def __getitem__(self, k):
        return panel_frames(self.cb)[k]

    def __eq__(self, other) -> bool:
        return panel_frames(self.cb) == list(other)

    __hash__ = None

    def __repr__(self) -> str:
        return repr(panel_frames(self.cb))


def _make_panel_class():
    import copyreg
    from .peers import PanelLink

    def field(name):
        f = PANEL_FIELDS.index(name)

        def get(self):
            return panel_get(self.bus._cbus, name)

        def set_(self, v):
            cb = self.bus._cbus
            a = cb.pn_arr
            if name == "attn":
                cb.L.rza_panel_set_attn(cb.c, int(bool(v)))          # also the mirrored P5_4; marks it set
                return
            if name == "ready_at":
                a[PN_READY_NONE], a[PN_V + f] = (1, 0) if v is None else (0, int(v))
            elif name == "status":
                if v is None:
                    a[PN_STATUS_NONE] = 1
                else:
                    v = bytes(v)
                    if len(v) > 256:
                        raise ValueError("PanelLink.status: at most 256 bytes with the panel in C")
                    ctypes.memmove(cb.pn_st, v, len(v))
                    a[PN_STATUS_LEN], a[PN_STATUS_NONE] = len(v), 0
            else:
                a[PN_V + f] = int(v)
            if not a[PN_S + f]:
                a[PN_SEQ] += 1
                a[PN_S + f] = a[PN_SEQ]
        return property(get, set_)

    def frames_get(self):
        return _Frames(self.bus._cbus)

    def frames_set(self, v):
        cb = self.bus._cbus
        fr = [bytes(x) for x in v]
        if any(not x or x.find(0xFE) != len(x) - 1 for x in fr):
            raise ValueError("PanelLink.frames_in (C): every frame ends at its only 0xFE")
        raw = b"".join(fr)
        cb.L.rza_panel_frames_set(cb.c, raw, len(raw), len(fr))
        cb.__dict__.pop("_pf_cache", None)

    class CPanel(PanelLink):
        """The panel sub-CPU link with its state and update() in C (C-2.9 stage 4). The fields in C are
        data descriptors, so the stale values left in __dict__ only keep the order of its keys; it pickles
        as the PanelLink it would be (same class, same __dict__ order and values)."""
        _fp_compare = True                      # CBus._fingerprint: look at compare_state()
        frames_in = property(frames_get, frames_set)

        def update(self) -> None:
            cb = self.bus._cbus
            if cb.panel_check:
                cb._panel_checked()
            else:
                cb.L.rza_panel_update(cb.c)

        def compare_state(self) -> dict:
            return panel_state(self.bus._cbus, self)

        def __reduce_ex__(self, proto):
            return (copyreg.__newobj__, (PanelLink,), panel_py_dict(self.bus._cbus, self), None, None)

        def __reduce__(self):
            return self.__reduce_ex__(2)

        # pickle checks that the class given to __newobj__ is obj.__class__: the instance says PanelLink
        # (type(obj) stays CPanel), so it pickles with the bytes of the Python object
        _cls_slot = object.__dict__["__class__"]
        __class__ = property(lambda self: PanelLink,
                             lambda self, cls: CPanel._cls_slot.__set__(self, cls))

    for name in PANEL_FIELDS:
        setattr(CPanel, name, field(name))
    return CPanel


def panel_state(cb, p) -> dict:
    """The fields of the C PanelLink that its Python object would have in __dict__, and frames_in."""
    a = cb.pn_arr
    d = {name: panel_get(cb, name) for f, name in enumerate(PANEL_FIELDS) if a[PN_S + f]}
    d["frames_in"] = panel_frames(cb)
    return d


def panel_py_dict(cb, p) -> dict:
    """The __dict__ the Python PanelLink would have: the keys of the attach in their order with the
    values from C, then the fields first assigned since then, in that order."""
    a = cb.pn_arr
    st = panel_state(cb, p)
    d = dict(p.__dict__)
    for k in d:
        if k in st:
            d[k] = st[k]
    later = sorted((a[PN_S + f], name) for f, name in enumerate(PANEL_FIELDS) if a[PN_S + f] > 0 and name not in d)
    for _, name in later:
        d[name] = st[name]
    return d


# --- C-2.13 stage 1: peers.DspVersionPeer in C (rzabus.c DV_*) -----------------------------------------
DV_ON, DV_CH, DV_GATE, DV_PD, DV_READY, DV_BOOT, DV_DELAY, DV_DIGITS, DV_TINT, DV_FN, DV_OUTN, DV_OUTPOS, \
    DV_VMASK, DV_RUNS, DV_BYTES = range(15)
DSP_FIELDS = ("frame", "out", "pending", "ready_at", "booting", "log")


def dsp_buf(cb, which: int) -> bytes:
    n = ctypes.c_uint32()
    p = cb.L.rza_dsp_buf(cb.c, which, ctypes.byref(n))
    return ctypes.string_at(p, n.value) if n.value else b""


def dsp_log(cb) -> list:
    """`log` of the C DspVersionPeer (a new list; the bytes objects are kept between calls)."""
    cache = cb.__dict__.setdefault("_dl_cache", [])
    n = ctypes.c_uint32()
    p = cb.L.rza_dsp_buf(cb.c, 1, ctypes.byref(n))
    k = n.value // 4
    if len(cache) > k:
        del cache[:]
    if len(cache) < k:
        raw = ctypes.string_at(p + 4 * len(cache), 4 * (k - len(cache)))
        cache.extend(raw[i:i + 4] for i in range(0, len(raw), 4))
    return list(cache)


def dsp_get(cb, name):
    """A field of the C DspVersionPeer, as the Python object holds it."""
    a, by = cb.dv_arr, cb.dv_bytes
    if name == "frame":
        return list(by[0:a[DV_FN]])
    if name == "out":
        return list(by[4 + a[DV_OUTPOS]:4 + a[DV_OUTN]])
    if name == "pending":
        raw = dsp_buf(cb, 0)
        return [raw[i:i + 4] for i in range(0, len(raw), 4)]
    if name == "ready_at":
        return a[DV_READY]
    if name == "booting":
        return bool(a[DV_BOOT])
    return dsp_log(cb)


def dsp_set(cb, name, v) -> None:
    a, by = cb.dv_arr, cb.dv_bytes
    if name == "frame":
        v = [int(x) & 0xFF for x in v]
        if len(v) > 3:
            raise ValueError("DspVersionPeer.frame (C): at most 3 bytes")
        for i, x in enumerate(v):
            by[i] = x
        a[DV_FN] = len(v)
    elif name == "out":
        v = [int(x) & 0xFF for x in v]
        if len(v) > 4:
            raise ValueError("DspVersionPeer.out (C): at most 4 bytes")
        for i, x in enumerate(v):
            by[4 + i] = x
        a[DV_OUTPOS], a[DV_OUTN] = 0, len(v)
    elif name in ("pending", "log"):
        v = [bytes(x) for x in v]
        if any(len(x) != 4 for x in v):
            raise ValueError(f"DspVersionPeer.{name} (C): 4-byte words")
        raw = b"".join(v)
        if cb.L.rza_dsp_buf_set(cb.c, 0 if name == "pending" else 1, raw, len(raw)):
            raise MemoryError("rza_dsp_buf_set")
        cb.__dict__.pop("_dl_cache", None)
    elif name == "ready_at":
        a[DV_READY] = int(v)
        cb.L.rza_dsp_sync_pd(cb.c)
    else:
        a[DV_BOOT] = int(bool(v))
        cb.L.rza_dsp_sync_pd(cb.c)


def _make_dsp_class():
    import copyreg
    from .peers import DspVersionPeer

    def field(name):
        return property(lambda self: dsp_get(self.bus._cbus, name), lambda self, v: dsp_set(self.bus._cbus, name, v))

    class CDsp(DspVersionPeer):
        """The DSP/FPGA side of RSPI3 with its state, byte() and update() in C (C-2.13 stage 1). The fields
        are data descriptors (the stale values in __dict__ only keep the order of its keys); it pickles as
        the DspVersionPeer it would be."""
        _fp_compare = True

        def byte(self, ch: int, b: int) -> int:
            cb = self.bus._cbus
            if cb.dsp_check:
                return cb._dsp_checked("byte", b)
            return cb.L.rza_dsp_byte(cb.c, b)

        def update(self) -> None:
            cb = self.bus._cbus
            if cb.dsp_check:
                cb._dsp_checked("update", None)
            else:
                cb.L.rza_dsp_update(cb.c)

        def versions_are(self, dsp: str, fpga: str) -> None:
            super().versions_are(dsp, fpga)
            self.bus._cbus._dsp_versions(self.VERSIONS)

        def compare_state(self) -> dict:
            cb = self.bus._cbus
            return {name: dsp_get(cb, name) for name in DSP_FIELDS}

        def fp_state(self) -> dict:
            """For the gate check's fingerprint: the log as its length and last frames (cheap)."""
            cb = self.bus._cbus
            n = ctypes.c_uint32()
            p = cb.L.rza_dsp_buf(cb.c, 1, ctypes.byref(n))
            tail = ctypes.string_at(p + max(0, n.value - 16), min(16, n.value)) if n.value else b""
            d = {name: dsp_get(cb, name) for name in DSP_FIELDS if name != "log"}
            d["log"] = ("#len", n.value // 4, tail)
            return d

        def __reduce_ex__(self, proto):
            cb = self.bus._cbus
            d = dict(self.__dict__)
            for name in DSP_FIELDS:
                d[name] = dsp_get(cb, name)
            return (copyreg.__newobj__, (DspVersionPeer,), d, None, None)

        def __reduce__(self):
            return self.__reduce_ex__(2)

        _cls_slot = object.__dict__["__class__"]
        __class__ = property(lambda self: DspVersionPeer,
                             lambda self, cls: CDsp._cls_slot.__set__(self, cls))

    for name in DSP_FIELDS:
        setattr(CDsp, name, field(name))
    return CDsp


# --- C-2.13 stage 2: peers.PanelHandshake in C (rzabus.c HS_*) ---------------------------------------
HS_ON, HS_PORT, HS_REQ, HS_GATE, HS_PD, HS_LOW, HS_FAT, HS_RUNS, HS_WRITES = range(9)


def _make_hs_class():
    import copyreg
    from .peers import PanelHandshake

    def low_get(self):
        return bool(self._cb_hs()[HS_LOW])

    def low_set(self, v):
        cb = self._cbus_of()
        cb.hs_arr[HS_LOW] = int(bool(v))
        cb.L.rza_hs_sync_pd(cb.c)

    def fat_get(self):
        return int(self._cb_hs()[HS_FAT])

    def fat_set(self, v):
        self._cb_hs()[HS_FAT] = int(v)

    class CHs(PanelHandshake):
        """P7_11 / P7_9 of the panel link with `low`, `frames_at`, _write() and update() in C (C-2.13
        stage 2). Pickles as the PanelHandshake it would be. Its out_writes entry and pull-down stay the
        bound methods / closure of the Python object (they pickle as before; through the descriptors they
        act on the C state)."""
        _fp_compare = True
        low = property(low_get, low_set)
        frames_at = property(fat_get, fat_set)

        def _cbus_of(self):
            return self.panel.bus._cbus

        def _cb_hs(self):
            return self._cbus_of().hs_arr

        def update(self) -> None:
            cb = self._cbus_of()
            if cb.hs_check:
                cb._hs_checked("update", None)
            else:
                cb.L.rza_hs_update(cb.c)

        def compare_state(self) -> dict:
            return {"low": self.low, "frames_at": self.frames_at}

        def __reduce_ex__(self, proto):
            d = dict(self.__dict__)
            d["low"], d["frames_at"] = self.low, self.frames_at
            return (copyreg.__newobj__, (PanelHandshake,), d, None, None)

        def __reduce__(self):
            return self.__reduce_ex__(2)

        _cls_slot = object.__dict__["__class__"]
        __class__ = property(lambda self: PanelHandshake,
                             lambda self, cls: CHs._cls_slot.__set__(self, cls))
    return CHs


# --- C-2.15 stage 1: machine.Rgpvg's FIFO bookkeeping in C (rzabus.c GP_*) ------------------------------
GP_ON, GP_CHECK, GP_LOGFULL, GP_DELAY, GP_WORDS, GP_TOTAL, GP_EVENT, GP_READY, GP_DLEFT, GP_RNEXT, \
    GP_RUNS, GP_PYN, GP_PEND = range(13)
GP_FIELDS = {"words": GP_WORDS, "total": GP_TOTAL, "event": GP_EVENT, "ready_at": GP_READY,
             "data_left": GP_DLEFT, "reg_next": GP_RNEXT}
GP_FIFO = 0xE8104000
GP_LO, GP_HI = 0xE8100000, 0xE8200000


def _make_gpu_class():
    import copyreg
    from .machine import Rgpvg

    def field(name, k):
        def get(self):
            v = int(self.bus._cbus.gp_arr[k])
            return bool(v) if k == GP_EVENT else v

        def put(self, v):
            self.bus._cbus.gp_arr[k] = int(v)
            if name not in self.__dict__:               # the key's place in __dict__ (pickle order)
                self.__dict__[name] = v
        return property(get, put)

    class CGpu(Rgpvg):
        """The R-GPVG with the bookkeeping of its command FIFO in C (C-2.15 stage 1): words, total, event,
        ready_at, data_left and reg_next are data descriptors over C (the stale values in __dict__ only keep
        the order of its keys); the register writes C took wait in C until CBus._gp_flush moves them into
        regs (before any Python code of the model runs, and when `regs`, compare or a pickle reads them).
        Its write hooks stay the bound methods of the Python object. Pickles as the Rgpvg it would be."""
        _fp_compare = True

        @property
        def regs(self):
            self.bus._cbus._gp_flush()
            return self.__dict__["regs"]

        @regs.setter
        def regs(self, v):
            self.bus._cbus._gp_flush()
            self.__dict__["regs"] = v

        def compare_state(self) -> dict:
            d = {name: getattr(self, name) for name in GP_FIELDS if name in self.__dict__}
            d["regs"] = self.regs
            return d

        def __reduce_ex__(self, proto):
            d = dict(self.__dict__)
            d.update(self.compare_state())
            return (copyreg.__newobj__, (Rgpvg,), d, None, None)

        def __reduce__(self):
            return self.__reduce_ex__(2)

        _cls_slot = object.__dict__["__class__"]
        __class__ = property(lambda self: Rgpvg, lambda self, cls: CGpu._cls_slot.__set__(self, cls))

    for name, k in GP_FIELDS.items():
        setattr(CGpu, name, field(name, k))
    return CGpu


_GPU_CLASS = None


def gpu_class():
    global _GPU_CLASS
    if _GPU_CLASS is None:
        _GPU_CLASS = _make_gpu_class()
    return _GPU_CLASS


_HS_CLASS = None


def hs_class():
    global _HS_CLASS
    if _HS_CLASS is None:
        _HS_CLASS = _make_hs_class()
    return _HS_CLASS


_DSP_CLASS = None


def dsp_class():
    global _DSP_CLASS
    if _DSP_CLASS is None:
        _DSP_CLASS = _make_dsp_class()
    return _DSP_CLASS


_PANEL_CLASS = None


def panel_class():
    global _PANEL_CLASS
    if _PANEL_CLASS is None:
        _PANEL_CLASS = _make_panel_class()
    return _PANEL_CLASS


def port_classes():
    global _PORT_CLASSES
    if _PORT_CLASSES is None:
        _PORT_CLASSES = _make_port_classes()
    return _PORT_CLASSES


class CBus:
    def __init__(self, windows, lib: ctypes.CDLL | None = None):
        """windows: [(base, size), ...] (machine.PERIPHERAL_WINDOWS)."""
        self.L = lib or load()
        n = len(windows)
        base = (ctypes.c_uint32 * n)(*[w[0] for w in windows])
        size = (ctypes.c_uint32 * n)(*[w[1] for w in windows])
        self.c = self.L.rza_create(n, base, size)
        if not self.c:
            raise MemoryError("rza_create")
        self.windows = []
        self.pages: dict[int, tuple] = {}
        for i, (b, s) in enumerate(windows):
            ptr = self.L.rza_window_ptr(self.c, i)
            mv = memoryview((ctypes.c_uint8 * s).from_address(ptr)).cast("B")
            self.windows.append((b, s, mv))
            for a in range(b, b + s, 1 << PAGE):
                self.pages[a >> PAGE] = (mv, b)
        self.bus = None
        self.pending_exc: BaseException | None = None
        self.on_error = lambda: None          # the CPU front end stops the CPU here
        self._sig = None
        self._log_synced = 0
        # no notify callback: C drops the MTU2 caches itself
        self._keep = (RD(self._rd), WR(self._wr), SRD(self._srd), SWR(self._swr), NOTIFY(self._notify))
        self.L.rza_set_callbacks(self.c, self._keep[0], self._keep[1], self._keep[2], self._keep[3], NOTIFY())
        self.L.rza_set_notify_range(self.c, *MTU2_NOTIFY)
        self._fifo_keep = (PEER(self._peer), END(self._end))
        self.L.rza_fifo_set_callbacks(self.c, *self._fifo_keep)

    # --- callbacks into the Python models --------------------------------
    def _fail(self, e: BaseException) -> None:
        if self.pending_exc is None:
            self.pending_exc = e
        self.on_error()

    def _rd(self, reg: int) -> int:
        try:
            return self.bus.read_hooks[reg][1]() & M64
        except BaseException as e:           # noqa: BLE001 (ctypes would swallow it)
            self._fail(e)
            return 0

    def _wr(self, reg: int, value: int) -> None:
        try:
            if GP_LO <= reg < GP_HI and self.__dict__.get("_gp") is not None:
                self._gp_write(reg, value)              # C-2.15: the R-GPVG in C
                return
            self.bus.write_hooks[reg][1](value)
        except BaseException as e:           # noqa: BLE001
            self._fail(e)

    def _srd(self, addr: int, size: int) -> int:
        try:
            return self.bus.sized_read_hooks[addr](size) & M64
        except BaseException as e:           # noqa: BLE001
            self._fail(e)
            return 0

    def _swr(self, addr: int, value: int, size: int) -> None:
        try:
            self.bus.sized_write_hooks[addr](value, size)
        except BaseException as e:           # noqa: BLE001
            self._fail(e)

    def _notify(self) -> None:
        try:
            self.bus.mtu2.__dict__.pop("_due", None)     # Bus.write: MTU2 compare times may change
        except BaseException as e:           # noqa: BLE001
            self._fail(e)

    # --- attach ----------------------------------------------------------
    def _win(self, addr: int):
        e = self.pages.get(addr >> PAGE)
        return e

    def attach(self, bus) -> None:
        """Move bus.regs into C and route bus._get / _put / read / write through C."""
        self.bus = bus
        for _, size, mv in self.windows:      # a previous attach may have left bytes
            mv[:] = bytes(size)
        self.L.rza_seen_clear(self.c)
        outside = {}
        for a, v in list(bus.regs.items()):
            e = self.pages.get(a >> PAGE)
            if e is None:
                outside[a] = v
            else:
                e[0][a - e[1]] = v
        bus.regs.clear()
        bus.regs.update(outside)            # bytes outside the windows stay in the dict
        for (kind, addr, size), n in bus.seen.items():
            self.L.rza_seen_add(self.c, 1 if kind == "W" else 0, addr, size, n)
        bus.seen.clear()
        self.L.rza_log_config(self.c, bus.log_limit, len(bus.log))
        self._log_synced = 0
        self._sig = None

        pages, regs, L, c = self.pages, bus.regs, self.L, self.c
        from_bytes = int.from_bytes

        def _get(addr: int, size: int) -> int:
            e = pages.get(addr >> PAGE)
            if e is None:
                g = regs.get
                return sum(g(addr + i, 0) << (8 * i) for i in range(size))
            o = addr - e[1]
            if size == 1:
                return e[0][o]
            return from_bytes(e[0][o:o + size], "little")

        def _put(addr: int, size: int, value: int) -> None:
            e = pages.get(addr >> PAGE)
            if e is None:
                for i in range(size):
                    regs[addr + i] = (value >> (8 * i)) & 0xFF
                return
            o = addr - e[1]
            if size == 1:
                e[0][o] = value & 0xFF
            else:
                e[0][o:o + size] = (value & ((1 << (8 * size)) - 1)).to_bytes(size, "little")

        orig_read, orig_write = type(bus).read, type(bus).write
        cb = self

        def read(pc: int, addr: int, size: int) -> int:
            if (addr >> PAGE) in pages:
                v = L.rza_read(c, addr, size)
                if cb.pending_exc is not None:
                    cb._raise()
                return v
            return orig_read(bus, pc, addr, size)

        def write(pc: int, addr: int, size: int, value: int) -> None:
            if (addr >> PAGE) in pages:
                L.rza_write(c, addr, size, value & M64)
                if cb.pending_exc is not None:
                    cb._raise()
                return
            orig_write(bus, pc, addr, size, value)

        bus._get, bus._put, bus.read, bus.write = _get, _put, read, write
        self._old_cbus = bus.__dict__.get("_cbus")
        bus._cbus = self
        self.logs_dirty = False
        self.lazy_logs = os.environ.get("IC705_C_LAZY_LOGS", "1") != "0"   # C-2.12 (CTicksBus.log / seen)
        self._attach_gic(bus)
        if not isinstance(getattr(type(bus), "seen", None), property):    # (inherited by another radio's class)
            self.lazy_logs = False                     # the C GIC is off: bus is a plain Bus, sync every run
        parts = getattr(bus, "c_parts", None)
        if parts is None:                              # the IC-705's machine.Bus
            self._attach_ports(bus)
            self._attach_panel(bus)
            self._attach_dsp(bus)
            self._attach_hs(bus)
            self._attach_dma(bus)
            self._attach_gpu(bus)
        else:                                          # another radio's wiring names its own (3-1)
            parts(self)
        self._build_plan(bus)


    # --- C-2.9 stage 4: the panel sub-CPU link ------------------------------------------------------
    def _attach_panel(self, bus) -> None:
        """peers.PanelLink moves into C: its fields, frames_in, update() and the quiet time of its gate; the
        C slice loop runs it before part 1 without calling Python. Its P5_4 pull-down (attn_level) is
        mirrored in C. IC705_C_PANEL=0 keeps the Python model. IC705_C_PANEL_CHECK=1: every update is
        also done by the Python code on a shadow copy and compared (panel_stats, panel_log)."""
        import os
        from .peers import PanelLink
        CPanel = panel_class()
        L, c = self.L, self.c
        self.pn_arr = (ctypes.c_int64 * 48).from_address(L.rza_panel_ptr(c))
        self.pn_st = L.rza_panel_status_ptr(c)
        for k in range(48):
            self.pn_arr[k] = 0
        self.pn_arr[PN_PD] = -1
        L.rza_panel_frames_set(c, b"", 0, 0)
        self.__dict__.pop("_pf_cache", None)
        self._panel = None
        self.panel_check = os.environ.get("IC705_C_PANEL_CHECK") == "1"
        self.panel_n = self.panel_bad = 0
        self.panel_log: list = []
        p = bus.__dict__.get("panel")
        if p is None:
            return
        old = getattr(self, "_old_cbus", None)
        if isinstance(p, CPanel):                       # from an earlier attach: back to Python first
            d = panel_py_dict(old, p) if old is not None and getattr(old, "_panel", None) is p else dict(p.__dict__)
            p.__dict__.clear()
            p.__dict__.update(d)
            p.__class__ = PanelLink
        CScif = classes()[4]
        sc = p.__dict__.get("scif")
        st = p.__dict__.get("status", None)
        fr = p.__dict__.get("frames_in")
        if (os.environ.get("IC705_C_PANEL", "1") == "0" or type(p) is not PanelLink
                or not getattr(self, "_ports_on", False) or not p.__dict__.get("attn_installed", False)
                or not isinstance(sc, CScif) or sc is not bus.scif[sc.n] or not L.rza_in_window(c, sc.base + 8)
                or not isinstance(fr, list) or any(not isinstance(x, bytes) or not x or x.find(0xFE) != len(x) - 1
                                                   for x in fr)
                or not (st is None or (isinstance(st, bytes) and len(st) <= 256))
                or not isinstance(getattr(p, "fill"), int) or not 0 <= p.fill < 256):
            return
        a = self.pn_arr
        a[PN_SCIF], a[PN_BASE] = sc.n, sc.base
        a[PN_WPORT], a[PN_WBIT] = p.PORT_WINDOW
        for f, name in enumerate(PANEL_FIELDS):
            v = getattr(p, name)
            if name == "ready_at":
                a[PN_READY_NONE], a[PN_V + f] = (1, 0) if v is None else (0, int(v))
            elif name == "status":
                if v is None:
                    a[PN_STATUS_NONE] = 1
                else:
                    ctypes.memmove(self.pn_st, v, len(v))
                    a[PN_STATUS_LEN] = len(v)
            else:
                a[PN_V + f] = int(v)
            a[PN_S + f] = -1 if name in p.__dict__ else 0
        raw = b"".join(fr)
        L.rza_panel_frames_set(c, raw, len(raw), len(fr))
        p.__class__ = CPanel
        a[PN_ON] = 1
        self._panel = p
        self._port_masks()                              # P5_4 (attn_level) mirrored now

    def _attach_dsp(self, bus) -> None:
        """C-2.13 stage 1: peers.DspVersionPeer (RSPI3 and P7_6) moves into C: its fields, byte(), update()
        and its gate's quiet time; the C slice loop runs its gate without Python (rza_gate_part), and the
        RSPI transfer calls the C byte() without Python. IC705_C_DSP=0 keeps the Python model.
        IC705_C_DSP_CHECK=1: every byte and update also runs the Python code on a shadow copy (dsp_stats,
        dsp_log)."""
        import os
        from .peers import DspVersionPeer
        CDsp = dsp_class()
        L, c = self.L, self.c
        self.dv_arr = (ctypes.c_int64 * 24).from_address(L.rza_dsp_ptr(c))
        self.dv_bytes = (ctypes.c_uint8 * 32).from_address(L.rza_dsp_bytes_ptr(c))
        for k in range(24):
            self.dv_arr[k] = 0
        self.dv_arr[DV_PD], self.dv_arr[DV_CH] = -1, -1
        L.rza_dsp_buf_set(c, 0, b"", 0)
        L.rza_dsp_buf_set(c, 1, b"", 0)
        self.__dict__.pop("_dl_cache", None)
        self._dsp = None
        self.dsp_check = os.environ.get("IC705_C_DSP_CHECK") == "1"
        self.dsp_n = self.dsp_bad = 0
        self.dsp_log: list = []
        p = bus.__dict__.get("dspver")
        if p is None:
            return
        old = getattr(self, "_old_cbus", None)
        if isinstance(p, CDsp):                          # from an earlier attach: back to Python first
            if old is not None and getattr(old, "_dsp", None) is p:
                d = dict(p.__dict__)
                for name in DSP_FIELDS:
                    d[name] = dsp_get(old, name)
            else:
                d = dict(p.__dict__)
            p.__dict__.clear()
            p.__dict__.update(d)
            p.__class__ = DspVersionPeer
        d = p.__dict__
        chans = [j for j, r in enumerate(bus.rspi)
                 if getattr(r.__dict__.get("peer"), "__self__", None) is p
                 and getattr(r.__dict__.get("peer"), "__name__", None) == "byte"]
        vers = p.VERSIONS or {}
        ok_vers = isinstance(vers, dict) and all(
            isinstance(k, tuple) and len(k) == 2 and k[0] in (0, 1, 2) and k[1] in (0, 1)
            and isinstance(v, bytes) and len(v) >= 4 for k, v in vers.items())
        if (os.environ.get("IC705_C_DSP", "1") == "0" or type(p) is not DspVersionPeer
                or not getattr(self, "_fifo_on", True) or len(chans) != 1 or d.get("bus") is not bus
                or getattr(p, "poll_reply", None) is not None or not ok_vers
                or any(name not in d for name in DSP_FIELDS)
                or not isinstance(d["frame"], list) or len(d["frame"]) > 3
                or not isinstance(d["out"], list) or len(d["out"]) > 4
                or not isinstance(d["pending"], list) or any(not isinstance(x, bytes) or len(x) != 4 for x in d["pending"])
                or not isinstance(d["log"], list) or any(not isinstance(x, bytes) or len(x) != 4 for x in d["log"])
                or type(d["booting"]) is not bool or type(d["ready_at"]) is not int
                or not isinstance(p.DIGITS, int) or not isinstance(p.REPLY_DELAY, int) or not isinstance(p.TINT, int)):
            return
        a = self.dv_arr
        a[DV_DELAY], a[DV_DIGITS], a[DV_TINT] = p.REPLY_DELAY, p.DIGITS, p.TINT
        self._dsp_versions(vers)
        for name in DSP_FIELDS:
            dsp_set(self, name, d[name])
        p.__class__ = CDsp
        self._dsp = p
        # rspi.peer stays the bound DspVersionPeer.byte (it pickles as before); with the check the RSPI
        # calls Python (_peer), which sends that peer's bytes to _dsp_checked
        a[DV_CH] = -1 if self.dsp_check else chans[0]
        a[DV_ON] = 1
        self._port_masks()                               # P7_6 kept in C

    def _dsp_versions(self, versions: dict) -> None:
        by, mask = self.dv_bytes, 0
        for (comp, half), v in versions.items():
            k = comp * 2 + half
            for i in range(4):
                by[8 + 4 * k + i] = v[i]
            mask |= 1 << k
        self.dv_arr[DV_VMASK] = mask

    def _attach_hs(self, bus) -> None:
        """C-2.13 stage 2: peers.PanelHandshake (P7_11 / P7_9) moves into C with the panel: low, frames_at,
        _write() (a port 7 write in C calls it without Python unless the port has other Python listeners)
        and update() with its gate's quiet time. IC705_C_HS=0 keeps Python; IC705_C_HS_CHECK=1 runs the
        Python code on a shadow copy at every write and update (hs_stats, hs_log)."""
        import os
        from .peers import PanelHandshake
        CHs = hs_class()
        L, c = self.L, self.c
        self.hs_arr = (ctypes.c_int64 * 16).from_address(L.rza_hs_ptr(c))
        for k in range(16):
            self.hs_arr[k] = 0
        self.hs_arr[HS_PD] = -1
        self._hs = None
        self.hs_check = os.environ.get("IC705_C_HS_CHECK") == "1"
        self.hs_n = self.hs_bad = 0
        self.hs_log: list = []
        h = bus.__dict__.get("panel_hs")
        if h is None:
            return
        old = getattr(self, "_old_cbus", None)
        if isinstance(h, CHs):                           # from an earlier attach: back to Python first
            if old is not None and getattr(old, "_hs", None) is h:
                low, fat = bool(old.hs_arr[HS_LOW]), int(old.hs_arr[HS_FAT])
            else:
                low, fat = h.__dict__.get("low", False), h.__dict__.get("frames_at", 0)
            h.__class__ = PanelHandshake
            h.__dict__["low"], h.__dict__["frames_at"] = low, fat
        d = h.__dict__
        ports = bus.ports
        if (os.environ.get("IC705_C_HS", "1") == "0" or type(h) is not PanelHandshake
                or getattr(self, "_panel", None) is None or d.get("panel") is not self._panel
                or not getattr(self, "_ports_on", False)
                or type(d.get("low")) is not bool or type(d.get("frames_at")) is not int
                or not any(getattr(f, "__self__", None) is h and getattr(f, "__name__", "") == "_write"
                           for f in ports.out_writes)):
            return
        a = self.hs_arr
        a[HS_PORT], a[HS_REQ] = h.PORT, h.REQ
        a[HS_LOW], a[HS_FAT] = int(d["low"]), d["frames_at"]
        h.__class__ = CHs
        self._hs = h
        a[HS_ON] = 1
        self._port_masks()                               # P7_9 kept in C; port 7 writes in C

    def _attach_gpu(self, bus) -> None:
        """C-2.15 stage 1: the bookkeeping of machine.Rgpvg's command FIFO (0xE8104000) moves into C
        (rzabus.c gpu_write, RZA_H_GPU). IC705_C_GPU=0 keeps Python; IC705_C_GPU_CHECK=1 sends every FIFO
        word to Python, which runs the C step and the Python _fifo on a shadow copy and compares (gp_stats,
        gp_log)."""
        import os
        from .machine import Rgpvg
        CGpu = gpu_class()
        L, c = self.L, self.c
        g = bus.__dict__.get("gpu")
        old = getattr(self, "_old_cbus", None)
        # an R-GPVG of an earlier attach (of this CBus or another): back to Python first, before this
        # CBus's C state is cleared
        for cbx in (old, self):
            gx = cbx.__dict__.get("_gp") if cbx is not None else None
            if gx is not None:
                cbx._gp_flush()
                vals = {n_: int(cbx.gp_arr[k]) for n_, k in GP_FIELDS.items()}
                cbx._gp = None
                gx.__class__ = Rgpvg
                for n_, v in vals.items():
                    if n_ in gx.__dict__:
                        gx.__dict__[n_] = bool(v) if n_ == "event" else v
        if isinstance(g, CGpu):                          # (not attached to any CBus we know: its __dict__)
            g.__class__ = Rgpvg
        self.gp_arr = (ctypes.c_int64 * 16).from_address(L.rza_gp_ptr(c))
        for k in range(16):
            self.gp_arr[k] = 0
        L.rza_gp_regs_clear(c)
        self._gp = None
        self.gp_check = os.environ.get("IC705_C_GPU_CHECK") == "1"
        self.gp_n = self.gp_bad = 0
        self.gp_log: list = []
        if g is None:
            return
        d = g.__dict__
        hook = bus.write_hooks.get(GP_FIFO)
        if (os.environ.get("IC705_C_GPU", "1") == "0" or type(g) is not Rgpvg
                or hook is None or hook[0] != 4 or getattr(hook[1], "__self__", None) is not g
                or getattr(hook[1], "__func__", None) is not Rgpvg._fifo
                or any(type(d.get(n_, 0)) is not int for n_ in ("words", "total", "ready_at", "data_left",
                                                                 "reg_next", "delay"))
                or type(d.get("event", False)) is not bool or not isinstance(d.get("regs", {}), dict)):
            return
        a = self.gp_arr
        for n_, k in GP_FIELDS.items():
            a[k] = int(d.get(n_, getattr(Rgpvg, n_, 0)))
        a[GP_DELAY] = d["delay"]
        g.__class__ = CGpu
        self._gp = g
        a[GP_CHECK] = int(self.gp_check)
        a[GP_ON] = 1
        self._gp_ready()

    def _gp_ready(self) -> None:
        """C may take FIFO words only once Rgpvg.log is full and data_left, reg_next, regs are in __dict__."""
        g = self._gp
        d = g.__dict__
        self.gp_arr[GP_LOGFULL] = int(len(d.get("log", ())) >= 4096 and "data_left" in d and "reg_next" in d
                                      and "regs" in d)

    def gp_sync(self) -> None:
        """C-2.15: before a run of the C slice loop, Rgpvg.delay and whether C may take FIFO words (Python code
        outside the bus may have changed them since the last run)."""
        g = self.__dict__.get("_gp")
        if g is not None:
            self.gp_arr[GP_DELAY] = int(g.__dict__["delay"])
            self._gp_ready()

    def _gp_flush(self) -> None:
        """The register writes C took, into Rgpvg.regs (in their order)."""
        a = self.__dict__.get("gp_arr")
        if a is None or not a[GP_PEND]:
            return
        n = ctypes.c_uint32()
        p = self.L.rza_gp_regs(self.c, ctypes.byref(n))
        raw = ctypes.string_at(p, n.value)
        self.L.rza_gp_regs_clear(self.c)
        regs = self._gp.__dict__.setdefault("regs", {})
        for r, v in struct.iter_unpack("<II", raw):
            regs[r] = v

    def _gp_write(self, reg: int, value: int) -> None:
        """A write hook of the R-GPVG window called from C: its pending registers first."""
        self._gp_flush()
        if reg == GP_FIFO and self.gp_check:
            self._gp_checked(value)
        else:
            self.bus.write_hooks[reg][1](value)
        if reg == GP_FIFO and not self.gp_arr[GP_LOGFULL]:
            self._gp_ready()

    def _gp_checked(self, v: int) -> None:
        """IC705_C_GPU_CHECK: the C step, and Rgpvg._fifo on a shadow copy; or Python when C would not take it."""
        from .machine import Rgpvg
        g, L, c = self._gp, self.L, self.c
        before = {n_: getattr(g, n_) for n_ in GP_FIELDS}
        regs0 = dict(g.__dict__.get("regs", {}))
        if not L.rza_gp_fifo(c, v & 0xFFFFFFFF):
            self.bus.write_hooks[GP_FIFO][1](v)
            return
        sh = Rgpvg.__new__(Rgpvg)
        sh.__dict__.update(before, regs=regs0, log=[0] * 4096, delay=g.delay, bus=self.bus)
        Rgpvg._fifo(sh, v)
        self._gp_flush()
        self.gp_n += 1
        diff = [(n_, getattr(g, n_), sh.__dict__[n_]) for n_ in GP_FIELDS if getattr(g, n_) != sh.__dict__[n_]
                or type(getattr(g, n_)) is not type(sh.__dict__[n_])]
        if g.__dict__["regs"] != sh.__dict__["regs"] or list(g.__dict__["regs"]) != list(sh.__dict__["regs"]):
            diff.append(("regs", len(g.__dict__["regs"]), len(sh.__dict__["regs"])))
        if diff:
            self.gp_bad += 1
            if len(self.gp_log) < 20:
                self.gp_log.append((self.bus.ticks, v, diff))

    def gp_stats(self) -> tuple[int, int, int, int]:
        """(FIFO words in C, words to Python, compared, different) of the C R-GPVG."""
        a = self.__dict__.get("gp_arr")
        return ((int(a[GP_RUNS]), int(a[GP_PYN])) if a is not None else (0, 0)) + \
            (self.__dict__.get("gp_n", 0), self.__dict__.get("gp_bad", 0))

    def _hs_checked(self, what: str, args):
        """IC705_C_HS_CHECK: _write() / update() in C, and the Python PanelHandshake code on a shadow copy."""
        from types import SimpleNamespace
        from .peers import PanelHandshake
        h, L, c = self._hs, self.L, self.c
        sh = PanelHandshake.__new__(PanelHandshake)
        sh.__dict__.update(low=h.low, frames_at=h.frames_at,
                           panel=SimpleNamespace(frames_in=range(int(self.pn_arr[PN_NFRAMES]))))
        if what == "write":
            L.rza_hs_write(c, *args)
            PanelHandshake._write(sh, *args)
        else:
            L.rza_hs_update(c)
            PanelHandshake.update(sh)
        self.hs_n += 1
        diff = [(k, getattr(h, k), sh.__dict__[k]) for k in ("low", "frames_at") if getattr(h, k) != sh.__dict__[k]]
        if self.hs_arr[HS_PD] >= 0:
            got = L.rza_port_peek(c, h.PORT) >> h.ACK & 1
            want = self.bus.ports.driven(h.PORT, h.ACK) & (0 if sh.low else 1)
            if got != want:
                diff.append(("P7_9", got, want))
        if diff:
            self.hs_bad += 1
            if len(self.hs_log) < 20:
                self.hs_log.append((self.bus.ticks, what, diff))

    def hs_stats(self) -> tuple[int, int, int, int]:
        """(updates in C, writes in C, compared, different) of the C PanelHandshake."""
        a = getattr(self, "hs_arr", None)
        return ((a[HS_RUNS], a[HS_WRITES]) if a is not None else (0, 0)) + \
            (self.__dict__.get("hs_n", 0), self.__dict__.get("hs_bad", 0))

    def _dsp_checked(self, what: str, byte):
        """IC705_C_DSP_CHECK: byte() / update() in C, and the Python DspVersionPeer code on a shadow copy."""
        from types import SimpleNamespace
        from .peers import DspVersionPeer
        bus, p, L, c = self.bus, self.bus.dspver, self.L, self.c
        sh = DspVersionPeer.__new__(DspVersionPeer)
        for name in DSP_FIELDS:
            sh.__dict__[name] = dsp_get(self, name)
        raised = []
        g = bus.gic
        sh.bus = SimpleNamespace(ticks=bus.ticks, gic=SimpleNamespace(is_enabled=g.is_enabled,
                                                                      raise_irq=lambda n: raised.append(n)))
        t0 = L.rza_gic_trace_count(c)
        if what == "byte":
            r = L.rza_dsp_byte(c, byte)
            rs = sh.byte(3, byte)
            diff = [("ret", r, rs)] if r != rs else []
        else:
            L.rza_dsp_update(c)
            r = None
            sh.update()
            ev = [e for e in g.trace[t0:]] if L.rza_gic_trace_count(c) > t0 else []
            got = [e[2] for e in ev if e[1] == "raise"]
            diff = [("raise", got, raised)] if got != raised else []
        self.dsp_n += 1
        diff += [(k, dsp_get(self, k), sh.__dict__[k]) for k in DSP_FIELDS
                 if k != "log" and dsp_get(self, k) != sh.__dict__[k]]
        if dsp_log(self)[-1:] != sh.__dict__["log"][-1:] or len(dsp_log(self)) != len(sh.__dict__["log"]):
            diff.append(("log", len(dsp_log(self)), len(sh.__dict__["log"])))
        if self.dv_arr[DV_PD] >= 0:
            got = L.rza_port_peek(c, 7) >> 6 & 1
            want = bus.ports.driven(7, 6) & sh.level()
            if got != want:
                diff.append(("P7_6", got, want))
        if diff:
            self.dsp_bad += 1
            if len(self.dsp_log) < 20:
                self.dsp_log.append((bus.ticks, what, diff))
        return r

    def _dsp_route(self) -> None:
        """The RSPI transfer calls the C DSP peer only on the channel whose peer is its byte()."""
        p = getattr(self, "_dsp", None)
        a = getattr(self, "dv_arr", None)
        if p is None or a is None or not a[DV_ON]:
            return
        ch = -1
        if not self.dsp_check:
            for j, r in enumerate(self.bus.rspi):
                f = r.__dict__.get("peer")
                if getattr(f, "__self__", None) is p and getattr(f, "__name__", None) == "byte":
                    ch = j
                    break
        a[DV_CH] = ch

    def dsp_stats(self) -> tuple[int, int, int, int]:
        """(updates run in C, bytes in C, compared, different) of the C DspVersionPeer."""
        a = getattr(self, "dv_arr", None)
        return ((a[DV_RUNS], a[DV_BYTES]) if a is not None else (0, 0)) + \
            (self.__dict__.get("dsp_n", 0), self.__dict__.get("dsp_bad", 0))

    def _panel_checked(self) -> None:
        """IC705_C_PANEL_CHECK: update() in C, and PanelLink.update (Python) on a shadow copy; compared."""
        from types import SimpleNamespace
        from .peers import PanelLink
        bus, p, L, c = self.bus, self.bus.panel, self.L, self.c
        sh = PanelLink.__new__(PanelLink)
        for name in PANEL_FIELDS:
            sh.__dict__[name] = getattr(p, name)
        sh.attn_installed = True
        sh.frames_in = []
        sc = p.scif
        sh.scif = SimpleNamespace(tx=bytes(sc.tx), rx=bytearray(bytes(sc.rx)), base=sc.base)
        sh.bus = SimpleNamespace(ticks=bus.ticks, ports=bus.ports, _get=bus._get)
        n0 = len(p.frames_in)
        L.rza_panel_update(c)
        sh.update()
        self.panel_n += 1
        diff = [(k, getattr(p, k), sh.__dict__[k]) for k in PANEL_FIELDS if getattr(p, k) != sh.__dict__[k]]
        new = panel_frames(self)[n0:]
        if new != sh.frames_in:
            diff.append(("frames_in", new, sh.frames_in))
        if bytes(sc.rx) != bytes(sh.scif.rx):
            diff.append(("rx", bytes(sc.rx), bytes(sh.scif.rx)))
        if self.pn_arr[PN_PD] >= 0:
            n, bit = p.PORT_ATTN
            got = L.rza_port_peek(c, n) >> bit & 1
            want = bus.ports.driven(n, bit) & (0 if sh.attn else 1)
            if got != want:
                diff.append(("P5_4", got, want))
        if diff:
            self.panel_bad += 1
            if len(self.panel_log) < 20:
                self.panel_log.append((bus.ticks, diff))

    def panel_stats(self) -> tuple[int, int, int]:
        """(updates run in C, updates compared, different) of the C PanelLink."""
        a = getattr(self, "pn_arr", None)
        return (a[PN_RUNS] if a is not None else 0), self.__dict__.get("panel_n", 0), \
            self.__dict__.get("panel_bad", 0)

    # --- C-2.3: continuous DMA streams and the SSIF data ------------------------------------
    def _attach_dma(self, bus) -> None:
        """The continuous DMA streams (Dmac.update) and the SSIF transmit frames move into C. Python is
        called for a receive channel with a source (Ssif.rx_bytes), for CHCTRL (Dmac._ctrl) and when it
        reads `streams` / `sinks`. IC705_C_DMA=0 keeps the Python Dmac.update (gated, as in C-2.2).
        IC705_C_DMA_CHECK=1: each update with a frame due is also run by the Python code on a shadow copy
        (tools/rza1h/dmacheck.py) and differences are recorded in self.dma_log."""
        import os
        from .machine import Dmac
        from .ssif import Ssif
        CDmac, CSsif = dma_classes()
        L, c = self.L, self.c
        self._dm_flush()                                  # C-2.15: C's transfers to their Dmac before it leaves C
        self._dm_owner = None
        self._dma_on = False
        self.dma_check = os.environ.get("IC705_C_DMA_CHECK") == "1"
        if not hasattr(self, "dma_log"):
            self.dma_log: list = []
        dmac, ssif = bus.__dict__.get("dmac"), bus.__dict__.get("ssif")
        old = getattr(self, "_old_cbus", None)
        if isinstance(dmac, CDmac) or isinstance(ssif, CSsif):      # from an earlier attach: back to Python
            if old is not None and getattr(old, "_dma_on", False):
                old._dma_pull()
                old._tx_flush()
                old._dm_flush()
            if isinstance(dmac, CDmac):
                dmac.__class__ = Dmac
            if isinstance(ssif, CSsif):
                ssif.__dict__["sources"] = dict(ssif.__dict__["sources"])
                ssif.__class__ = getattr(old, "_ssif_py", None) or Ssif
        if dmac is None or ssif is None or os.environ.get("IC705_C_DMA", "1") == "0":
            return
        L.rza_tx_clear(c)
        src = _NDict(ssif.__dict__.get("sources", {}))
        src._on_change = self._dma_config
        ssif.__dict__["sources"] = src
        # the Python class (the IC-7300's Ssif7300: 16-byte frames, tools/rza1h/board7300.py) and its frame
        # size: C counts a transfer's time in 8-byte frames, so its rate is scaled by FRAME_BYTES / 8
        # (2026-12-19: without it the IC-7300's audio ran at half speed in the C version)
        self._ssif_py = type(ssif)
        self._ssif_fb = int(getattr(type(ssif), "FRAME_BYTES", 8))
        # a subclass of the Python one (Ssif7300) keeps its rx_bytes (16-byte frames) for C's receive callback
        ssif.__class__ = CSsif if self._ssif_py is Ssif else _c_ssif_for(CSsif, self._ssif_py)
        dmac.__class__ = CDmac
        self._dma_keep = DMA_FN(self._dma_cb)
        L.rza_dma_set_callbacks(c, self._dma_keep)
        self._dma_arr = (ctypes.c_int64 * 4)()
        self._dma_on = True
        self._dm_owner = dmac
        self._dma_config()
        self._dma_push()
        self._dm_sync()

    def _dm_sync(self) -> None:
        """C-2.15 stage 2: whether C may do the CHCTRL writes that start or stop a transfer (rzabus.c dmac_fast),
        and whether anything waits in Dmac.pending. IC705_C_DMAC_FAST=0: Python, as before;
        IC705_C_DMAC_FAST_CHECK=1: Python does them and C's prediction is compared (dm_stats, dm_log)."""
        if "dm_fast_check" not in self.__dict__:
            self.dm_fast_check = os.environ.get("IC705_C_DMAC_FAST_CHECK") == "1"
            self.dm_fast_env = os.environ.get("IC705_C_DMAC_FAST", "1") != "0"
            self.dm_n = self.dm_bad = 0
            self.dm_log: list = []
        bus = self.bus
        d = bus.dmac.__dict__ if self._dma_on else {}
        on = (self._dma_on and self.dm_fast_env and not self.dm_fast_check and not self.dma_check
              and self._dmac_mode() == 1 and bus.__dict__.get("mem_read") is not None
              and isinstance(d.get("streams"), dict) and type(d.get("transfers")) is list)
        self._dm_fast_on = int(on)
        self.L.rza_dmac_fast_config(self.c, self._dm_fast_on, int(bool(d.get("pending"))))

    def _dm_pend(self) -> None:
        """After Python changed Dmac.pending: only that flag (cheap; the rest is set by _dm_sync)."""
        self.L.rza_dmac_fast_config(self.c, self.__dict__.get("_dm_fast_on", 0),
                                    int(bool(self.bus.dmac.__dict__.get("pending"))))

    def _dm_flush(self) -> None:
        """The transfers C made, into Dmac.transfers (in their order) of the Dmac that was in C."""
        owner = self.__dict__.get("_dm_owner")
        if owner is None:
            return
        n = ctypes.c_uint32()
        p = self.L.rza_dmac_tr(self.c, ctypes.byref(n))
        if not n.value:
            return
        raw = ctypes.string_at(p, n.value)
        self.L.rza_dmac_tr_clear(self.c)
        tr = owner.__dict__["transfers"]
        i = 0
        while i < len(raw):
            ch, src, dst, k = struct.unpack_from("<BIII", raw, i)
            tr.append((ch, src, dst, raw[i + 13:i + 13 + k]))
            i += 13 + k
        trim = getattr(owner, "_trim", None)                # the record kept short (Dmac._trim)
        if trim is not None:
            trim()

    def _dm_checked(self, n: int, base: int, v: int) -> None:
        """IC705_C_DMAC_FAST_CHECK: Dmac._ctrl as before, compared with what C would have done."""
        from .machine import Dmac
        L, c, bus = self.L, self.c, self.bus
        dmac = bus.dmac
        self.L.rza_dmac_fast_config(c, 0, int(bool(dmac.__dict__.get("pending"))))
        stat, k = ctypes.c_uint32(), ctypes.c_uint32()
        buf = ctypes.create_string_buffer(64)
        would = L.rza_dmac_predict(c, base, v & 0xFFFFFFFF, ctypes.byref(stat), buf, ctypes.byref(k))
        src, dst = bus._get(base, 4), bus._get(base + 4, 4)
        n0 = len(dmac.transfers)
        Dmac._ctrl(dmac, n, base, v)
        if not would:
            return
        self.dm_n += 1
        diff = []
        if bus._get(base + 0x24, 4) != stat.value:
            diff.append(("CHSTAT", bus._get(base + 0x24, 4), stat.value))
        if v & 1:
            tr = dmac.transfers
            want = (n, src, dst, buf.raw[:k.value])
            if len(tr) != n0 + 1 or tr[-1] != want:
                diff.append(("transfer", tr[-1] if len(tr) > n0 else None, want))
        elif len(dmac.transfers) != n0:
            diff.append(("transfers", n0, len(dmac.transfers)))
        if diff:
            self.dm_bad += 1
            if len(self.dm_log) < 20:
                self.dm_log.append((bus.ticks, n, v, diff))

    def dm_stats(self) -> tuple[int, int, int]:
        """(CHCTRL writes C did, compared with Python, different)."""
        return int(self.L.rza_dmac_fastn(self.c)), self.__dict__.get("dm_n", 0), self.__dict__.get("dm_bad", 0)

    def _dma_config(self) -> None:
        d = self.bus.ssif.__dict__
        mask = 0
        for ch, f in d["sources"].items():
            if isinstance(ch, int) and 0 <= ch < 6 and f:
                mask |= 1 << ch
        slots = getattr(self, "_ssif_fb", 8) // 8
        rate = float(d["rate"]) * slots
        self.L.rza_dma_config(self.c, mask, rate, max(0, int(d["sink_limit"])) * slots, int(self.dma_check))

    def _dma_push(self) -> None:
        """`streams` (Python) -> C, in its order."""
        L, c = self.L, self.c
        streams = self.bus.dmac.__dict__.get("streams") or {}
        for n in range(16):
            st = streams.get(n)
            if st is None:
                L.rza_dma_set(c, n, 0, 0, 0, 0)
            else:
                L.rza_dma_set(c, n, 1, st["base"], st["set"], st["due"])
        order = [n for n in streams if isinstance(n, int) and 0 <= n < 16]
        L.rza_dma_set_order(c, (ctypes.c_int32 * 16)(*order), len(order))

    def _dma_pull(self) -> None:
        """C -> `streams`: the same dicts get the new set / due; a stream that ended (REN = 0) is removed."""
        streams = self.bus.dmac.__dict__.get("streams")
        if not streams:
            return
        L, c, a = self.L, self.c, self._dma_arr
        for n in list(streams):
            L.rza_dma_get(c, n, a)
            if not a[0]:
                del streams[n]
                continue
            st = streams[n]
            if st["set"] != a[1]:
                st["set"] = a[1]
            if st["due"] != a[2]:
                st["due"] = a[2]

    def _dma_run(self) -> None:
        """Dmac.update (the plan's entry in the Python path; the C slice loop calls rza_dma_update itself)."""
        if self.dma_check:
            self._dma_checked()
        else:
            self.L.rza_dma_update(self.c)

    def _dma_checked(self) -> None:
        from . import dmacheck as D
        bus, L, c = self.bus, self.L, self.c
        dmac = bus.dmac
        self._dma_pull()
        if not D.due_now(dmac):
            L.rza_dma_update(c)
            return
        ops_ref, w_ref, st_ref = D.shadow(dmac)
        L.rza_dma_log_clear(c)
        L.rza_dma_update(c)
        ops = self._dma_log_ops()
        self._dma_pull()
        self.dma_checker.frames += sum(1 for o in ops_ref if o[0] in ("rx", "tx"))
        d = D.compare(bus, ops_ref, w_ref, st_ref, ops, dmac.__dict__.get("streams"))
        if d:
            self.dma_log.append((bus.ticks, d))

    def _dma_log_ops(self) -> list:
        n = ctypes.c_uint32()
        p = self.L.rza_dma_log(self.c, ctypes.byref(n))
        raw = ctypes.string_at(p, n.value) if n.value else b""
        ops, i = [], 0
        while i < len(raw):
            kind, ch = raw[i], raw[i + 1]
            a, ln = struct.unpack_from("<II", raw, i + 2)
            i += 10
            if kind == 0:
                ops.append(("rx", ch, ln))
            elif kind == 1:
                ops.append(("mem_write", a, raw[i:i + ln]))
                i += ln
            elif kind == 2:
                ops.append(("tx", ch, raw[i:i + ln]))
                i += ln
            else:
                ops.append(("irq", a))
        return ops

    def _dma_cb(self, op: int, ch: int, addr: int, buf, n: int) -> int:
        try:
            bus = self.bus
            if op == 0:                                    # Ssif.rx_bytes with a Python source
                data = bytes(bus.ssif.rx_bytes(ch, n))[:n]
                ctypes.memmove(buf, data, len(data))
                return len(data)
            if op == 1:                                    # RAM through Python (no fast path)
                data = bytes(bus.mem_read(addr, n))[:n]
                ctypes.memmove(buf, data, len(data))
                return len(data)
            if op == 2:
                bus.mem_write(addr, ctypes.string_at(buf, n))
                return 0
            if op == 3:
                bus.mem_read(addr, n)                      # raises the error the Python version raises
            raise RuntimeError(f"DMA: RAM {'read' if op == 3 else 'write'} of {n} bytes at {addr:#x} failed")
        except BaseException as e:           # noqa: BLE001
            self._fail(e)
            return -1

    def _tx_flush(self) -> None:
        """The transmit frames kept in C -> ssif.sinks, as Ssif.tx_bytes would have appended them (the
        sink_limit cut once at the end gives the same list as a cut after every transfer)."""
        if not getattr(self, "_dma_on", False):
            return
        L, c = self.L, self.c
        order, n, tot = (ctypes.c_uint8 * 6)(), (ctypes.c_uint32 * 6)(), (ctypes.c_uint64 * 6)()
        k = L.rza_tx_pending(c, order, n, tot)
        if not k:
            return
        d = self.bus.ssif.__dict__
        sinks, lim = d["sinks"], d["sink_limit"]
        slots = getattr(self, "_ssif_fb", 8) // 8       # 16-byte frames: C keeps both halves, a sink the first
        for ch in list(order[:k]):
            m = n[ch]
            sink = sinks.setdefault(ch, [])
            if m:
                buf = (ctypes.c_uint8 * (8 * m))()
                L.rza_tx_take(c, ch, buf)
                sink.extend([(x >> 8, y >> 8) for x, y in struct.iter_unpack("<ii", bytes(buf))][::slots])
            if len(sink) > lim:
                del sink[:len(sink) - lim]
        L.rza_tx_clear(c)

    # --- gates (C-2.2-5) ---------------------------------------------------------------
    INF = 1 << 62

    def _build_plan(self, bus) -> None:
        """The update() calls of Bus._advance_rest, in its order; some behind a gate."""
        import os
        INF = self.INF
        L = self.L
        L.rza_gate_reset(self.c)
        gate_check = os.environ.get("IC705_C_GATE_CHECK") == "1"
        self.gate_check, self.gate_log, self._gate_names = gate_check, [], []
        puts = [0]
        if gate_check:
            put0 = bus._put

            def counting_put(addr, size, v):
                puts[0] += 1
                return put0(addr, size, v)
            bus._put = counting_put
        self._puts = puts

        def gate(lo, hi, due, name):
            g = L.rza_gate_add(self.c, lo, hi)
            if g < 0:
                raise RuntimeError("too many gates")
            self._gate_names.append(name)
            return g, due

        def quiet_riic(r):
            def f():
                if r._get(r.SR2) & r._get(r.IER):
                    return 0
                return r.ready_at if r.later else INF
            return f

        def quiet_dmac():
            """complete_pending: retried every slice while a receive DMA waits for its bytes."""
            return 0 if bus.dmac.__dict__.get("pending") else INF

        def quiet_dmac_update():
            """update: acts only when the next frame of a continuous stream is due (C-2.2-14);
            a change of the registers is a CPU access of the DMAC window (the gate)."""
            streams = bus.dmac.__dict__.get("streams")
            return min(st["due"] for st in streams.values()) if streams else INF

        def quiet_vdc5():
            v = bus.vdc5
            return 0 if v.status & bus._get(v.INT4, 4) else v.next_frame

        def quiet_gpu():
            g = bus.gpu
            if g.status & bus._get(g.BASE + g.MASK, 4):
                return 0
            c = list(g.lists_due.values())
            if g.words or g.event:
                c.append(g.ready_at)
            return min(c) if c else INF

        def quiet_scif(sc):
            return lambda: 0 if sc.__dict__.get("rx_paced") else INF

        def quiet_dspver():
            return 0 if bus.dspver.pending else INF

        def quiet_panel(p=None):
            """PanelLink.update does nothing until: a CPU access of its SCIF or of port 5 (a window or
            line change), the next periodic report, or the answer to an open window (C-2.2-14)."""
            p = bus.panel if p is None else p
            q = getattr(p, "quiet", None)
            if q is not None:                             # another link model (emu_unicorn/sublink.py): its own
                return q()
            due = p.next_report_at if p.period else INF
            if p.ready_at is None:
                if not bus.ports.driven(*p.PORT_WINDOW) and (bus._get(p.scif.base + 0x08, 2) & 0x10) and not p.window_served:
                    return 0                                  # a window is open: ready_at has to be set
            elif not p.scif.rx:
                due = min(due, p.ready_at)
            if p.scif.tx.find(0xFE, p.seen) >= 0:
                return 0
            return due

        def quiet_panel_hs():
            return 0 if bus.panel_hs.low else INF

        def quiet_sdhi():
            s = bus.sdhi
            if s.pending:
                return s.pending[0]
            i1, i2, m1, m2 = s._get(0x1C), s._get(0x1E), s._get(0x20), s._get(0x22)
            if i1 & ~m1 & 0x001D or i2 & ~m2 & 0x837F:        # an interrupt is asserted: keep looking (C-2.2-14)
                return 0
            return INF

        def quiet_gps():
            return bus.gps.next_at

        def quiet_subcpu():
            p = bus.subcpu.pending
            return p[0][0] if p else INF

        plan = []

        def ungated(fn):
            plan.append((fn, -1, None, len(self._gate_names)))

        def gated(fn, lo, hi, due, name, extra=()):
            g, d = gate(lo, hi, due, name)
            for xlo, xhi in extra:                       # more ranges of the same gate (C-2.2-14)
                if L.rza_gate_extend(self.c, g, xlo, xhi):
                    raise RuntimeError("too many gate ranges")
            plan.append((fn, g, d, g + 1))
        own = getattr(bus, "c_plan", None)
        if own is not None:
            # the quiet times of the chip's own models, for another radio's plan (3-3)
            from types import SimpleNamespace
            self.quiet = SimpleNamespace(INF=INF, riic=quiet_riic, dmac=quiet_dmac, dmac_update=quiet_dmac_update,
                                         vdc5=quiet_vdc5, gpu=quiet_gpu, sdhi=quiet_sdhi, panel=quiet_panel)
            # another radio's wiring (3-1): its update() calls in its _advance_rest order, through the same
            # gated / ungated entries; it returns the mask of gates whose update and quiet time are in C
            self.pre = 0
            if not getattr(self, "_dma_on", False):
                self.dma_check = False         # (with the streams in C, _attach_dma has set it from the environment)
            cmask = own(self, gated, ungated)
        else:
            cmask = self._ic705_plan(bus, gated, ungated, quiet_riic, quiet_dmac, quiet_dmac_update,
                                     quiet_vdc5, quiet_gpu, quiet_dspver, quiet_panel, quiet_panel_hs,
                                     quiet_sdhi, quiet_gps, quiet_subcpu, gate_check)
        self.plan = plan
        L.rza_gate_set_cmask(self.c, cmask)
        self.gen = ctypes.c_int64.from_address(L.rza_gate_gen_ptr(self.c))
        ung = [i for i, e in enumerate(plan) if e[1] < 0]
        self.split2 = None
        if len(ung) == 1:                                 # C-2.2-14: the plan is split at the FIFO update
            k = ung[0]
            self.split = (k, plan[k][3], len(self._gate_names))
            L.rza_gate_set_split(self.c, plan[k][3], int(gate_check))
            L.rza_gate_set_pre(self.c, self.pre)
        elif len(ung) == 2 and getattr(self, "_dma_on", False) and not self.dma_check:
            # C-2.3: and at the DMA streams (C): part 1, FIFO, part 2 (complete_pending), DMA, part 3
            k, k2 = ung
            self.split = (k, plan[k][3], len(self._gate_names))
            self.split2 = (k2, plan[k2][3])
            L.rza_gate_set_split(self.c, plan[k][3], int(gate_check))
            L.rza_gate_set_split2(self.c, plan[k2][3])
            L.rza_gate_set_pre(self.c, self.pre)

    def link_gates(self) -> int:
        """For another radio's plan (tools/rza1h/board.py): the mask of the gates whose panel link and handshake
        run in C, once their gates are named "panel" and "panel_hs"."""
        mask = 0
        if self.gate_check:
            return 0
        if getattr(self, "_panel", None) is not None and not self.panel_check:
            self.pn_arr[PN_GATE] = g = self._gate_names.index("panel")
            mask |= 1 << g
        if getattr(self, "_hs", None) is not None and not self.hs_check:
            self.hs_arr[HS_GATE] = g = self._gate_names.index("panel_hs")
            mask |= 1 << g
        return mask

    def _ic705_plan(self, bus, gated, ungated, quiet_riic, quiet_dmac, quiet_dmac_update, quiet_vdc5, quiet_gpu,
                    quiet_dspver, quiet_panel, quiet_panel_hs, quiet_sdhi, quiet_gps, quiet_subcpu, gate_check) -> int:
        """The IC-705's machine.Bus._advance_rest as gated / ungated entries (before 3-1 the body of _build_plan;
        moved unchanged). Returns the mask of gates whose update and quiet time are in C."""
        L = self.L
        pb = bus.ports.P
        pport = lambda n: tuple((pb + o + 4 * n, pb + o + 4 * n + 4) for o in (0, 0x100, 0x300, 0x800))   # Pn PSRn PMn PMSRn
        self.pre = 0
        if getattr(self, "_panel", None) is not None and self._panel is bus.panel:
            # C-2.9 stage 4: the panel in C (its update and quiet time); without the check the C slice loop
            # runs it itself before part 1 (rza_gate_pre_run)
            sc = bus.panel.scif
            panel_due, cc0 = L.rza_panel_due, self.c
            gated(bus.panel.update, sc.base, sc.base + 0x800, lambda: panel_due(cc0), "panel", pport(5))
            self.pn_arr[PN_GATE] = len(self._gate_names) - 1
            if self.pn_arr[PN_GATE] == 0 and not self.panel_check:
                self.pre = 1
        else:
            # another link model may name more ranges whose CPU access wakes it (emu_unicorn/sublink.py)
            extra = pport(5) + tuple(getattr(bus.panel, "gate_ranges", ()))
            gated(bus.panel.update, bus.scif[3].base, bus.scif[3].base + 0x800, quiet_panel, "panel", extra)
        cmask = 0
        if getattr(self, "_hs", None) is not None and self._hs is bus.panel_hs:
            hs_due, cc3 = L.rza_hs_due, self.c            # C-2.13 stage 2: update and quiet time in C
            gated(bus.panel_hs.update, pb + 4 * 7, pb + 4 * 7 + 4, lambda: hs_due(cc3), "panel_hs", pport(7)[1:2])
            self.hs_arr[HS_GATE] = len(self._gate_names) - 1
            if not gate_check and not self.hs_check:
                cmask |= 1 << int(self.hs_arr[HS_GATE])
        else:
            gated(bus.panel_hs.update, pb + 4 * 7, pb + 4 * 7 + 4, quiet_panel_hs, "panel_hs", pport(7)[1:2])
            # another link model whose update() and quiet time are C of another library (the real sub-CPU,
            # emu_unicorn/sublink.py): c_gate(cb) gives the function and its context, or None
            cg = getattr(bus.panel, "c_gate", None)
            if callable(cg) and bus.panel_hs is bus.panel and not gate_check and self.pre == 0:
                r = cg(self)
                if r is not None:
                    fn, ctx = r
                    for g, arg in ((len(self._gate_names) - 2, 0), (len(self._gate_names) - 1, 1)):
                        L.rza_gate_set_ext(self.c, g, fn, ctx, arg)
                        cmask |= 1 << g
        for r in (bus.riic0, bus.riic1):
            gated(r.update, r.BASE, r.BASE + 0x400, quiet_riic(r), f"riic{r.BASE:#x}")
        fifo_update, cc = L.rza_fifo_update, self.c
        ungated(lambda: fifo_update(cc))                 # scif0..4, rspi0..4 (C-2.2-4)
        pg = bus.dmac.PENDING_GATE                   # C-2.9: touched when a receive starts to wait (Dmac._pending_added)
        gated(bus.dmac.complete_pending, pg, pg + 4, quiet_dmac, "dmac.complete_pending")
        self.dma_check = os.environ.get("IC705_C_DMA_CHECK") == "1"         # C-2.3 (tools/rza1h/dmacheck.py)
        if not hasattr(self, "dma_log"):
            self.dma_log: list = []
        dma_update = bus.dmac.update
        if getattr(self, "_dma_on", False):
            # C-2.3: the streams in C, an ungated entry (the C slice loop calls rza_dma_update itself)
            from types import SimpleNamespace
            self.dma_checker = SimpleNamespace(frames=0)
            if self.dma_check:
                ungated(self._dma_run)
            else:
                dma_c, cc2 = L.rza_dma_update, self.c
                ungated(lambda: dma_c(cc2))
        elif self.dma_check:
            from .dmacheck import RecordingDmacUpdate
            self.dma_checker = RecordingDmacUpdate(bus, self.dma_log)
            dma_update = self.dma_checker.update
            gated(dma_update, 0xE8200000, 0xE8200800, quiet_dmac_update, "dmac.update")
        else:
            gated(dma_update, 0xE8200000, 0xE8200800, quiet_dmac_update, "dmac.update")
        gated(bus.vdc5.update, 0xFCFF7000, 0xFCFF8000, quiet_vdc5, "vdc5")
        gated(bus.gpu.update, 0xE8100000, 0xE8200000, quiet_gpu, "gpu")
        gated(bus.subcpu.update, bus.scif[4].base, bus.scif[4].base + 0x800, quiet_subcpu, "subcpu")
        gated(bus.gps.update, bus.scif[2].base, bus.scif[2].base + 0x800, quiet_gps, "gps")
        if getattr(self, "_dsp", None) is not None and self._dsp is bus.dspver:
            dsp_due, cc1 = L.rza_dsp_due, self.c          # C-2.13 stage 1: update and quiet time in C
            gated(bus.dspver.update, 0xE800E000, 0xE800E800, lambda: dsp_due(cc1), "dspver")
            self.dv_arr[DV_GATE] = len(self._gate_names) - 1
            if not gate_check and not self.dsp_check:
                cmask |= 1 << int(self.dv_arr[DV_GATE])
        else:
            gated(bus.dspver.update, 0xE800E000, 0xE800E800, quiet_dspver, "dspver")
        if "sdhi" in bus.__dict__:
            gated(bus.sdhi.update, bus.sdhi.base, bus.sdhi.base + 0x100, quiet_sdhi, "sdhi")      # C-2.2-14
            self._sdhi_reads(bus, len(self._gate_names) - 1)
        return cmask

    def _sdhi_reads(self, bus, g) -> None:
        """C-2.13 stage 3: Sdhi.update depends on a pending command (its due time) and on the asserted interrupt
        bits (then the gate is due at once). A CPU read of a register without a hook and the reads of SD_INFO1 /
        SD_INFO2 (their hooks return Sdhi.flags) change neither, so they need not wake its gate; the data buffer
        (+0x30, a sized read that takes bytes) still does. Only when the read hooks of the window are exactly
        those. IC705_C_SDHI_READS=0: every read wakes it, as before."""
        import os
        s = bus.sdhi
        lo, hi = s.base, s.base + 0x100
        self.sdhi_reads = False
        if os.environ.get("IC705_C_SDHI_READS", "1") == "0":
            return
        rd = {a: fn for a, (w, fn) in bus.read_hooks.items() if lo <= a < hi}
        srd = {a for a in bus.__dict__.get("sized_read_hooks", {}) if lo <= a < hi}

        def flags_hook(fn, off):
            cells = [getattr(c_, "cell_contents", None) for c_ in (getattr(fn, "__closure__", None) or ())]
            co = getattr(fn, "__code__", None)
            return co is not None and cells == [s] and co.co_names == ("flags",) and off in co.co_consts
        if rd and (set(rd) != {lo + 0x1C, lo + 0x1E} or not all(flags_hook(rd[lo + o], o) for o in (0x1C, 0x1E))) \
                or not srd <= {lo + 0x30}:
            return
        self.L.rza_gate_read_range(self.c, g, lo + 0x30, lo + 0x34)
        self.sdhi_reads = True

    def check_skipped(self, fn, g) -> None:
        """IC705_C_GATE_CHECK: run an update() the gate skipped and record it if it did something."""
        bus = self.bus
        model = fn.__self__
        before = (self._fingerprint(model), self._puts[0], self.L.rza_gic_trace_count(self.c))
        fn()
        after = (self._fingerprint(model), self._puts[0], self.L.rza_gic_trace_count(self.c))
        if before != after:
            self.gate_log.append((self._gate_names[g], bus.ticks))

    @staticmethod
    def _fingerprint(model) -> str:
        parts = []
        items = vars(model)
        if hasattr(model, "fp_state"):                   # C-2.13: a cheap form of a long C log
            items = {**items, **model.fp_state()}
        elif getattr(model, "_fp_compare", False):       # C-2.9 stage 4: the state is in C
            items = {**items, **model.compare_state()}
        for k, v in items.items():
            if k == "bus" or callable(v) or hasattr(v, "update") or hasattr(v, "bus"):
                continue
            if isinstance(v, (list, tuple, dict, bytes, bytearray)) and len(v) > 32:
                # C-2.2-15: a long, growing list (PanelLink.frames_in, transfer logs) was turned into text on
                # every slice, which made long checks quadratic; its length and its last items are enough
                # to see that an update() appended or replaced something
                tail = list(v.items())[-4:] if isinstance(v, dict) else v[-4:]
                parts.append((k, ("#len", len(v), repr(tail))))
            else:
                parts.append((k, repr(v)))
        return repr(parts)

    def _attach_gic(self, bus) -> None:
        """Time and the GIC move into C (bus and bus.gic change class; both pickle as before)."""
        CTicksBus, CGic, COstm, CMtu2, CScif, CRspi, CBuf = classes()
        L = self.L
        self._tk = ctypes.c_int64(bus.ticks)
        L.rza_set_ticks_ptr(self.c, ctypes.byref(self._tk))
        gic = bus.gic
        flags = (ctypes.c_uint8 * 1024)()
        for i in gic.enabled:
            flags[i] |= 1
        for i in gic.pending:
            flags[i] |= 2
        active = (ctypes.c_uint16 * 256)(*gic.active)
        acks = (ctypes.c_uint64 * 1024)()
        for i, a in gic.acks.items():
            acks[i] = a
        L.rza_gic_import(self.c, flags, active, len(gic.active), acks)
        L.rza_gic_trace_clear(self.c)
        for t, ev, i in gic.trace:
            L.rza_gic_trace_add(self.c, t, EV.index(ev), i)
        for k in ("enabled", "pending", "active", "acks", "trace"):
            gic.__dict__.pop(k, None)
        gic.__class__ = CGic
        for i, o in enumerate(bus.ostm):
            st = (ctypes.c_int64 * 3)(int(o.running), o.start, o.periods_signalled)
            L.rza_ostm_import(self.c, i, st)
            o.__class__ = COstm
            o._i = i
        mt = bus.mtu2
        st = (ctypes.c_int64 * 28)()
        st[0] = sum(1 << k for k, ch in enumerate(CMtu2.CHS) if ch in mt.running)
        for k, ch in enumerate(CMtu2.CHS):
            st[1 + k], st[4 + k] = mt.tcnt.get(ch, 0), mt.stamp.get(ch, 0)
        due, pend = mt.__dict__.get("_due"), mt.__dict__.get("_pend")
        if due is not None:
            st[7] = 1
            for k, ch in enumerate(CMtu2.CHS):
                st[8 + k] = due.get(ch, 0)
        if pend is not None:
            st[11], st[12] = 1, len(pend)
            for i, v in enumerate(pend):
                st[13 + i] = v
        st[27] = sum(1 << k for k, ch in enumerate(CMtu2.CHS) if ch in mt.tcnt)      # channels started once
        L.rza_mtu2_import(self.c, st)
        mt.__dict__.pop("_due", None)
        mt.__dict__.pop("_pend", None)
        mt.__class__ = CMtu2
        self._attach_fifo(bus, CScif, CRspi)
        bus._tk = self._tk
        bus.__class__ = ticks_class(type(bus))

    def _attach_fifo(self, bus, CScif, CRspi) -> None:
        """SCIF 0..4 (IC-705) or 0..7 (IC-7300) and RSPI 0..4: their FIFOs and times move into C
        (C-2.2-4; 3-2: 8 SCIF channels, their RXI / TXI from the bus's Scif objects)."""
        from .machine import Rspi
        L, c = self.L, self.c
        # the state first (the models may already be C ones, from an earlier attach)
        states = [(o, o.compare_state() if isinstance(o, (CScif, CRspi)) else
                   {k: o.__dict__.pop(k) for k in ("tx", "rx", "rx_paced", "tx_ready_at", "rx_next_at",
                                                    "ready_at", "idle_poll_ticks", "fill") if k in o.__dict__})
                  for o in list(bus.scif) + list(bus.rspi)]
        ns = len(bus.scif)
        if ns > NSCIF or len(bus.rspi) != NRSPI or any(o.n != i for i, o in enumerate(bus.scif)):
            raise ValueError(f"C FIFOs: SCIF 0..{NSCIF - 1} in order and {NRSPI} RSPI channels")
        rxi = (ctypes.c_uint32 * NSCIF)(*[o.RXI.get(o.n, 0) for o in bus.scif])
        txi = (ctypes.c_uint32 * NSCIF)(*[o.TXI.get(o.n, 0) for o in bus.scif])
        if L.rza_scif_config(c, ns, rxi, txi):
            raise ValueError("rza_scif_config")
        self.nscif = ns
        nscal = (NSCIF + NRSPI) * 8
        self.scal = (ctypes.c_int64 * nscal).from_address(L.rza_scal_ptr(c))
        for i in range(RSPI_BUF + 2 * NRSPI):
            L.rza_buf_clear(c, i)
        for k in range(nscal):
            self.scal[k] = 0

        def put(i, data):
            data = bytes(data)
            if data:
                L.rza_buf_append(c, i, data, len(data))
        for i, (o, d) in enumerate(states[:ns]):
            put(3 * i, d.pop("tx"))
            put(3 * i + 1, d.pop("rx"))
            paced = d.pop("rx_paced", None)
            if paced is not None:
                put(3 * i + 2, paced)
                self.scal[i * 8 + 4] = 1
            if "tx_ready_at" in d:
                self.scal[i * 8], self.scal[i * 8 + 1] = d.pop("tx_ready_at"), 1
            if "rx_next_at" in d:
                self.scal[i * 8 + 2], self.scal[i * 8 + 3] = d.pop("rx_next_at"), 1
            o.__class__ = CScif
        for j, (o, d) in enumerate(states[ns:]):
            k = (NSCIF + j) * 8
            put(RSPI_BUF + 2 * j, d.pop("tx"))
            put(RSPI_BUF + 1 + 2 * j, d.pop("rx"))
            self.scal[k], self.scal[k + 3] = d.pop("ready_at"), d.pop("fill")
            if "idle_poll_ticks" in d:
                self.scal[k + 1], self.scal[k + 2] = d.pop("idle_poll_ticks"), 1
            self.scal[k + 6] = Rspi.MIN_FRAME_TICKS
            self.scal[k + 4] = int(o.__dict__.get("peer") is not None)
            self.scal[k + 5] = int(o.__dict__.get("select_end") is not None)
            o.__class__ = CRspi
        L.rza_fifo_enable(c, 1)

    def _attach_syncrx(self, sy, default: bytes) -> None:
        """4-3: a synchronous receive peer (board7300.SyncRx on its SCIF channel, after _attach_fifo) moves into C:
        its usual receive (the 4 bytes `default`) is done by rzabus.c sync_write; Python answers version requests
        and queued or sourced answers, as before. IC705_C_SYNC=0 keeps it in Python."""
        self._sy = None
        hooks = self.bus.write_hooks
        ha = sy.scif.base + 0x08

        def rehook() -> None:                       # the SCSCR hook calls _scr of the object's class of now
            h = hooks.get(ha)
            if h is not None and getattr(h[1], "__self__", None) is sy and h[1].__name__ == "_scr":
                hooks[ha] = (h[0], sy._scr)
        old = type(sy).__dict__.get("_drain")
        if old is not None:                         # from an earlier attach: what the old C bus did, into Python
            sy._drain()
            sy.__dict__.pop("_cb", None)
            object.__dict__["__class__"].__set__(sy, type(sy).__mro__[1])
            rehook()
        a = (ctypes.c_int64 * 16).from_address(self.L.rza_sync_ptr(self.c))
        for i in range(16):
            a[i] = 0
        self.L.rza_sync_clear(self.c)
        if os.environ.get("IC705_C_SYNC") == "0" or len(default) != 4:
            return
        self.sy_arr = a
        d = sy.__dict__
        a[SY_CH] = sy.scif.n
        a[SY_PREV], a[SY_SEEN] = d["prev"], d["seen"]
        a[SY_DEF] = int.from_bytes(default, "little")
        self.sy_default = bytes(default)
        sy.__class__ = sync_class(type(sy))
        d["_cb"] = self
        rehook()
        sy._need()
        a[SY_ON] = 1
        self._sy = sy
        self._sig = None

    def _attach_phy(self, phy) -> None:
        """The Ethernet PHY (ether.Phy) moves into C: its state and the two hooks of PIR."""
        from .ether import PH_LEN, PH_ON
        st = phy.state()
        self.ph_arr = (ctypes.c_int64 * PH_LEN).from_address(self.L.rza_phy_ptr(self.c))
        self.ph_arr[:] = st
        self.ph_arr[PH_ON] = 1
        phy._cb = self
        self._phy = phy
        self._sig = None

    def _peer(self, ch: int, byte: int) -> int:
        try:
            fn = self.bus.rspi[ch].__dict__["peer"]
            d = self.__dict__.get("_dsp")
            if d is not None and getattr(fn, "__self__", None) is d:     # C-2.13: the C DSP peer (the check)
                return self._dsp_checked("byte", byte) & 0xFF
            r = fn(ch, byte) & 0xFF
            if id(getattr(fn, "__self__", None)) in getattr(self, "_mir_objs", ()):
                self._sync_pd()
            return r
        except BaseException as e:           # noqa: BLE001
            self._fail(e)
            return 0

    def _end(self, ch: int) -> None:
        try:
            self.bus.rspi[ch].__dict__["select_end"](ch)
        except BaseException as e:           # noqa: BLE001
            self._fail(e)

    def _raise(self) -> None:
        e, self.pending_exc = self.pending_exc, None
        raise e


    # --- ports and the bit-banged I2C peer (C-2.2-15) ------------------------------------------------
    def _attach_ports(self, bus) -> None:
        """Ports' pin state and the I2C peer on port 1 move into C; the register hooks of the ports are
        handled in C (port_rows); Python is called only for ports with Python listeners / out_writes
        (writes) or Python pull-downs / wires (reads). IC705_C_PORT_CHECK=1: every port access is also
        done by the Python code on a shadow copy and differences are recorded in self.port_log."""
        import os
        from .peers import I2cBitBangPeer
        CPorts, CI2c = port_classes()
        L, c = self.L, self.c
        ports = bus.__dict__.get("ports")
        if ports is None:
            self._ports_on = False
            return
        self.p_arr = [(ctypes.c_uint16 * 12).from_address(L.rza_port_ptr(c, k)) for k in range(3)]
        self.i2c_arr = (ctypes.c_int64 * 16).from_address(L.rza_i2c_ptr(c))
        st = ports.compare_state() if isinstance(ports, CPorts) else \
            {k: ports.__dict__.pop(k) for k in ("inputs", "out", "pm")}
        for k, name in enumerate(("inputs", "out", "pm")):
            for n in range(12):
                self.p_arr[k][n] = st[name][n] & 0xFFFF
        for n in range(16):
            self.i2c_arr[n] = 0
        ports.__class__ = CPorts
        for k, t in (("pull_downs", _NDict), ("listeners", _NList), ("out_writes", _NList)):
            v = t(ports.__dict__[k])
            v._on_change = self._port_masks
            ports.__dict__[k] = v
        i2c = bus.__dict__.get("i2c1")
        self._i2c = None
        if isinstance(i2c, I2cBitBangPeer) and i2c.ports is ports:
            vals = i2c.compare_state() if isinstance(i2c, CI2c) else \
                {k: i2c.__dict__.pop(k) for k in I2C_FIELDS}
            a = self.i2c_arr
            a[1], a[2], a[3] = i2c.port, i2c.scl_bit, i2c.sda_bit
            for k in I2C_FIELDS:
                v = vals[k]
                a[I2C_INDEX[k]] = I2C_PHASES.index(v) if k in ("phase", "next_phase") else v
            self.i2c_orig = {"phase": vals["phase"], "next_phase": vals["next_phase"]}
            i2c.__class__ = CI2c
            a[0] = 1
            self._i2c = i2c
        self._port_keep = (PORT_FN(self._port_cb), I2C_FN(self._i2c_cb))
        L.rza_port_set_callbacks(c, *self._port_keep)
        self.port_check = os.environ.get("IC705_C_PORT_CHECK") == "1"
        self.port_log: list = []
        self._i2c_rec: list = []
        if self.port_check:
            self._shadow = {"out": list(self.p_arr[1]), "pm": list(self.p_arr[2]),
                            "i2c": {k: getattr(self._i2c, k) for k in I2C_FIELDS} if self._i2c else None}
        if self._i2c is not None:                         # the target's data bytes in lumps (rzabus.c, i2c_call)
            on = not self.port_check
            self._i2c_lump = [(ctypes.c_uint8 * 256).from_address(L.rza_i2c_lumps(c, k, on)) for k in (0, 1)]
            self._i2c.targets.before = self.i2c_flush if on else None
        self._ports_on = True
        self._port_masks()

    def i2c_flush(self) -> None:
        """The data bytes the C I2C peer still holds go to the Python target."""
        self.L.rza_i2c_flush(self.c)

    def _port_masks(self) -> None:
        if not getattr(self, "_ports_on", False):
            return
        p, i2c = self.bus.ports, self._i2c
        allp = (1 << 12) - 1
        py = 0
        for fn in list(p.out_writes) + list(p.listeners):
            o = getattr(fn, "__self__", None)
            if i2c is not None and o is i2c and getattr(fn, "__name__", "") == "_changed":
                continue                                   # the C I2C peer
            if o is not None and o is getattr(self, "_hs", None) and getattr(fn, "__name__", "") == "_write" \
                    and not self.hs_check:
                continue                                   # C-2.13: the C PanelHandshake (port_write calls it)
            lp = getattr(o, "listen_ports", None)
            ports = lp() if callable(lp) else None
            if ports is None:
                py = allp
                break
            for n in ports:
                py |= 1 << n
        pd = 0
        mir = []
        for (n, bit), fn in p.pull_downs.items():
            if i2c is not None and (n, bit) == (i2c.port, i2c.sda_bit) and \
                    any(getattr(cl, "cell_contents", None) is i2c for cl in (getattr(fn, "__closure__", None) or ())):
                continue                                   # the C I2C peer's SDA
            kind = self._mirror_kind(fn)
            if kind is not None and len(mir) < 16:
                mir.append((n, bit, kind, fn))
            else:
                pd |= 1 << n
        mport = {m[0] for m in mir}
        self._mir = [m for m in mir if not pd >> m[0] & 1]       # a port with any other Python pull-down: all in Python
        self._mir_objs = {id(m[2][1]) for m in self._mir}
        pi = [i for i, m in enumerate(self._mir) if m[2][0] == "panel"]
        self.L.rza_panel_set_pd(self.c, pi[0] if pi else -1)      # C-2.9 stage 4: C keeps P5_4 with attn
        di = [i for i, m in enumerate(self._mir) if m[2][0] == "dsp" and m[2][1] is getattr(self, "_dsp", None)]
        self.L.rza_dsp_set_pd(self.c, di[0] if di else -1)        # C-2.13: C keeps P7_6
        hi = [i for i, m in enumerate(self._mir) if m[2][0] == "hs" and m[2][1] is getattr(self, "_hs", None)]
        self.L.rza_hs_set_pd(self.c, hi[0] if hi else -1)          # C-2.13: C keeps P7_9
        self._mir_ports = set()
        for m in self._mir:
            lp = getattr(m[2][1], "listen_ports", None)
            if callable(lp):
                self._mir_ports |= lp()
        self._pd_last = None
        self._sync_pd()
        for (n, bit) in p.wires:
            pd |= 1 << n
        self.L.rza_port_config(self.c, py, pd, int(self.port_check))

    @staticmethod
    def _mirror_kind(fn):
        """Pull-downs whose value C can keep (C-2.2-15): DspVersionPeer.level (P7_6; booting, pending,
        ready_at and the time) and PanelHandshake's ACK (P7_9; `low`). Their state changes only in their own
        code (RSPI byte, update, out_writes), after which _sync_pd() copies it to C."""
        from .peers import DspVersionPeer, PanelHandshake, PanelLink
        o = getattr(fn, "__self__", None)
        if o is not None and callable(getattr(o, "c_pull_down", None)):
            # another model's pin whose level changes only in its own update() (emu_unicorn/sublink.py,
            # the real sub-CPU): C keeps the level o.c_pull_down(fn) gave after the last update
            return ("level", o)
        if getattr(fn, "__func__", None) is DspVersionPeer.level:
            return ("dsp", fn.__self__)
        if getattr(fn, "__func__", None) is PanelLink.attn_level and getattr(fn.__self__, "_fp_compare", False):
            return ("panel", fn.__self__)               # C-2.9 stage 4: attn is in C, which keeps the level
        for cl in (getattr(fn, "__closure__", None) or ()):
            o = getattr(cl, "cell_contents", None)
            if isinstance(o, PanelHandshake) and fn.__code__.co_names == ("low",):
                return ("hs", o)
        return None

    def _sync_pd(self) -> None:
        """Copy the state of the mirrored pull-downs to C (after Python code that may change it)."""
        mir = getattr(self, "_mir", None)
        if mir is None:
            return
        L, c, INF = self.L, self.c, 1 << 62
        vals = []
        cd, ch = getattr(self, "_dsp", None), getattr(self, "_hs", None)
        for n, bit, (kind, o), fn in mir:
            if (kind == "dsp" and o is cd) or (kind == "hs" and o is ch):
                vals.append(None)                         # C-2.13: kept in C (rza_dsp_set_pd / rza_hs_set_pd)
            elif kind == "dsp":
                vals.append((o.booting, bool(o.pending), o.ready_at))
            elif kind == "panel":
                vals.append(o.attn)
            elif kind == "level":
                vals.append(o.c_pull_down(fn))
            else:
                vals.append(o.low)
        if vals == getattr(self, "_pd_last", None):
            return
        self._pd_last = vals
        for i, (n, bit, (kind, o), fn) in enumerate(mir):
            if kind == "dsp" and o is cd:
                L.rza_dsp_set_pd(c, i)
                continue
            if kind == "hs" and o is ch:
                L.rza_hs_set_pd(c, i)
                continue
            if kind == "dsp":
                if o.booting:
                    vb, va, at = 1, 1, INF
                elif not o.pending:
                    vb, va, at = 0, 0, INF
                else:
                    vb, va, at = 0, 1, o.ready_at
            elif kind == "panel":
                v = 0 if o.attn else 1
                vb, va, at = v, v, INF
            elif kind == "level":
                v = vals[i]
                vb, va, at = v, v, INF
            else:
                v = 0 if o.low else 1
                vb, va, at = v, v, INF
            L.rza_port_set_pd(c, i, n, bit, vb, va, at)
        L.rza_port_set_npd(c, len(mir))

    def _port_cb(self, kind: int, n: int, mask: int, value: int) -> int:
        try:
            p = self.bus.ports
            if kind == 4:
                return p.level(n) & 0xFFFF
            if kind < 4:
                if kind < 2:
                    hs = self.__dict__.get("_hs")
                    for fn in p.out_writes:
                        if hs is not None and getattr(fn, "__self__", None) is hs and self.hs_check:
                            self._hs_checked("write", (n, mask, value))     # C-2.13: the C PanelHandshake
                        else:
                            fn(n, mask, value)
                p._changed(n)
                if n in self._mir_ports:
                    self._sync_pd()
                return 0
            self._port_check(kind - 16, n, mask, value)
            return 0
        except BaseException as e:           # noqa: BLE001
            self._fail(e)
            return 0

    def _i2c_cb(self, op: int, byte: int) -> int:
        try:
            t = self._i2c.targets
            if op == 0:
                r = 1 if t._start(byte) else 0
            elif op == 1:
                r = 1 if t._write(byte) else 0
            elif op == 2:
                r = t._read()
            elif op == 4:
                data = t.peek(byte)
                ctypes.memmove(self._i2c_lump[0], data, len(data))
                r = len(data)
            elif op == 5:
                t.write_lump(bytes(self._i2c_lump[1][:byte]))
                r = 0
            elif op == 6:
                t.read_lump(byte)
                r = 0
            else:
                t._end()
                r = 0
            if self.port_check:
                self._i2c_rec.append((op, byte, r))
            return r
        except BaseException as e:           # noqa: BLE001
            self._fail(e)
            return 0

    def _port_check(self, kind: int, n: int, mask: int, value: int) -> None:
        """IC705_C_PORT_CHECK: the Python code of Ports / I2cBitBangPeer on a shadow copy."""
        from .peers import I2cBitBangPeer
        sh, p = self._shadow, self.bus.ports
        rec, self._i2c_rec = self._i2c_rec, []
        if kind == 4:                                      # a read: value = C's result in `mask`
            v = p.inputs[n]
            for (port, bit), (oport, obit) in p.wires.items():
                if port == n:
                    v = (v & ~(1 << bit)) | (((sh["out"][oport] >> obit) & 1) << bit)
            for (port, bit), fn in p.pull_downs.items():
                if port == n:
                    d = 1 if (sh["pm"][n] >> bit) & 1 else (sh["out"][n] >> bit) & 1
                    if not fn():
                        d = 0
                    v = (v & ~(1 << bit)) | (d << bit)
            if (v & 0xFFFF) != mask:
                self.port_log.append(("PPR", n, mask, v))
            return
        if kind == 0:
            sh["out"][n] = value & 0xFFFF
        elif kind == 1:
            sh["out"][n] = (sh["out"][n] & ~mask) | (value & mask)
        elif kind == 2:
            sh["pm"][n] = value & 0xFFFF
        else:
            sh["pm"][n] = (sh["pm"][n] & ~mask) | (value & mask)
        i2c = self._i2c
        if i2c is not None and sh["i2c"] is not None and n == i2c.port:
            class _P:
                def driven(_, m, bit):
                    return 1 if (sh["pm"][m] >> bit) & 1 else (sh["out"][m] >> bit) & 1

            class _T:
                def _next(_, op, byte=None):
                    if not rec:
                        self.port_log.append(("I2C call missing", op, byte))
                        return 0
                    o, b, r = rec.pop(0)
                    if o != op or (byte is not None and b != byte):
                        self.port_log.append(("I2C call", (o, b), (op, byte)))
                    return r

                def start(_, b):
                    return _._next(0, b)

                def write(_, b):
                    return _._next(1, b)

                def read(_):
                    return _._next(2)

                def end(_):
                    _._next(3)
            s = I2cBitBangPeer.__new__(I2cBitBangPeer)
            s.__dict__.update(sh["i2c"])
            s.__dict__.update(ports=_P(), port=i2c.port, scl_bit=i2c.scl_bit, sda_bit=i2c.sda_bit, targets=_T())
            I2cBitBangPeer._changed(s, n)
            sh["i2c"] = {k: s.__dict__[k] for k in I2C_FIELDS}
            got = {k: getattr(i2c, k) for k in I2C_FIELDS}
            if got != sh["i2c"]:
                self.port_log.append(("I2C state", n, got, dict(sh["i2c"])))
                sh["i2c"] = got
        if list(self.p_arr[1]) != sh["out"] or list(self.p_arr[2]) != sh["pm"]:
            self.port_log.append(("out/pm", n, kind, list(self.p_arr[1]), list(sh["out"])))
            sh["out"], sh["pm"] = list(self.p_arr[1]), list(self.p_arr[2])

    # --- hooks -------------------------------------------------------------
    def hooks_signature(self) -> tuple:
        b = self.bus
        return (len(b.read_hooks), len(b.write_hooks),
                len(b.__dict__.get("sized_read_hooks", ())), len(b.__dict__.get("sized_write_hooks", ())))

    def _dmac_mode(self) -> int:
        """C-2.9: DMAC CHCTRL in C (rzabus.c, RZA_H_DMAC): 0 no (IC705_C_DMAC=0, or the Dmac is not the
        machine's), 1 yes, 2 check (IC705_C_DMAC_CHECK=1: Python does every access, C compares)."""
        import os
        from .machine import Dmac
        if os.environ.get("IC705_C_DMAC") == "0":
            return 0
        d = self.bus.__dict__.get("dmac")
        if d is None or not isinstance(d, Dmac) or type(d)._ctrl not in (Dmac._ctrl, dma_classes()[0]._ctrl):
            return 0
        return 2 if os.environ.get("IC705_C_DMAC_CHECK") == "1" else 1

    def _adc_mode(self) -> int:
        """C-2.9: ADCSR in C (RZA_H_ADC): 0 no (IC705_C_ADC=0, or not the machine's Adc), 1 yes, 2 check
        (IC705_C_ADC_CHECK=1: Python converts, C compares)."""
        import os
        from .machine import Adc
        if os.environ.get("IC705_C_ADC") == "0":
            return 0
        a = self.bus.__dict__.get("adc")
        if a is None or type(a)._csr is not Adc._csr or type(a) is not Adc:
            return 0
        return 2 if os.environ.get("IC705_C_ADC_CHECK") == "1" else 1

    def adc_sync(self, allowed: bool) -> None:
        """C-2.9: the Adc's channel values to C, before a run of the C slice loop. `allowed` is False when
        Python code outside the bus may run during it (then Python converts, as before)."""
        mode = self._adc_mode()
        a = self.bus.__dict__.get("adc")
        v = list(a.values) + [0] * 8 if a is not None else [0] * 8
        self.L.rza_adc_config(self.c, int(bool(mode) and allowed), int(mode == 2),
                              (ctypes.c_uint16 * 8)(*[int(x) & 0xFFFF for x in v[:8]]))

    def adc_stats(self) -> tuple[int, int]:
        """C-2.9 check: conversions compared, and how many differed."""
        out = (ctypes.c_uint64 * 2)()
        self.L.rza_adc_stats(self.c, out)
        return out[0], out[1]

    def dmac_stats(self) -> tuple[int, int]:
        """C-2.9 check: CHCTRL accesses compared, and how many differed."""
        out = (ctypes.c_uint64 * 2)()
        self.L.rza_dmac_stats(self.c, out)
        return out[0], out[1]

    def refresh_hooks(self) -> None:
        """(Re)build the C hook tables if hooks were added since the last call."""
        self._port_masks()
        sig = self.hooks_signature()
        if sig == self._sig:
            return
        b = self.bus
        grows, trows = gic_rows(), {**timer_rows(), **fifo_rows(getattr(self, "nscif", 5))}
        if getattr(self, "_ports_on", False):
            trows.update(port_rows())               # C-2.2-15
        dm = self._dmac_mode()
        if dm:
            trows.update(dmac_rows())               # C-2.9
        if self._adc_mode():
            trows[("W", 0xE8005860)] = (2, 8, 0)    # C-2.9: ADCSR (adc_sync gives the values)
        if self.__dict__.get("_gp") is not None:
            trows[("W", GP_FIFO)] = (4, 9, 0)       # C-2.15: the R-GPVG command FIFO
        sy = self.__dict__.get("_sy")
        if sy is not None:
            a = sy.scif.base + 0x08                   # 4-3: SCSCR of the synchronous receive channel
            h = b.write_hooks.get(a)
            if h is not None and getattr(h[1], "__self__", None) is sy and getattr(h[1], "__name__", "") == "_scr":
                trows[("W", a)] = (2, 10, 0)
        if self.__dict__.get("_phy") is not None:
            from .ether import PIR
            trows[("R", PIR)] = trows[("W", PIR)] = (4, 11, 0)        # the PHY by hand (ether.Phy)
        self.L.rza_dmac_config(self.c, int(dm == 2))

        def rows(hooks, kind):
            out = []
            for a, (w, _) in hooks.items():
                arg = grows.get((kind, a))
                t = trows.get((kind, a))
                if arg is not None and w == 4:
                    out.append((a, w, 1, arg))
                elif t is not None and t[0] == w:
                    out.append((a, w, t[1], t[2]))
                else:
                    out.append((a, w, 0, 0))
            return sorted(out)
        rd, wr = rows(b.read_hooks, "R"), rows(b.write_hooks, "W")
        srd = sorted(b.__dict__.get("sized_read_hooks", {}))
        swr = sorted(b.__dict__.get("sized_write_hooks", {}))
        ard = (HookRow * max(len(rd), 1))(*[HookRow(*r) for r in rd])
        awr = (HookRow * max(len(wr), 1))(*[HookRow(*r) for r in wr])
        asr = (ctypes.c_uint32 * max(len(srd), 1))(*srd)
        asw = (ctypes.c_uint32 * max(len(swr), 1))(*swr)
        if self.L.rza_set_hooks(self.c, ard, len(rd), awr, len(wr), asr, len(srd), asw, len(swr)):
            raise MemoryError("rza_set_hooks")
        self._sig = sig

    # --- state back to the Python structures --------------------------------
    def sync_logs(self) -> None:
        """Bus.log (the first log_limit accesses) and Bus.seen (counts), as the Python Bus keeps them.
        C-2.12: the slice loop only marks them stale (logs_dirty); reading bus.log or bus.seen syncs
        (CTicksBus), as do the pickle and compare."""
        from .machine import Access
        self.logs_dirty = False
        b = self.bus
        log, seen = b.__dict__["log"], b.__dict__["seen"]
        n = self.L.rza_log_count(self.c)
        if n > self._log_synced:
            ents = self.L.rza_log_ptr(self.c)
            for i in range(self._log_synced, n):
                e = ents[i]
                log.append(Access(0, "W" if e.kind else "R", e.addr, e.size, e.value))
            self._log_synced = n
        k = self.L.rza_seen_count(self.c)
        key = (ctypes.c_uint64 * max(k, 1))()
        cnt = (ctypes.c_uint64 * max(k, 1))()
        k = self.L.rza_seen_export(self.c, key, cnt, k)
        items = sorted((("W" if (key[i] >> 4) & 1 else "R", key[i] >> 8, key[i] & 15), cnt[i])
                       for i in range(k))
        seen.clear()
        seen.update(dict(items))                 # address order, so that a pickle does not depend on the hash order

    def export_regs(self) -> dict[int, int]:
        """Every register byte that is not 0, in address order (window bytes and the bytes outside)."""
        out = dict(self.bus.regs)
        for base, size, mv in self.windows:
            zero = bytes(4096)
            for p in range(0, size, 4096):
                page = mv[p:p + 4096]
                if page == zero:
                    continue
                for i, v in enumerate(page):
                    if v:
                        out[base + p + i] = v
        return {a: v for a, v in sorted(out.items()) if v}


if __name__ == "__main__":
    build()
