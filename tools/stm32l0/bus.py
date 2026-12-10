"""Peripheral models of the STM32L051R8 for the IC-705 sub-CPU firmware (standard library only).

Register offsets and bit names follow ST's public reference manual for the STM32L0x1
(RM0377) and the Cortex-M0+ generic user guide; only what the firmware 1.20-E00 uses
is modelled, and only as far as its code needs (notes/sub-cpu-emulator.md). The CPU is
outside this file: emu_unicorn/subcpu.py calls read()/write() for MMIO, advance() with
the cycles run, and asks pending_irq() between slices.

Time is counted in CPU cycles (one instruction is taken as one cycle; the real M0+
needs 1-3). `clock_hz` is the core clock the firmware set up (RCC), used for timers.
"""

from __future__ import annotations

from typing import Callable

# ---- interrupt numbers (RM0377, vector table of the STM32L0x1) ------------------------
IRQ_EXTI0_1, IRQ_EXTI2_3, IRQ_EXTI4_15 = 5, 6, 7
IRQ_DMA1_CH1, IRQ_DMA1_CH2_3, IRQ_DMA1_CH4_7 = 9, 10, 11
IRQ_ADC = 12
IRQ_TIM2, IRQ_TIM6 = 15, 17
IRQ_TIM21, IRQ_TIM22 = 20, 22
IRQ_SPI1, IRQ_USART1 = 25, 27


def _exti_irq(line: int) -> int:
    return IRQ_EXTI0_1 if line < 2 else IRQ_EXTI2_3 if line < 4 else IRQ_EXTI4_15


class Regs:
    """A plain register file: what is written is read back."""

    def __init__(self, reset: dict[int, int] | None = None):
        self.r: dict[int, int] = dict(reset or {})

    def read(self, off: int) -> int:
        return self.r.get(off, 0)

    def write(self, off: int, v: int) -> None:
        self.r[off] = v


class Rcc(Regs):
    """Clock control: every oscillator is ready as soon as it is switched on; the switch
    status follows the switch request."""

    def __init__(self):
        super().__init__({0x00: 0x0000_0300, 0x0C: 0x0000_0004, 0x50: 0x0C00_0000})   # MSI on and ready

    def read(self, off: int) -> int:
        v = self.r.get(off, 0)
        if off == 0x00:                                     # CR
            for on, rdy in ((0, 2), (8, 9), (16, 17), (24, 25)):
                v = v | (1 << rdy) if v >> on & 1 else v & ~(1 << rdy)
            if v >> 3 & 1:
                v |= 1 << 4                                  # HSI16DIVF
        elif off == 0x08:                                   # CRRCR: HSI48
            v = v | 2 if v & 1 else v & ~2
        elif off == 0x0C:                                   # CFGR: SWS = SW
            v = (v & ~0xC) | (v & 3) << 2
        elif off == 0x50:                                   # CSR: LSI, LSE
            for on, rdy in ((0, 1), (8, 9)):
                v = v | (1 << rdy) if v >> on & 1 else v & ~(1 << rdy)
        return v

    def clock_hz(self) -> int:
        """SYSCLK from CR/CFGR/ICSCR (MSI range, HSI16, PLL)."""
        cfgr = self.r.get(0x0C, 0)
        sw = cfgr & 3
        if sw == 0:                                          # MSI: 65.536 kHz << range
            rng = (self.r.get(0x04, 0x0000_B000) >> 13) & 7
            return 65_536 << rng
        if sw == 1:
            return 16_000_000
        if sw == 2:
            return 8_000_000                                 # HSE: not fitted as far as known [G]
        src = 16_000_000 if not (cfgr >> 16 & 1) else 8_000_000
        mul = (3, 4, 6, 8, 12, 16, 24, 32, 48)[min(8, cfgr >> 18 & 0xF)]
        div = (cfgr >> 22 & 3) + 1
        return src * mul // max(2, div)


class Flash(Regs):
    """Flash interface: always ready (SR READY); programming is not modelled."""

    def read(self, off: int) -> int:
        if off == 0x18:                                     # SR
            return 1 << 3
        return super().read(off)


class Pwr(Regs):
    def read(self, off: int) -> int:
        if off == 0x04:                                     # CSR: VREFINT ready, voltage scaling done
            return (self.r.get(0x04, 0) & 0x3) | 1 << 3
        return super().read(off)


class Gpio:
    """One port. External levels come from `ext` (pin -> 0/1, None = nothing drives it).
    `on_output(port, pin, level)` is called when an output pin changes."""

    def __init__(self, name: str, bus: "Bus"):
        self.name, self.bus = name, bus
        self.moder = 0xFFFF_FFFF if name != "A" else 0xEBFF_FCFF
        self.otyper = self.ospeedr = self.afr_l = self.afr_h = self.odr = 0
        self.pupdr = 0x2400_0000 if name == "A" else 0
        self.ext: dict[int, int | None] = {}
        self._last_idr = self.idr()

    # The input data register is kept (_idr) and worked out again only when something it depends on
    # changes (a register write, set_input): the firmware reads it in its main loop tens of thousands
    # of times a second (notes/sub-cpu-in-tools.md). Same values as working it out pin by pin.
    def _recalc(self) -> int:
        out = hi = em = ev = 0
        for p in range(16):
            m = self.moder >> 2 * p & 3
            if m == 1:
                out |= 1 << p
            if (self.pupdr >> 2 * p & 3) != 2:               # floating inputs read high [G]; pull-down low
                hi |= 1 << p
        for p, e in self.ext.items():
            if e is not None:
                em |= 1 << p
                ev |= (e & 1) << p
        self._out, self._hi, self._em, self._ev = out, hi, em, ev
        self._key = (self.moder, self.pupdr)
        return self._value()

    def _value(self) -> int:
        out = self._out
        return ((self.odr & out) | (~out & ((self._ev & self._em) | (self._hi & ~self._em)))) & 0xFFFF

    def mode(self, pin: int) -> int:
        return self.moder >> 2 * pin & 3

    def level(self, pin: int) -> int:
        return self.idr() >> pin & 1

    def idr(self) -> int:
        if self.__dict__.get("_key") != (self.moder, self.pupdr):
            return self._recalc()
        return self._value()

    def read(self, off: int) -> int:
        if off == 0x10:
            return self.idr()
        return {0x00: self.moder, 0x04: self.otyper, 0x08: self.ospeedr, 0x0C: self.pupdr,
                0x14: self.odr, 0x20: self.afr_l, 0x24: self.afr_h}.get(off, 0)

    def write(self, off: int, v: int) -> None:
        if off == 0x00:
            self.moder = v
        elif off == 0x04:
            self.otyper = v
        elif off == 0x08:
            self.ospeedr = v
        elif off == 0x0C:
            self.pupdr = v
        elif off == 0x14:
            self.odr = v & 0xFFFF
        elif off == 0x18:                                    # BSRR: set low half, reset high half
            self.odr = (self.odr | (v & 0xFFFF)) & ~(v >> 16)
        elif off == 0x28:                                    # BRR
            self.odr &= ~(v & 0xFFFF)
        elif off == 0x20:
            self.afr_l = v
        elif off == 0x24:
            self.afr_h = v
        self.changed()

    def set_input(self, pin: int, level: int | None) -> None:
        self.ext[pin] = level
        self.__dict__.pop("_key", None)                      # work out _idr again
        self.changed()

    def changed(self) -> None:
        sync = self.bus.__dict__.get("gpio_sync")
        if sync is not None:                                 # a copy of the registers kept elsewhere (C)
            sync(self)
        now = self.idr()
        diff = now ^ self._last_idr
        if not diff:
            return
        self._last_idr = now
        out = self._out
        for p in range(16):
            if diff >> p & 1:
                lv = now >> p & 1
                if out >> p & 1:
                    self.bus.output_changed(self.name, p, lv)
                self.bus.exti.edge(self.name, p, lv)


class Exti:
    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.imr = 0x3F84_0000
        self.emr = self.rtsr = self.ftsr = self.pr = 0

    def read(self, off: int) -> int:
        return {0x00: self.imr, 0x04: self.emr, 0x08: self.rtsr, 0x0C: self.ftsr, 0x14: self.pr}.get(off, 0)

    def write(self, off: int, v: int) -> None:
        if off == 0x00:
            self.imr = v
        elif off == 0x04:
            self.emr = v
        elif off == 0x08:
            self.rtsr = v
        elif off == 0x0C:
            self.ftsr = v
        elif off == 0x10:                                    # SWIER
            self.pr |= v & self.imr
        elif off == 0x14:                                    # PR: write 1 to clear
            self.pr &= ~v
        self.update()

    def edge(self, port: str, pin: int, level: int) -> None:
        if self.bus.syscfg.exti_port(pin) != port:
            return
        trig = self.rtsr if level else self.ftsr
        if trig >> pin & 1:
            self.pr |= 1 << pin
            self.bus.wake = True                             # also an event for WFE / stop mode
            self.update()

    def update(self) -> None:
        for irq, lo, hi in ((IRQ_EXTI0_1, 0, 2), (IRQ_EXTI2_3, 2, 4), (IRQ_EXTI4_15, 4, 16)):
            mask = ((1 << hi) - (1 << lo))
            self.bus.nvic.set_line(irq, bool(self.pr & self.imr & mask))


class Syscfg(Regs):
    def exti_port(self, line: int) -> str:
        reg = self.r.get(0x08 + 4 * (line // 4), 0)
        return "ABCDEFGH"[reg >> 4 * (line % 4) & 0xF]


class Dma:
    """DMA1, the 7 channels; requests come from the peripherals (here SPI1 on ch2/ch3 when
    CSELR selects it). Only peripheral<->memory transfers of bytes are modelled."""

    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.ch = {n: {"ccr": 0, "cndtr": 0, "cpar": 0, "cmar": 0, "n0": 0} for n in range(1, 8)}
        self.isr = 0
        self.cselr = 0

    def read(self, off: int) -> int:
        if off == 0x00:
            return self.isr
        if off == 0xA8:
            return self.cselr
        n, r = (off - 0x08) // 20 + 1, (off - 0x08) % 20
        if 1 <= n <= 7:
            return self.ch[n][("ccr", "cndtr", "cpar", "cmar")[r // 4]] if r < 16 else 0
        return 0

    def write(self, off: int, v: int) -> None:
        if off == 0x04:                                      # IFCR
            for n in range(7):
                if v >> 4 * n & 1:
                    v |= 0xF << 4 * n
            self.isr &= ~v
        elif off == 0xA8:
            self.cselr = v
        else:
            n, r = (off - 0x08) // 20 + 1, (off - 0x08) % 20
            if 1 <= n <= 7 and r < 16:
                c = self.ch[n]
                key = ("ccr", "cndtr", "cpar", "cmar")[r // 4]
                if key == "ccr" and v & 1 and not c["ccr"] & 1:
                    c["n0"] = c["cndtr"]                     # the length at enabling (for CIRC)
                    c["done"] = 0
                c[key] = v & (0xFFFF if key == "cndtr" else 0xFFFF_FFFF)
        self.update()

    def active(self, n: int) -> bool:
        c = self.ch[n]
        return bool(c["ccr"] & 1) and c["cndtr"] > 0

    def to_memory(self, n: int, value: int) -> bool:
        """A peripheral -> memory item on channel n (DIR = 0), of the channel's memory size
        (MSIZE: 8, 16 or 32 bits). False if the channel takes none."""
        c = self.ch[n]
        if not self.active(n) or c["ccr"] >> 4 & 1:
            return False
        size = 1 << (c["ccr"] >> 10 & 3)
        step = c.get("done", 0)
        addr = c["cmar"] + (step * size if c["ccr"] >> 7 & 1 else 0)
        self.bus.mem_write(addr, (value & ((1 << 8 * size) - 1)).to_bytes(size, "little"))
        self._count(n)
        return True

    def from_memory(self, n: int) -> int | None:
        """A memory -> peripheral byte on channel n (DIR = 1), or None."""
        c = self.ch[n]
        if not self.active(n) or not c["ccr"] >> 4 & 1:
            return None
        step = c.get("done", 0)
        addr = c["cmar"] + (step if c["ccr"] >> 7 & 1 else 0)
        b = self.bus.mem_read(addr, 1)[0]
        self._count(n)
        return b

    def _count(self, n: int) -> None:
        c = self.ch[n]
        c["done"] = c.get("done", 0) + 1
        c["cndtr"] -= 1
        sh = 4 * (n - 1)
        if c["cndtr"] == c["n0"] // 2:
            self.isr |= (0b0101) << sh                       # HTIF + GIF
        if c["cndtr"] == 0:
            self.isr |= (0b0011) << sh                       # TCIF + GIF
            if c["ccr"] >> 5 & 1:                            # CIRC
                c["cndtr"], c["done"] = c["n0"], 0
        self.update()

    def update(self) -> None:
        def want(n):
            c, f = self.ch[n]["ccr"], self.isr >> 4 * (n - 1)
            return bool((c >> 1 & 1 and f >> 1 & 1) or (c >> 2 & 1 and f >> 2 & 1) or (c >> 3 & 1 and f >> 3 & 1))
        self.bus.nvic.set_line(IRQ_DMA1_CH1, want(1))
        self.bus.nvic.set_line(IRQ_DMA1_CH2_3, want(2) or want(3))
        self.bus.nvic.set_line(IRQ_DMA1_CH4_7, any(want(n) for n in range(4, 8)))


class Spi:
    """SPI1 as a slave. The master is outside (`exchange()` is one byte clocked by it):
    what it sends is received (into DR or DMA ch2), what goes back is the byte the
    firmware put in DR or that DMA ch3 gives (0xFF when nothing is ready [G])."""

    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.cr1 = self.cr2 = 0
        self.rx: int | None = None
        self.tx: int | None = None
        self.ovr = False
        self.sent: list[int] = []

    def read(self, off: int) -> int:
        if off == 0x00:
            return self.cr1
        if off == 0x04:
            return self.cr2
        if off == 0x08:
            return (self.rx is not None) | (self.tx is None) << 1 | self.ovr << 6
        if off == 0x0C:
            v = self.rx if self.rx is not None else 0
            self.rx = None
            self.ovr = False
            self.update()
            return v
        return 0

    def write(self, off: int, v: int) -> None:
        if off == 0x00:
            self.cr1 = v
        elif off == 0x04:
            self.cr2 = v
        elif off == 0x0C:
            self.tx = v & 0xFF
        self.update()

    def dma_ch(self, which: str) -> int | None:
        """The DMA channel that serves SPI1 RX / TX (CSELR request 1 on ch2 / ch3)."""
        sel = self.bus.dma.cselr
        if which == "rx" and (sel >> 4 & 0xF) == 1:
            return 2
        if which == "tx" and (sel >> 8 & 0xF) == 1:
            return 3
        return None

    def exchange(self, mosi: int) -> int:
        """One byte clocked by the master. Returns the byte on MISO."""
        enabled = self.cr1 >> 6 & 1
        out = 0xFF
        if enabled:
            if self.tx is None and self.cr2 >> 1 & 1 and (ch := self.dma_ch("tx")):
                b = self.bus.dma.from_memory(ch)
                if b is not None:
                    self.tx = b
            if self.tx is not None:
                out, self.tx = self.tx, None
                self.sent.append(out)
            # receive
            if self.cr2 & 1 and (ch := self.dma_ch("rx")) and self.bus.dma.to_memory(ch, mosi):
                pass
            elif self.rx is None:
                self.rx = mosi
            else:
                self.ovr = True
            # TX DMA keeps the next byte ready
            if self.tx is None and self.cr2 >> 1 & 1 and (ch := self.dma_ch("tx")):
                b = self.bus.dma.from_memory(ch)
                if b is not None:
                    self.tx = b
        self.update()
        return out

    def update(self) -> None:
        ie = ((self.cr2 >> 6 & 1) and self.rx is not None) or ((self.cr2 >> 7 & 1) and self.tx is None) \
            or ((self.cr2 >> 5 & 1) and self.ovr)
        self.bus.nvic.set_line(IRQ_SPI1, bool(ie))


class Adc:
    """ADC: a conversion is done at once. `values[channel]` is the input as a fraction of
    full scale (0.0-1.0); the result follows CFGR1 RES (12/10/8/6 bits). With CFGR1
    DMAEN each result goes to DMA channel 1 (CSELR request 0) instead of waiting in DR."""

    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.r: dict[int, int] = {}
        self.isr = 0
        self.values: dict[int, int] = {}
        self.seq: list[int] = []
        self.dr = 0

    def read(self, off: int) -> int:
        if off == 0x00:
            return self.isr
        if off == 0x08:                                      # CR: ADSTART/ADCAL clear when done
            return self.r.get(0x08, 0) & ~(1 << 2 | 1 << 31 | 1 << 1 | 1 << 4)
        if off == 0x40:
            self.isr &= ~(1 << 2)
            v = self.dr
            self._next()
            return v
        return self.r.get(off, 0)

    def write(self, off: int, v: int) -> None:
        if off == 0x00:
            self.isr &= ~v
        else:
            self.r[off] = v
        if off == 0x08:
            if v >> 1 & 1:                                   # ADDIS: off at once (ADEN and ADDIS read 0)
                self.r[0x08] = v & ~0x3
                self.isr &= ~1
                self.seq = []
            elif v & 1:
                self.isr |= 1                                # ADRDY
            if v >> 31 & 1:
                self.isr |= 1 << 11                          # EOCAL
            if v >> 2 & 1:                                   # ADSTART
                chsel = self.r.get(0x28, 0)
                order = range(19) if not (self.r.get(0x0C, 0) >> 2 & 1) else range(18, -1, -1)
                self.seq = [c for c in order if chsel >> c & 1]
                self._next()
        self.update()

    def _next(self) -> None:
        cfgr1 = self.r.get(0x0C, 0)
        bits = (12, 10, 8, 6)[cfgr1 >> 3 & 3]
        dma = cfgr1 & 1 and (self.bus.dma.cselr & 0xF) == 0
        while self.seq:
            c = self.seq.pop(0)
            frac = min(1.0, max(0.0, self.values.get(c, 0.5)))
            self.dr = round(frac * ((1 << bits) - 1))
            self.isr |= 1 << 2 | 1 << 1                      # EOC, EOSMP
            if not self.seq:
                self.isr |= 1 << 3                           # EOS
            if dma and self.bus.dma.to_memory(1, self.dr):
                self.isr &= ~(1 << 2)                        # DMA read DR
                continue
            break                                            # the next one after DR is read
        self.update()

    def update(self) -> None:
        self.bus.nvic.set_line(IRQ_ADC, bool(self.isr & self.r.get(0x04, 0) & 0x9F))


class Timer:
    """A general timer counting up from CNT to ARR on the core clock / (PSC+1); update
    interrupt (UIF/UIE). Capture/compare are not modelled."""

    def __init__(self, bus: "Bus", irq: int):
        self.bus, self.irq = bus, irq
        self.r: dict[int, int] = {0x2C: 0xFFFF}
        self.sr = 0
        self.cnt = 0
        self.frac = 0

    def read(self, off: int) -> int:
        if off == 0x10:
            return self.sr
        if off == 0x24:
            return self.cnt
        return self.r.get(off, 0)

    def write(self, off: int, v: int) -> None:
        if off == 0x10:
            self.sr &= v                                     # rc_w0
        elif off == 0x24:
            self.cnt = v & 0xFFFF
        elif off == 0x14 and v & 1:                          # UG
            self.cnt, self.frac = 0, 0
        else:
            self.r[off] = v
            if off == 0x00:
                self.bus._running = None                     # CEN may have changed
        self.update()

    def advance(self, cycles: int) -> None:
        if not self.r.get(0x00, 0) & 1:
            return
        psc = self.r.get(0x28, 0) + 1
        arr = self.r.get(0x2C, 0xFFFF) or 0xFFFF
        self.frac += cycles
        ticks, self.frac = divmod(self.frac, psc)
        if not ticks:
            return
        period = arr + 1
        total = self.cnt + ticks
        if total >= period:
            self.sr |= 1                                     # UIF
            self.cnt = total % period
            self.update()
        else:
            self.cnt = total

    def cycles_to_update(self) -> int | None:
        if not self.r.get(0x00, 0) & 1:
            return None
        psc = self.r.get(0x28, 0) + 1
        arr = self.r.get(0x2C, 0xFFFF) or 0xFFFF
        return max(1, (arr + 1 - self.cnt) * psc - self.frac)

    def update(self) -> None:
        self.bus.nvic.set_line(self.irq, bool(self.sr & self.r.get(0x0C, 0) & 0x5F))


class Usart:
    """USART1: transmit only (bytes are kept in `out`); always ready."""

    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.r: dict[int, int] = {}
        self.out = bytearray()

    def read(self, off: int) -> int:
        if off == 0x1C:
            return 1 << 7 | 1 << 6                           # TXE, TC
        return self.r.get(off, 0)

    def write(self, off: int, v: int) -> None:
        if off == 0x28:
            self.out.append(v & 0xFF)
        else:
            self.r[off] = v


class Nvic:
    """NVIC + the parts of the SCB and SysTick the firmware uses."""

    def __init__(self, bus: "Bus"):
        self.bus = bus
        self.enabled = 0
        self.pending = 0
        self.lines = 0                                       # level of each interrupt line now
        self.prio = [0] * 32
        self.vtor = 0
        self.scr = 0
        self.shpr = {0x1C: 0, 0x20: 0}
        self.systick = {"csr": 0, "rvr": 0, "cvr": 0}
        self.systick_frac = 0
        self.pend_systick = False
        self.pend_sv = False

    def set_line(self, irq: int, level: bool) -> None:
        if level:
            self.lines |= 1 << irq
            self.pending |= 1 << irq
        else:
            self.lines &= ~(1 << irq)

    def read(self, addr: int) -> int:
        if addr == 0xE000E010:
            v = self.systick["csr"]
            self.systick["csr"] &= ~(1 << 16)
            return v
        if addr == 0xE000E014:
            return self.systick["rvr"]
        if addr == 0xE000E018:
            return self.systick["cvr"]
        if addr == 0xE000E01C:
            return 0
        if addr in (0xE000E100, 0xE000E180):
            return self.enabled
        if addr in (0xE000E200, 0xE000E280):
            return self.pending
        if 0xE000E400 <= addr < 0xE000E420:
            i = addr - 0xE000E400
            return sum((self.prio[i + k] & 0xFF) << 8 * k for k in range(4))
        if addr == 0xE000ED00:
            return 0x410CC601                                # Cortex-M0+ r0p1
        if addr == 0xE000ED04:
            return (self.pend_systick << 26) | (self.pend_sv << 28)
        if addr == 0xE000ED08:
            return self.vtor
        if addr == 0xE000ED10:
            return self.scr
        if addr in (0xE000ED1C, 0xE000ED20):
            return self.shpr[addr - 0xE000ED00]
        return 0

    def write(self, addr: int, v: int) -> None:
        if addr == 0xE000E010:
            self.systick["csr"] = v & 7 | self.systick["csr"] & (1 << 16)
        elif addr == 0xE000E014:
            self.systick["rvr"] = v & 0xFFFFFF
        elif addr == 0xE000E018:
            self.systick["cvr"] = 0
            self.systick["csr"] &= ~(1 << 16)
        elif addr == 0xE000E100:
            self.enabled |= v
        elif addr == 0xE000E180:
            self.enabled &= ~v
        elif addr == 0xE000E200:
            self.pending |= v
        elif addr == 0xE000E280:
            self.pending &= ~v
            self.pending |= self.lines & v & self._level_lines()
        elif 0xE000E400 <= addr < 0xE000E420:
            i = addr - 0xE000E400
            for k in range(4):
                self.prio[i + k] = v >> 8 * k & 0xC0
        elif addr == 0xE000ED04:
            if v >> 26 & 1:
                self.pend_systick = True
            if v >> 25 & 1:
                self.pend_systick = False
            if v >> 28 & 1:
                self.pend_sv = True
            if v >> 27 & 1:
                self.pend_sv = False
        elif addr == 0xE000ED08:
            self.vtor = v & 0xFFFFFF80
        elif addr == 0xE000ED10:
            self.scr = v
        elif addr in (0xE000ED1C, 0xE000ED20):
            self.shpr[addr - 0xE000ED00] = v

    def _level_lines(self) -> int:
        return 0xFFFF_FFFF                                   # peripheral lines stay pending while high

    def advance(self, cycles: int) -> None:
        st = self.systick
        if not st["csr"] & 1 or not st["rvr"]:
            return
        n = cycles if st["csr"] >> 2 & 1 else cycles // 8
        cvr = st["cvr"] or st["rvr"] + 1
        if n >= cvr:
            n -= cvr
            st["cvr"] = st["rvr"] - n % (st["rvr"] + 1)
            st["csr"] |= 1 << 16
            if st["csr"] >> 1 & 1:
                self.pend_systick = True
        else:
            st["cvr"] = cvr - n

    def cycles_to_systick(self) -> int | None:
        st = self.systick
        if not st["csr"] & 1 or not st["rvr"]:
            return None
        cvr = st["cvr"] or st["rvr"] + 1
        return cvr if st["csr"] >> 2 & 1 else cvr * 8

    def next_exception(self) -> int | None:
        """The exception number to take now (16 + irq, 15 SysTick, 14 PendSV), by priority."""
        if not (self.pending & self.enabled or self.pend_sv or self.pend_systick):
            return None
        best = None
        cand = []
        if self.pend_sv:
            cand.append((self.shpr[0x20] >> 16 & 0xC0, 14))
        if self.pend_systick:
            cand.append((self.shpr[0x20] >> 24 & 0xC0, 15))
        p = self.pending & self.enabled
        for irq in range(32):
            if p >> irq & 1:
                cand.append((self.prio[irq], 16 + irq))
        if cand:
            best = min(cand)[1]
        return best

    def exception_priority(self, exc: int) -> int:
        if exc == 14:
            return self.shpr[0x20] >> 16 & 0xC0
        if exc == 15:
            return self.shpr[0x20] >> 24 & 0xC0
        return self.prio[exc - 16]

    def taken(self, exc: int) -> None:
        if exc == 14:
            self.pend_sv = False
        elif exc == 15:
            self.pend_systick = False
        else:
            self.pending &= ~(1 << (exc - 16))

    def returned(self, exc: int) -> None:
        """A peripheral line still high pends the interrupt again."""
        if exc >= 16 and self.lines >> (exc - 16) & 1:
            self.pending |= 1 << (exc - 16)


class Bus:
    """The STM32L051 peripherals at their addresses. `mem_read`/`mem_write` (set by the
    CPU side) reach RAM for DMA. `output_changed(port, pin, level)` reports outputs."""

    def __init__(self):
        self.wake = False
        self.cycles = 0
        self.nvic = Nvic(self)
        self.rcc, self.flash, self.pwr = Rcc(), Flash(), Pwr()
        self.syscfg = Syscfg()
        self.exti = Exti(self)
        self.gpio = {p: Gpio(p, self) for p in "ABCDH"}
        self.dma = Dma(self)
        self.spi1 = Spi(self)
        self.adc = Adc(self)
        self.tims = {0x40000000: Timer(self, IRQ_TIM2), 0x40001000: Timer(self, IRQ_TIM6),
                     0x40010800: Timer(self, IRQ_TIM21), 0x40011400: Timer(self, IRQ_TIM22)}
        self.usart1 = Usart(self)
        self.other = Regs()
        self.unknown: dict[int, int] = {}
        self.mem_read: Callable[[int, int], bytes] = lambda a, n: bytes(n)
        self.mem_write: Callable[[int, bytes], None] = lambda a, d: None
        self.listeners: list[Callable[[str, int, int], None]] = []
        self.gpio_sync: Callable[["Gpio"], None] | None = None   # called after a Gpio change (the CPU side)
        self._map = [
            (0x40021000, 0x400, self.rcc), (0x40022000, 0x400, self.flash), (0x40007000, 0x400, self.pwr),
            (0x40010000, 0x400, self.syscfg), (0x40010400, 0x400, self.exti), (0x40020000, 0x400, self.dma),
            (0x40013000, 0x400, self.spi1), (0x40012400, 0x400, self.adc), (0x40013800, 0x400, self.usart1),
        ] + [(a, 0x400, t) for a, t in self.tims.items()] + \
            [(0x50000000 + 0x400 * i, 0x400, self.gpio[p]) for i, p in enumerate("ABCD")] + \
            [(0x50001C00, 0x400, self.gpio["H"])]

    def _find(self, addr: int):
        pages = self.__dict__.get("_pages")
        if pages is None:                                    # every window is one 1 KiB page
            pages = self._pages = {base >> 10: (base, dev) for base, size, dev in self._map if size == 0x400}
        e = pages.get(addr >> 10)
        if e is not None:
            return e[1], addr - e[0]
        for base, size, dev in self._map:
            if base <= addr < base + size:
                return dev, addr - base
        return None, addr

    def read(self, addr: int, size: int) -> int:
        if addr >= 0xE0000000:
            v = self.nvic.read(addr & ~3)
            return v >> 8 * (addr & 3) & ((1 << 8 * size) - 1)
        dev, off = self._find(addr)
        if dev is None:
            self.unknown[addr] = self.unknown.get(addr, 0) + 1
            v = self.other.read(addr & ~3)
        else:
            v = dev.read(off & ~3)
        return v >> 8 * (addr & 3) & ((1 << 8 * size) - 1)

    def write(self, addr: int, size: int, value: int) -> None:
        if size < 4:                                         # byte/halfword writes: merge into the word
            word = addr & ~3
            old = self.read(word, 4) if addr < 0xE0000000 else self.nvic.read(word)
            sh = 8 * (addr & 3)
            mask = ((1 << 8 * size) - 1) << sh
            value = (old & ~mask) | (value << sh & mask)
            addr = word
        if addr >= 0xE0000000:
            self.nvic.write(addr, value)
            return
        dev, off = self._find(addr)
        if dev is None:
            self.unknown[addr] = self.unknown.get(addr, 0) + 1
            self.other.write(addr, value)
        else:
            dev.write(off, value)

    def output_changed(self, port: str, pin: int, level: int) -> None:
        for f in self.listeners:
            f(port, pin, level)

    def clock_hz(self) -> int:
        return self.rcc.clock_hz()

    def _running_tims(self) -> list:
        """The timers whose counter is enabled (CEN); kept until a CR1 is written (Timer.write)."""
        r = self.__dict__.get("_running")
        if r is None:
            r = self._running = [t for t in self.tims.values() if t.r.get(0x00, 0) & 1]
        return r

    def advance(self, cycles: int) -> None:
        self.cycles += cycles
        st = self.nvic.systick
        if st["csr"] & 1 and st["rvr"]:
            self.nvic.advance(cycles)
        for t in self._running_tims():
            t.advance(cycles)

    def cycles_to_next_event(self) -> int | None:
        best = self.nvic.cycles_to_systick() or None
        for t in self._running_tims():
            if t.r.get(0x0C, 0) & 1:
                x = t.cycles_to_update()
                if x and (best is None or x < best):
                    best = x
        return best
