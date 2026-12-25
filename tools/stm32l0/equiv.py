"""Run the same random accesses on the Python models (tools/stm32l0/bus.py) and the C models
(tools/stm32l0/c/stm32l0.c, through cbus.CBus) and compare every answer and the whole state (MIT).
Used by tests/test_stm32l0.py; `python -m tools.stm32l0.equiv [ops] [seed]` runs it by hand."""

from __future__ import annotations

import ctypes
import random

from . import bus as B
from . import cbus

# registers per device (offsets), so that random accesses hit modelled ones most of the time
REGS = {
    0x40021000: (0x00, 0x04, 0x08, 0x0C, 0x10, 0x2C, 0x34, 0x38, 0x50),
    0x40022000: (0x00, 0x04, 0x18),
    0x40007000: (0x00, 0x04),
    0x40010000: (0x00, 0x04, 0x08, 0x0C, 0x10, 0x14),
    0x40010400: (0x00, 0x04, 0x08, 0x0C, 0x10, 0x14, 0x18),
    0x40020000: tuple(range(0, 0x98, 4)) + (0xA8,),
    0x40013000: (0x00, 0x04, 0x08, 0x0C, 0x10),
    0x40012400: (0x00, 0x04, 0x08, 0x0C, 0x10, 0x28, 0x40, 0xB4),
    0x40013800: (0x00, 0x0C, 0x1C, 0x28),
    **{t: (0x00, 0x0C, 0x10, 0x14, 0x24, 0x28, 0x2C) for t in cbus.TIM_BASES},
    **{g: tuple(range(0, 0x2C, 4)) for g in cbus.GPIO_BASE.values()},
    0xE000E000: (0x10, 0x14, 0x18, 0x1C, 0x100, 0x180, 0x200, 0x280, 0x400, 0x404, 0x418, 0x41C,
                 0xD00, 0xD04, 0xD08, 0xD10, 0xD1C, 0xD20),
    0x40002C00: (0x00, 0x04),                                     # not modelled: Bus.other / unknown
    0x50001000: (0x00, 0x10),
}


def state(b) -> dict:
    """Everything a Python Bus holds that the models read (spi1.sent as its length)."""
    nv = b.nvic
    d = {"cycles": b.cycles, "wake": bool(b.wake),
         "nvic": (nv.enabled, nv.pending, nv.lines, list(nv.prio), nv.vtor, nv.scr, dict(nv.shpr),
                  dict(nv.systick), nv.systick_frac, bool(nv.pend_systick), bool(nv.pend_sv)),
         "exti": (b.exti.imr, b.exti.emr, b.exti.rtsr, b.exti.ftsr, b.exti.pr),
         "regs": [dict(x.r) for x in (b.rcc, b.flash, b.pwr, b.syscfg, b.usart1, b.adc, *b.tims.values())],
         "gpio": {p: (g.moder, g.otyper, g.ospeedr, g.pupdr, g.odr, g.afr_l, g.afr_h, dict(g.ext), g._last_idr,
                      g.idr()) for p, g in b.gpio.items()},
         "dma": (b.dma.isr, b.dma.cselr, {n: {k: c.get(k, 0) for k in cbus.D_FIELDS} for n, c in b.dma.ch.items()}),
         "spi": (b.spi1.cr1, b.spi1.cr2, b.spi1.rx, b.spi1.tx, bool(b.spi1.ovr), len(b.spi1.sent)),
         "adc": (b.adc.isr, b.adc.dr, list(b.adc.seq), dict(b.adc.values)),
         "tims": [(t.sr, t.cnt, t.frac) for t in b.tims.values()],
         "other": dict(b.other.r), "unknown": dict(b.unknown), "usart": bytes(b.usart1.out)}
    return d


def run(ops: int = 20_000, seed: int = 1, L=None) -> list:
    """Returns the differences found (empty: the same), at most 20."""
    rnd = random.Random(seed)
    L = L or cbus.standalone()
    mem_py, mem_c = {}, {}
    py = B.Bus()
    py.mem_read = lambda a, n: bytes(mem_py.get(a + i, 0) for i in range(n))

    def py_wr(a, data):
        for i, x in enumerate(data):
            mem_py[a + i] = x
    py.mem_write = py_wr

    def c_rd(ctx, a, buf, n):
        ctypes.memmove(buf, bytes(mem_c.get(a + i, 0) for i in range(n)), n)
        return 0

    def c_wr(ctx, a, buf, n):
        for i, x in enumerate(ctypes.string_at(buf, n)):
            mem_c[a + i] = x
        return 0
    cbs = (cbus.MEM_FN(c_rd), cbus.MEM_FN(c_wr))
    dirty = ctypes.c_int32(0)
    c = cbus.CBus(L)
    L.l0_set_mem(c.p, ctypes.cast(cbs[0], ctypes.c_void_p), ctypes.cast(cbs[1], ctypes.c_void_p), None,
                 ctypes.byref(dirty))
    regs = [(base, off) for base, offs in REGS.items() for off in offs]
    diffs = []

    def val():
        k = rnd.random()
        if k < 0.3:
            return rnd.getrandbits(32)
        if k < 0.6:
            return rnd.getrandbits(8)
        if k < 0.8:
            return 1 << rnd.randrange(32)
        return rnd.choice((0, 1, 0xFFFFFFFF, 0x40, 0x41, 0x283, 0x80000000, 0x5, 0x2000))

    def check(what, a, b):
        if a != b and len(diffs) < 20:
            diffs.append((what, a, b))

    for i in range(ops):
        k = rnd.random()
        if k < 0.30:
            base, off = rnd.choice(regs)
            size = rnd.choice((4, 4, 4, 2, 1))
            addr = base + off + (rnd.randrange(0, 4, size) if size < 4 else 0)
            check(("read", i, hex(addr), size), py.read(addr, size), c.read(addr, size))
        elif k < 0.65:
            base, off = rnd.choice(regs)
            size = rnd.choice((4, 4, 4, 2, 1))
            addr = base + off + (rnd.randrange(0, 4, size) if size < 4 else 0)
            v = val() & ((1 << 8 * size) - 1)
            if base == 0x40010000 and off >= 8:
                v &= 0x77777777                       # EXTICR: port numbers 0-7 (Syscfg.exti_port names them)
            py.write(addr, size, v)
            c.write(addr, size, v)
        elif k < 0.75:
            n = rnd.choice((1, 7, 61, 300, 2000, 16000))
            py.advance(n)
            c.advance(n)
            nx = py.cycles_to_next_event()
            check(("next", i), None if nx is None else min(nx, 1 << 62), c.cycles_to_next_event())
        elif k < 0.82:
            p, pin = rnd.choice("ABCDH"), rnd.randrange(16)
            lv = rnd.choice((0, 1, None))
            py.gpio[p].set_input(pin, lv)
            c.gpio[p].set_input(pin, lv)
        elif k < 0.88:
            x = rnd.getrandbits(8)
            check(("exchange", i), py.spi1.exchange(x), c.spi1.exchange(x))
        elif k < 0.92:
            ch, v = rnd.randrange(19), rnd.choice((0.0, 0.25, 0.5, 1.0, 0.3779, 1.5, -0.1, rnd.random()))
            py.adc.values[ch] = v
            c.adc.values[ch] = v
        else:
            e1, e2 = py.nvic.next_exception(), c.nvic.next_exception()
            check(("next_exception", i), e1, e2)
            if e1 is not None and e1 == e2:
                check(("prio", i), py.nvic.exception_priority(e1), c.nvic.exception_priority(e1))
                if rnd.random() < 0.5:
                    py.nvic.taken(e1)
                    c.nvic.taken(e1)
                else:
                    py.nvic.returned(e1)
                    c.nvic.returned(e1)
        if i % 97 == 0 or i == ops - 1:
            a, b = state(py), state(c.to_py())
            for key in a:
                check(("state", i, key), a[key], b[key])
            check(("memory", i), mem_py, mem_c)
            if diffs:
                break
    # the round trip through a Python Bus
    c2 = cbus.CBus(L)
    c2.load_py(c.to_py())
    check(("load_py",), state(c.to_py()), state(c2.to_py()))
    return diffs


if __name__ == "__main__":
    import sys
    d = run(int(sys.argv[1]) if len(sys.argv) > 1 else 20_000, int(sys.argv[2]) if len(sys.argv) > 2 else 1)
    for x in d:
        print(x)
    print("same" if not d else f"{len(d)} differences")
