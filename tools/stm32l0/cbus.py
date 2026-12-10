"""The STM32L051 peripheral models in C (tools/stm32l0/c/stm32l0.c), seen from Python as
tools/stm32l0/bus.py's Bus (standard library only; notes/sub-cpu-in-tools.md 3.8).

The C models are the same code as the Python classes, line by line; the Python classes stay the
reference (IC705_SUB_C=0 uses them, tests/test_stm32l0.py runs both on the same accesses). Here:

- `declare(L)`: the ctypes signatures of the l0_* functions of a library that has them (the sub-CPU
  emulator's subfast.dll, or the stand-alone stm32l0.dll of `standalone()` for the tests);
- `CBus(L)`: a view with the attributes and methods of Bus that the tools use (gpio[...].set_input,
  adc.values, spi1.exchange, nvic, cycles, ...), reading and writing the C state;
- `CBus.to_py()` / `CBus.load_py(bus)`: the whole state as a Python Bus and back. Snapshots keep the
  Python Bus (emu_unicorn/subcpu.py), so they load with either form.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

from . import bus as B

CDIR = Path(__file__).resolve().parent / "c"
SOURCE = CDIR / "stm32l0.c"
HEADER = CDIR / "stm32l0.h"
DLL = CDIR / "stm32l0.dll"

G_N, D_N, T_N = 11, 6, 3                     # stm32l0.h: words per GPIO port, DMA channel, timer
G_FIELDS = ("moder", "otyper", "ospeedr", "pupdr", "odr", "afr_l", "afr_h")
D_FIELDS = ("ccr", "cndtr", "cpar", "cmar", "n0", "done")
PORTS = "ABCDH"
GPIO_BASE = {p: 0x50000000 + 0x400 * i for i, p in enumerate("ABCD")} | {"H": 0x50001C00}
TIM_BASES = (0x40000000, 0x40001000, 0x40010800, 0x40011400)
P_RCC, P_FLASH, P_PWR, P_SYSCFG, P_ADC, P_TIM, P_USART = 0, 1, 2, 3, 4, 5, 9
PAGE_WORDS = 264                             # l0_page: 256 values + 8 words of "is set" bits
TABLE = 256


MEM_FN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)


def declare(L):
    """Set the ctypes signatures of the l0_* functions of L; returns L."""
    vp, i64, u32, u64, ci = ctypes.c_void_p, ctypes.c_int64, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_int
    sig = {
        "l0_layout": ([], ctypes.c_char_p), "l0_new": ([], vp), "l0_free": ([vp], None),
        "l0_scalars": ([vp], vp), "l0_pages": ([vp], vp), "l0_adc_values": ([vp], vp),
        "l0_table": ([vp, ci], vp), "l0_usart": ([vp, u32], vp),
        "l0_set_mem": ([vp, vp, vp, vp, vp], None),
        "l0_read": ([vp, u32, u32], u64), "l0_write": ([vp, u32, u32, u64], None),
        "l0_advance": ([vp, i64], None), "l0_next_event": ([vp], i64),
        "l0_idr": ([vp, ci], u32), "l0_set_input": ([vp, ci, ci, ci], None),
        "l0_spi_exchange": ([vp, ci], ci), "l0_spi_dma_ch": ([vp, ci], ci), "l0_dma_active": ([vp, ci], ci),
        "l0_sub_ready_to_send": ([vp], ci),
        "l0_next_exception": ([vp], ci), "l0_exception_priority": ([vp, ci], i64),
        "l0_taken": ([vp, ci], None), "l0_returned": ([vp, ci], None), "l0_set_line": ([vp, ci, ci], None),
    }
    for name, (args, res) in sig.items():
        f = getattr(L, name)
        f.argtypes, f.restype = args, res
    return L


def layout(L) -> dict[str, int]:
    """name -> index in the int64 array (stm32l0.h L0_FIELDS, as the library was built)."""
    out, i = {}, 0
    for item in L.l0_layout().decode().split(";"):
        if item:
            name, k = item.split("=")
            out[name] = i
            i += int(k)
    out["NS"] = i
    return out


def build_standalone() -> Path:
    """The C models alone as a DLL (no CPU), for tests/test_stm32l0.py; built with zig as the other C."""
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-shared", "-target", "x86_64-windows-gnu",
           str(SOURCE), "-o", str(DLL)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    return DLL


_standalone = None


def standalone():
    global _standalone
    if _standalone is None:
        if not DLL.exists() or DLL.stat().st_mtime < max(SOURCE.stat().st_mtime, HEADER.stat().st_mtime):
            build_standalone()
        _standalone = declare(ctypes.CDLL(str(DLL)))
    return _standalone


# ---- views ------------------------------------------------------------------------------------
def _scalar(name, kind=int):
    def get(self):
        v = self._s[self._ix[name]]
        return bool(v) if kind is bool else v

    def set_(self, v):
        self._s[self._ix[name]] = int(v)
    return property(get, set_)


class _RegsView:
    """Regs.r of a register page in C (value and "is set" bit per word)."""
    __slots__ = ("_a",)

    def __init__(self, arr):
        self._a = arr

    def _has(self, off):
        w = (off >> 2) & 0xFF
        return bool(self._a[256 + (w >> 5)] >> (w & 31) & 1)

    def get(self, off, default=None):
        return self._a[(off >> 2) & 0xFF] if self._has(off) else default

    def __getitem__(self, off):
        if not self._has(off):
            raise KeyError(off)
        return self._a[(off >> 2) & 0xFF]

    def __setitem__(self, off, v):
        w = (off >> 2) & 0xFF
        self._a[w] = v & 0xFFFFFFFF
        self._a[256 + (w >> 5)] |= 1 << (w & 31)

    def __contains__(self, off):
        return self._has(off)

    def keys(self):
        return [4 * w for w in range(256) if self._a[256 + (w >> 5)] >> (w & 31) & 1]

    __iter__ = lambda self: iter(self.keys())

    def items(self):
        return [(k, self._a[k >> 2]) for k in self.keys()]

    def __len__(self):
        return len(self.keys())

    def clear(self):
        for i in range(PAGE_WORDS):
            self._a[i] = 0


class _Dev:
    """A device of the C bus: read / write through l0_read / l0_write at its base (as Bus.read / write
    of a word) and its plain registers `r` when it has a page."""

    def __init__(self, cb, base, page=None):
        self._cb, self._s, self._ix, self.base = cb, cb._s, cb._ix, base
        if page is not None:
            self.r = _RegsView(cb._page(page))

    def read(self, off: int) -> int:
        return self._cb.L.l0_read(self._cb.p, self.base + off, 4)

    def write(self, off: int, v: int) -> None:
        self._cb.L.l0_write(self._cb.p, self.base + off, 4, v)


class CRcc(_Dev):
    clock_hz = B.Rcc.clock_hz


class CSyscfg(_Dev):
    exti_port = B.Syscfg.exti_port


class CUsart(_Dev):
    @property
    def out(self) -> bytearray:
        cb = self._cb
        n = cb._s[cb._ix["USART_N"]]
        return bytearray(ctypes.string_at(cb.L.l0_usart(cb.p, n), n)) if n else bytearray()


class _ExtView:
    """Gpio.ext of a port in C: pin -> level, or None."""
    __slots__ = ("_g", "_i")

    def __init__(self, g):
        self._g, self._i = g, g._i0

    def _w(self, k):
        return self._g._s[self._i + k]

    def get(self, pin, default=None):
        if not self._w(7) >> pin & 1:
            return default
        return (self._w(9) >> pin & 1) if self._w(8) >> pin & 1 else None

    def __getitem__(self, pin):
        if not self._w(7) >> pin & 1:
            raise KeyError(pin)
        return self.get(pin)

    def __contains__(self, pin):
        return bool(self._w(7) >> pin & 1)

    def items(self):
        return [(p, self.get(p)) for p in range(16) if self._w(7) >> p & 1]

    def keys(self):
        return [p for p, _ in self.items()]

    __iter__ = lambda self: iter(self.keys())

    def __len__(self):
        return len(self.keys())


class CGpio(_Dev):
    def __init__(self, cb, name):
        super().__init__(cb, GPIO_BASE[name])
        self.name, self.port = name, PORTS.index(name)
        self._i0 = cb._ix["GPIO"] + G_N * self.port
        self.ext = _ExtView(self)

    def __getattr__(self, name):                 # moder, otyper, ... (only for names not found otherwise)
        if name in G_FIELDS:
            return self._s[self._i0 + G_FIELDS.index(name)]
        raise AttributeError(name)

    def __setattr__(self, name, v):
        if name in G_FIELDS:
            self._s[self._i0 + G_FIELDS.index(name)] = int(v)
        else:
            object.__setattr__(self, name, v)

    def idr(self) -> int:
        return self._cb.L.l0_idr(self._cb.p, self.port)

    def level(self, pin: int) -> int:
        return self._cb.L.l0_idr(self._cb.p, self.port) >> pin & 1

    def mode(self, pin: int) -> int:
        return self.moder >> 2 * pin & 3

    def set_input(self, pin: int, level) -> None:
        self._cb.L.l0_set_input(self._cb.p, self.port, pin, -1 if level is None else int(level))


class CExti(_Dev):
    imr, emr, rtsr, ftsr, pr = (_scalar(n) for n in ("EX_IMR", "EX_EMR", "EX_RTSR", "EX_FTSR", "EX_PR"))


class _ChView:
    """Dma.ch[n] in C: a dict of the channel's words."""
    __slots__ = ("_s", "_i")

    def __init__(self, s, i):
        self._s, self._i = s, i

    def __getitem__(self, k):
        return self._s[self._i + D_FIELDS.index(k)]

    def get(self, k, default=None):
        return self[k] if k in D_FIELDS else default

    def __setitem__(self, k, v):
        self._s[self._i + D_FIELDS.index(k)] = int(v)

    def items(self):
        return [(k, self[k]) for k in D_FIELDS]


class CDma(_Dev):
    isr, cselr = _scalar("DMA_ISR"), _scalar("DMA_CSELR")

    def __init__(self, cb):
        super().__init__(cb, 0x40020000)
        self.ch = {n: _ChView(cb._s, cb._ix["DMA_CH"] + D_N * (n - 1)) for n in range(1, 8)}

    def active(self, n: int) -> bool:
        return bool(self._cb.L.l0_dma_active(self._cb.p, n))


class CSpi(_Dev):
    cr1, cr2, ovr = _scalar("SPI_CR1"), _scalar("SPI_CR2"), _scalar("SPI_OVR", bool)

    def _opt(name):
        def get(self):
            v = self._s[self._ix[name]]
            return None if v < 0 else v

        def set_(self, v):
            self._s[self._ix[name]] = -1 if v is None else int(v)
        return property(get, set_)
    rx, tx = _opt("SPI_RX"), _opt("SPI_TX")
    del _opt

    @property
    def sent(self) -> list:
        """Only the number of bytes sent is kept in C (the Python list is not read by anything)."""
        return [0xFF] * self._s[self._ix["SPI_SENT"]]

    def dma_ch(self, which: str):
        return self._cb.L.l0_spi_dma_ch(self._cb.p, 1 if which == "tx" else 0) or None

    def exchange(self, mosi: int) -> int:
        return self._cb.L.l0_spi_exchange(self._cb.p, mosi)


class _AdcValues:
    """Adc.values in C: channel (0-18) -> fraction of full scale."""
    __slots__ = ("_cb",)

    def __init__(self, cb):
        self._cb = cb

    def _mask(self):
        return self._cb._s[self._cb._ix["ADC_VSET"]]

    def __setitem__(self, ch, v):
        if not 0 <= ch < 19:
            raise KeyError(f"ADC channel {ch}: only 0-18 in C")
        cb = self._cb
        cb._adc[ch] = float(v)
        cb._s[cb._ix["ADC_VSET"]] |= 1 << ch

    def __getitem__(self, ch):
        if not (0 <= ch < 19 and self._mask() >> ch & 1):
            raise KeyError(ch)
        return self._cb._adc[ch]

    def get(self, ch, default=None):
        return self[ch] if 0 <= ch < 19 and self._mask() >> ch & 1 else default

    def __contains__(self, ch):
        return 0 <= ch < 19 and bool(self._mask() >> ch & 1)

    def __delitem__(self, ch):
        self[ch]
        self._cb._s[self._cb._ix["ADC_VSET"]] &= ~(1 << ch)

    def items(self):
        return [(c, self._cb._adc[c]) for c in range(19) if self._mask() >> c & 1]

    def keys(self):
        return [c for c, _ in self.items()]

    __iter__ = lambda self: iter(self.keys())

    def __len__(self):
        return len(self.keys())


class CAdc(_Dev):
    isr, dr = _scalar("ADC_ISR"), _scalar("ADC_DR")

    def __init__(self, cb):
        super().__init__(cb, 0x40012400, P_ADC)
        self.values = _AdcValues(cb)

    @property
    def seq(self) -> list:
        i = self._ix["ADC_SEQ"]
        return [self._s[i + k] for k in range(self._s[self._ix["ADC_SEQN"]])]

    @seq.setter
    def seq(self, v) -> None:
        i = self._ix["ADC_SEQ"]
        for k, c in enumerate(v):
            self._s[i + k] = c
        self._s[self._ix["ADC_SEQN"]] = len(v)


class CTimer(_Dev):
    def __init__(self, cb, k, irq):
        super().__init__(cb, TIM_BASES[k], P_TIM + k)
        self.irq, self._i0 = irq, cb._ix["TIM"] + T_N * k

    def _w(k):
        return property(lambda self: self._s[self._i0 + k],
                        lambda self, v: self._s.__setitem__(self._i0 + k, int(v)))
    sr, cnt, frac = _w(0), _w(1), _w(2)
    del _w


class _IntsView:
    """A list-like view of some int64 words (Nvic.prio)."""
    __slots__ = ("_s", "_i", "_n")

    def __init__(self, s, i, n):
        self._s, self._i, self._n = s, i, n

    def __getitem__(self, k):
        if isinstance(k, slice):
            return [self[j] for j in range(*k.indices(self._n))]
        if not -self._n <= k < self._n:
            raise IndexError(k)
        return self._s[self._i + (k % self._n)]

    def __setitem__(self, k, v):
        self._s[self._i + (k % self._n)] = int(v)

    def __len__(self):
        return self._n

    def __iter__(self):
        return iter([self._s[self._i + j] for j in range(self._n)])

    def __eq__(self, other):
        return list(self) == list(other)


class _KeyedView:
    """A dict of some int64 words by key (Nvic.systick, Nvic.shpr)."""
    __slots__ = ("_s", "_keys")

    def __init__(self, s, keys):
        self._s, self._keys = s, keys

    def __getitem__(self, k):
        return self._s[self._keys[k]]

    def __setitem__(self, k, v):
        self._s[self._keys[k]] = int(v)

    def get(self, k, default=None):
        return self[k] if k in self._keys else default

    def items(self):
        return [(k, self[k]) for k in self._keys]

    def keys(self):
        return list(self._keys)

    def __eq__(self, other):
        return dict(self.items()) == dict(other)


class CNvic(_Dev):
    enabled, pending, lines = _scalar("NV_ENABLED"), _scalar("NV_PENDING"), _scalar("NV_LINES")
    vtor, scr, systick_frac = _scalar("NV_VTOR"), _scalar("NV_SCR"), _scalar("ST_FRAC")
    pend_systick, pend_sv = _scalar("NV_PEND_SYSTICK", bool), _scalar("NV_PEND_SV", bool)

    def __init__(self, cb):
        super().__init__(cb, 0)
        ix = cb._ix
        self.prio = _IntsView(cb._s, ix["NV_PRIO"], 32)
        self.systick = _KeyedView(cb._s, {"csr": ix["ST_CSR"], "rvr": ix["ST_RVR"], "cvr": ix["ST_CVR"]})
        self.shpr = _KeyedView(cb._s, {0x1C: ix["NV_SHPR1C"], 0x20: ix["NV_SHPR20"]})

    def read(self, addr: int) -> int:
        return self._cb.L.l0_read(self._cb.p, addr, 4)

    def write(self, addr: int, v: int) -> None:
        self._cb.L.l0_write(self._cb.p, addr, 4, v)

    def set_line(self, irq: int, level: bool) -> None:
        self._cb.L.l0_set_line(self._cb.p, irq, int(bool(level)))

    def next_exception(self):
        e = self._cb.L.l0_next_exception(self._cb.p)
        return None if e < 0 else e

    def exception_priority(self, exc: int) -> int:
        return self._cb.L.l0_exception_priority(self._cb.p, exc)

    def taken(self, exc: int) -> None:
        self._cb.L.l0_taken(self._cb.p, exc)

    def returned(self, exc: int) -> None:
        self._cb.L.l0_returned(self._cb.p, exc)

    cycles_to_systick = B.Nvic.cycles_to_systick


class CBus:
    """tools/stm32l0/bus.py's Bus with its state in C (l0_bus). L: a library with the l0_* functions
    (declare()); ptr: an l0_bus of it (a new one when None). The library's memory functions for DMA
    are set by the CPU side (l0_set_mem); mem_read / mem_write here are not used by the C models."""

    def __init__(self, L, ptr: int | None = None):
        self.L = L
        self.p = ptr if ptr is not None else L.l0_new()
        if not self.p:
            raise MemoryError("l0_new")
        self._ix = ix = layout(L)
        self._s = (ctypes.c_int64 * ix["NS"]).from_address(L.l0_scalars(self.p))
        self._adc = (ctypes.c_double * 19).from_address(L.l0_adc_values(self.p))
        self.nvic = CNvic(self)
        self.rcc, self.flash, self.pwr = CRcc(self, 0x40021000, P_RCC), _Dev(self, 0x40022000, P_FLASH), \
            _Dev(self, 0x40007000, P_PWR)
        self.syscfg = CSyscfg(self, 0x40010000, P_SYSCFG)
        self.exti = CExti(self, 0x40010400)
        self.gpio = {p: CGpio(self, p) for p in PORTS}
        self.dma = CDma(self)
        self.spi1 = CSpi(self, 0x40013000)
        self.adc = CAdc(self)
        self.tims = {a: CTimer(self, k, irq) for k, (a, irq) in
                     enumerate(zip(TIM_BASES, (B.IRQ_TIM2, B.IRQ_TIM6, B.IRQ_TIM21, B.IRQ_TIM22)))}
        self.usart1 = CUsart(self, 0x40013800, P_USART)
        self.listeners: list = []                     # not called by the C models (none are used)
        self.gpio_sync = None

    def _page(self, k):
        return (ctypes.c_uint32 * PAGE_WORDS).from_address(self.L.l0_pages(self.p) + 4 * PAGE_WORDS * k)

    cycles, wake = _scalar("CYCLES"), _scalar("WAKE", bool)

    @property
    def error(self) -> int:
        """Bits: 1 a DMA read failed, 2 a table of other / unknown addresses is full, 4 USART out of memory."""
        return self._s[self._ix["ERR"]]

    def _table(self, which) -> dict:
        n = self._s[self._ix["UNKNOWN_N" if which else "OTHER_N"]]
        t = (ctypes.c_uint32 * (2 * TABLE)).from_address(self.L.l0_table(self.p, which))
        return {t[2 * i]: t[2 * i + 1] for i in range(n)}

    @property
    def unknown(self) -> dict:
        return self._table(1)

    @property
    def other(self) -> B.Regs:
        r = B.Regs()
        r.r = self._table(0)
        return r

    def read(self, addr: int, size: int) -> int:
        return self.L.l0_read(self.p, addr, size)

    def write(self, addr: int, size: int, value: int) -> None:
        self.L.l0_write(self.p, addr, size, value)

    def advance(self, cycles: int) -> None:
        self.L.l0_advance(self.p, cycles)

    def cycles_to_next_event(self):
        return self.L.l0_next_event(self.p) or None

    def clock_hz(self) -> int:
        return self.rcc.clock_hz()

    def output_changed(self, port: str, pin: int, level: int) -> None:
        for f in self.listeners:
            f(port, pin, level)

    # ---- the whole state as a Python Bus and back ------------------------------------------------
    def to_py(self) -> B.Bus:
        b = B.Bus()
        b.cycles, b.wake = self.cycles, self.wake
        nv, cn = b.nvic, self.nvic
        for k in ("enabled", "pending", "lines", "vtor", "scr", "systick_frac", "pend_systick", "pend_sv"):
            setattr(nv, k, getattr(cn, k))
        nv.prio = list(cn.prio)
        nv.shpr = dict(cn.shpr.items())
        nv.systick = dict(cn.systick.items())
        for k in ("imr", "emr", "rtsr", "ftsr", "pr"):
            setattr(b.exti, k, getattr(self.exti, k))
        for dev, cdev in ((b.rcc, self.rcc), (b.flash, self.flash), (b.pwr, self.pwr), (b.syscfg, self.syscfg),
                          (b.usart1, self.usart1)):
            dev.r = dict(cdev.r.items())
        b.usart1.out = self.usart1.out
        for p, g in b.gpio.items():
            cg = self.gpio[p]
            for k in G_FIELDS:
                setattr(g, k, getattr(cg, k))
            g.ext = dict(cg.ext.items())
            g.__dict__.pop("_key", None)
            g._last_idr = cg._s[cg._i0 + 10]
        b.dma.isr, b.dma.cselr = self.dma.isr, self.dma.cselr
        for n in range(1, 8):
            b.dma.ch[n] = dict(self.dma.ch[n].items())
        s = self.spi1
        b.spi1.cr1, b.spi1.cr2, b.spi1.rx, b.spi1.tx, b.spi1.ovr = s.cr1, s.cr2, s.rx, s.tx, s.ovr
        b.spi1.sent = s.sent
        a = self.adc
        b.adc.r, b.adc.isr, b.adc.dr, b.adc.seq = dict(a.r.items()), a.isr, a.dr, a.seq
        b.adc.values = dict(a.values.items())
        for base, t in b.tims.items():
            ct = self.tims[base]
            t.r, t.sr, t.cnt, t.frac = dict(ct.r.items()), ct.sr, ct.cnt, ct.frac
        b.other.r = self._table(0)
        b.unknown = self._table(1)
        return b

    def load_py(self, b: B.Bus) -> None:
        """Take over the state of the Python Bus b (its mem_read / mem_write and gpio_sync are not used)."""
        if b.listeners:
            raise ValueError("CBus: Bus.listeners are not supported by the C models")
        for k in range(self._ix["NS"]):
            self._s[k] = 0
        for k in range(10):
            self._page(k)[:] = [0] * PAGE_WORDS
        self.cycles, self.wake = b.cycles, b.wake
        nv, cn = b.nvic, self.nvic
        for k in ("enabled", "pending", "lines", "vtor", "scr", "systick_frac", "pend_systick", "pend_sv"):
            setattr(cn, k, getattr(nv, k))
        for i, v in enumerate(nv.prio):
            cn.prio[i] = v
        for k in (0x1C, 0x20):
            cn.shpr[k] = nv.shpr.get(k, 0)
        for k in ("csr", "rvr", "cvr"):
            cn.systick[k] = nv.systick.get(k, 0)
        for k in ("imr", "emr", "rtsr", "ftsr", "pr"):
            setattr(self.exti, k, getattr(b.exti, k))
        for dev, cdev in ((b.rcc, self.rcc), (b.flash, self.flash), (b.pwr, self.pwr), (b.syscfg, self.syscfg),
                          (b.usart1, self.usart1)):
            for off, v in dev.r.items():
                cdev.r[off] = v
        out = bytes(b.usart1.out)
        if out:
            p = self.L.l0_usart(self.p, len(out))
            if not p:
                raise MemoryError("l0_usart")
            ctypes.memmove(p, out, len(out))
        self._s[self._ix["USART_N"]] = len(out)
        for p, g in b.gpio.items():
            cg = self.gpio[p]
            for k in G_FIELDS:
                setattr(cg, k, getattr(g, k))
            ep = ev = el = 0
            for pin, lv in g.ext.items():
                ep |= 1 << pin
                if lv is not None:
                    ev |= 1 << pin
                    el |= (lv & 1) << pin
            i = cg._i0
            self._s[i + 7], self._s[i + 8], self._s[i + 9] = ep, ev, el
            self._s[i + 10] = g._last_idr
        self.dma.isr, self.dma.cselr = b.dma.isr, b.dma.cselr
        for n in range(1, 8):
            c = b.dma.ch[n]
            for k in D_FIELDS:
                self.dma.ch[n][k] = c.get(k, 0)
        s = b.spi1
        self.spi1.cr1, self.spi1.cr2, self.spi1.rx, self.spi1.tx, self.spi1.ovr = s.cr1, s.cr2, s.rx, s.tx, s.ovr
        self._s[self._ix["SPI_SENT"]] = len(s.sent)
        a = b.adc
        for off, v in a.r.items():
            self.adc.r[off] = v
        self.adc.isr, self.adc.dr, self.adc.seq = a.isr, a.dr, list(a.seq)
        for ch, v in a.values.items():
            self.adc.values[ch] = v
        for base, t in b.tims.items():
            ct = self.tims[base]
            for off, v in t.r.items():
                ct.r[off] = v
            ct.sr, ct.cnt, ct.frac = t.sr, t.cnt, t.frac
        for which, d in ((0, b.other.r), (1, b.unknown)):
            if len(d) > TABLE:
                raise ValueError(f"CBus: more than {TABLE} other / unknown addresses")
            t = (ctypes.c_uint32 * (2 * TABLE)).from_address(self.L.l0_table(self.p, which))
            for i, (k, v) in enumerate(d.items()):
                t[2 * i], t[2 * i + 1] = k, v
            self._s[self._ix["UNKNOWN_N" if which else "OTHER_N"]] = len(d)


def use_c() -> bool:
    """IC705_SUB_C=0 selects the Python models (and the Python sub-CPU loop) instead of C."""
    return os.environ.get("IC705_SUB_C", "1") != "0"
