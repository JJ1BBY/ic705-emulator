"""Memory map and peripheral bus of the RZ/A1H as used by the IC-705 firmware.

Addresses and register names were checked against the RZ/A1H hardware manual
(R01UH0403EJ0700).
No CPU emulator is imported here.
"""

from __future__ import annotations

import os
import struct

import collections
from dataclasses import dataclass, field
from typing import Callable

FLASH_BASE = 0x18000000          # SPI multi-I/O bus space 0 (SPIBSC, external address read mode)
FLASH_SIZE = 0x01000000          # 16 MiB with 3-byte addressing
RAM_BASE = 0x20000000            # large-capacity on-chip RAM
RAM_SIZE = 0x00A00000            # 10 MiB (RZ/A1H)
RESET_PC = FLASH_BASE            # where the boot ROM branches in serial-flash boot mode
RESET_CPSR = 0x1D3               # SVC mode, ARM state, IRQ/FIQ masked

# Peripheral windows (start, size, label). Every access inside is sent to the Bus.
PERIPHERAL_WINDOWS = [
    (0x3FE00000, 0x00200000, "SPIBSC / L2C-310"),
    (0xE8000000, 0x01000000, "E8xx_xxxx peripherals (RSPI, VDC5, ...)"),
    (0xFC000000, 0x02000000, "FCxx_xxxx peripherals (CPG, PORT, INTC, ...)"),
    (0xFFFF0000, 0x00010000, "high vectors / boot ROM"),
]

# A few register names, for readable logs (from the hardware manual).
REGISTER_NAMES = {
    0xFCFE0010: "CPG.FRQCR",
    0xFCFE0014: "CPG.FRQCR2",
    0xFCFE0408: "SYSCR3",
    0xFCFF1800: "RRAMKP",
    0x3FFFFF80: "L2C.reg15_power_ctrl",
    0x3FEFA000: "SPIBSC.CMNCR_0",
    0x3FEFA048: "SPIBSC.CMNSR_0",
    0xFCFE3200: "PORT.PPR0",
    0xFCFE7000: "PORT.PIBC0",
    0xFCFE043C: "STBCR10",
}


# Raise when a model change makes old snapshots behave differently (state
# layout, timing). Snapshots record it; emu_unicorn.run warns on a mismatch.
# 2: adaptive slices, MMIO via mmio_map, RSPI idle-poll time, A/D ladders idle.
# 3: SPIBSC flash erase/program/read, CMNCR mode tracking.
# 4: L2C-310 way operations complete at once.
# 5: SD host channel 0 (tools/rza1h/sdhi.py).
# 6: SSIF audio streams by DMA in continuous mode (tools/rza1h/ssif.py).
# 7: P2_9 follows the SSIF word select (the audio start-up waits for its edges);
#    DMA CHCTRL CLREND/CLRTC clear CHSTAT END/TC.
# 8: P5_5 / P5_1 (transmit requests, read as PTT/SEND) idle low; the panel
#    status carries a supply voltage. Older snapshots requested transmit all
#    the time (inhibited only by the low-voltage state).
# 9: P2_3 answers P2_2 (peers.ConfigHandshake; the 3 s time limit of the DSP/FPGA
#    configuration handshake at 0x2011D0F0 no longer runs out).
#    RSPI transfer time from SPBR / SPCMD0 BRDV (hardware manual 16.3.8) instead of
#    256 ticks per byte; MIN_FRAME_TICKS (800) stays as the emulator's interrupt floor.
# 10: the CPU front end looks at a waiting interrupt again soon after one was taken
#    (UnicornMachine.SHORT_SLICE; Gic.waiting), not only at the end of a long slice;
#    Rspi.MIN_FRAME_TICKS 800 -> 0 (the transfer time is the one from the bit rate).
# 11: RIIC1 target 0x35 (8-bit address 0x6A) answers register 1 = 0x00 (T-5). NOT a
#    value measured on the radio: the power-key state machine at 0x2001A438 retried the
#    read twice (1.1 s each) when it got 0xFF; with 0x00 it takes the success path. The
#    only result visible outside that state machine (RAM 0x203800C1) is 0 either way.
#    Revisit when the real value / timing is observed.
# 12: main's Rgpvg change (899cb9c) taken in: copies go to the position 0x0818 and the
#    copied extent is recorded (Rgpvg.copied); the drawn image is everything copied since
#    the surface was cleared. Rgpvg stays in Python (not in the C version).
# 13: DMA CHCTRL CLREN / SWRST also drop a receive waiting for its bytes (Dmac.pending: RSPI SPDR or
#    SD_BUF), as they stop the channel (hardware manual 9.4.7, 9.4.8, 9.7.11 (2)). The firmware stops
#    the RSPI3 receive DMA (ch 1) right after starting it; before 13 it stayed pending for ever.
# 14: the GPU model (Rgpvg) draws an image list when the FIFO command 0xD8000000 comes, into the destination
#    the FIFO set after the kick (0x0010 / 0x0014 / 0x0018), instead of at the kick into the last rectangle
#    operation's surface; images are drawn with any matrix (the GPS POSITION compass from 90 deg is turned by
#    quarter turns). New state: Rgpvg.pending_image (an image list waiting for 0xD8000000) can be in a
#    snapshot. Stock boot and the main screen draw the same as 13 (compare IDENTICAL, 2.4e9 / 3e8).
# 15 (C-2.10): the CPU, not a peripheral model: each RTOS thread's VFP registers are kept, as on the
#    radio. Unicorn ran every VFP instruction whatever CPACR said, and in Non-secure state with NSACR = 0
#    the firmware read CPACR as 0, so the RTOS switch (0x200057AC) never saved d0-d31 and all threads
#    shared them (the AICW settings title drawn with a broken pen position). Now NSACR.CP10 / CP11 = 1
#    (emu_unicorn/run.py _nsacr_vfp, also after loading an older snapshot) and Unicorn patch 0007 (a VFP
#    instruction is UNDEF while CPACR.cp10 is off; the run loops enter UNDEF, cexc_take_undef): the
#    RTOS's lazy VFP switch runs (UNDEF handler 0x200050DC -> 0x200054DC marks the thread). With the
#    PyPI Unicorn (no patch 0007) the VFP still never traps.
MODEL_VERSION = 15


@dataclass
class Access:
    pc: int
    kind: str          # "R" or "W"
    addr: int
    size: int
    value: int


def _new_bus() -> "Bus":
    return Bus.__new__(Bus)


def _new_gic() -> "Gic":
    return Gic.__new__(Gic)


def _new_ostm() -> "Ostm":
    return Ostm.__new__(Ostm)


def _new_mtu2() -> "Mtu2":
    return Mtu2.__new__(Mtu2)


def _new_scif() -> "Scif":
    return Scif.__new__(Scif)


def _new_rspi() -> "Rspi":
    return Rspi.__new__(Rspi)


def _new_ports() -> "Ports":
    return Ports.__new__(Ports)


def _new_dmac() -> "Dmac":
    return Dmac.__new__(Dmac)


@dataclass
class Bus:
    """Peripheral register space. Unknown registers behave as plain storage
    (a read returns the last value written, initially 0) and every access is
    counted and, up to `log_limit`, logged."""

    # the radio whose wiring this is, its register windows and the plain memory outside the chip (base, size);
    # another radio's bus class has its own (tools/rza1h/board.py)
    board = "ic705"
    windows = tuple(PERIPHERAL_WINDOWS)
    extra_ram = ()

    log_limit: int = 5000
    regs: dict[int, int] = field(default_factory=dict)
    log: list[Access] = field(default_factory=list)
    seen: collections.Counter = field(default_factory=collections.Counter)
    read_hooks: dict = field(default_factory=dict)
    write_hooks: dict = field(default_factory=dict)

    # virtual time in P0 clock ticks (the firmware assumes 32 MHz for OSTM)
    ticks: int = 0

    def __post_init__(self) -> None:
        self.gic = Gic(self)
        SpibscFlash(self)
        self.ostm = [Ostm(self, 0xFCFEC000, 134), Ostm(self, 0xFCFEC400, 135)]
        self.adc = Adc(self)
        self.mtu2 = Mtu2(self)
        self.ports = Ports(self)
        self.scif = [Scif(self, n) for n in range(5)]
        self.dmac = Dmac(self)
        from .peers import PanelLink
        self.panel = PanelLink(self, self.scif[3])
        from .peers import PanelHandshake
        self.panel_hs = PanelHandshake(self.ports, self.panel)
        from .peers import I2cBitBangPeer, I2cTargets
        # P1_0 / P1_1 are both GPIO (bit-banged) and RIIC0SCL / RIIC0SDA: one bus
        self.i2c_bus0 = I2cTargets()
        for dev in range(0x50, 0x54):                  # one 2 Mbit EEPROM, 16-bit addresses
            self.i2c_bus0.pointer_bytes[dev] = 2
        self.i2c1 = I2cBitBangPeer(self.ports, port=1, scl=0, sda=1, targets=self.i2c_bus0)
        self.riic0 = Riic(self, self.i2c_bus0)
        self.ensure_models()

    def __getstate__(self) -> dict:
        """The pickled state is the same with the Python and the C register space
        (tools/rza1h/rzabus.py): lookup caches are left out (they are rebuilt on
        use), and with the C space the registers are exported."""
        d = dict(self.__dict__)
        for k in ("_hit_cache", "_hit_count", "_hook_blocks", "_hook_count"):
            d.pop(k, None)
        cbus = d.pop("_cbus", None)
        if cbus is not None:
            for k in ("_get", "_put", "read", "write"):
                d.pop(k, None)
            cbus.sync_logs()
            d.pop("_tk", None)
            d["ticks"] = self.ticks
            d["log"], d["seen"] = self.log, self.seen
            d["regs"] = cbus.export_regs()
        return d

    def __reduce__(self):
        # the same pickle with the Python and the C register space (tools/rza1h/rzabus.py)
        return (_new_bus, (), self.__getstate__())

    def ensure_models(self) -> None:
        """Create models added after a snapshot was saved (a loaded snapshot
        has only the models of its time; see emu_unicorn.run.load_snapshot)."""
        if not hasattr(self, "ssif"):
            from .ssif import Ssif
            self.ssif = Ssif(self)                   # audio streams (sources/sinks set by the user)
            self.dmac.resume_streams()               # streams a snapshot started before this model
        if not getattr(self.ports, "ptt_idle_set", False):
            self.ports.ptt_idle()
        if (2, 9) not in self.ports.pull_downs:
            # P2_9 reads the word select (L/R clock) of the SSIF0 link; the
            # audio start-up (0x200FF07C) waits for its edges before it enables
            # the DMA, and only then turns on the CPU's audio processing
            # (0x20380874).
            self.ports.pull_downs[(2, 9)] = self.ssif.ws_level
        if (2, 3) not in self.ports.pull_downs:
            # P2_3 answers P2_2 (a DSP/FPGA configuration handshake; a guess): see
            # peers.ConfigHandshake. MODEL_VERSION 9.
            from .peers import ConfigHandshake
            self.ports.pull_downs[(2, 3)] = ConfigHandshake(self.ports).level
        if not hasattr(self, "sdhi"):
            from .sdhi import Sdhi
            self.sdhi = Sdhi(self)                   # SD host ch0, no card until insert()
        else:
            self.sdhi.plain_flags()
            if self.sdhi.card is not None:
                self.sdhi.card.reopen()
        if not hasattr(self, "l2c_ops"):
            # L2C-310 background operations by way (cache sync 0x730, invalidate
            # 0x77C, clean 0x7BC, clean and invalidate 0x7FC): the hardware clears
            # the way bits when done and the firmware polls for 0 (0x20125414,
            # before the flash is switched to SPI mode). There is no cache here,
            # so every operation is done at once.
            for off in (0x730, 0x77C, 0x7BC, 0x7FC):
                self.on_read(0x3FFFF000 + off, 4, lambda: 0)
            self.l2c_ops = True
        if not hasattr(self, "spibsc"):           # older snapshots: find the instance by its hook
            self.spibsc = self.write_hooks[SpibscFlash.BASE + 0x20][1].__self__
            self.write_hooks[SpibscFlash.BASE + 0x00] = (4, self.spibsc._cmncr)
        if not hasattr(self, "rspi"):
            self.rspi = [Rspi(self, n) for n in range(5)]
        if not hasattr(self, "vdc5"):
            self.vdc5 = Vdc5(self)
        if not hasattr(self, "gpu"):
            self.gpu = Rgpvg(self)
        if not hasattr(self, "riic1"):
            # RIIC1 (0xFCFEE400, TEI1-NAKI1 = 197-202): a second I2C bus;
            # the firmware starts transfers on it once the UI is up
            self.riic1 = Riic(self, channel=1)
            # MODEL_VERSION 11: 0x35 reg 1 = 0x00 (an assumption, see the note above)
            self.riic1.targets._mem(0x35)[1] = 0x00
        if not hasattr(self, "dspver") or getattr(self.dspver, "bus", None) is None:
            from .peers import DspVersionPeer
            self.dspver = DspVersionPeer(self)
            self.rspi[3].peer = self.dspver.byte
            self.ports.pull_downs[(7, 6)] = self.dspver.level      # P7_6 from the DSP
        if not hasattr(self, "dvdsp"):
            from .peers import DvDspPeer
            self.dvdsp = DvDspPeer(self)
            self.rspi[0].peer = self.dvdsp.byte
        if not self.rspi[0].__dict__.get("idle_poll_ticks"):
            self.rspi[0].idle_poll_ticks = 16_000           # 0.5 ms between idle DV DSP polls
        if not hasattr(self, "gps"):
            from .peers import GpsPeer
            self.gps = GpsPeer(self, self.scif[2])
        if not hasattr(self, "subcpu"):
            from .peers import SubCpuLink
            self.subcpu = SubCpuLink(self, self.scif[4])
        if not hasattr(self, "touch"):
            from .peers import TouchAdcPeer
            self.touch = TouchAdcPeer(self.ports)    # resistive panel on port 3
        # DSFR (deep standby cancel source flags): the IC-705 sleeps in deep
        # standby while "off"; model a power-on as a wake-up by a change on
        # P3_9 (bit13, RZ/A1H manual), which the start-up code at 0x2007BC44
        # reads. (POWER itself is P8_7, seen on the real radio; what P3_9 is is
        # not known: it never moved there.)
        self._put(0xFCFF1808, 2, 0x2000)
        if STB_PAIRS[0][1] not in self.read_hooks:
            _standby_acks(self)

        start = self.scif[3].base + 0x04             # SCBRR of the sub-CPU's link: the program sets it up before
        if start not in self.write_hooks:            # it asks any partner for its version
            self.on_write(start, 1, self._links_start)

    def _links_start(self, _v: int) -> None:
        if self.mem_read is not None and self.dspver.VERSIONS is None:        # (None: a bus without a CPU)
            self.learn_versions()

    def loaded(self) -> None:
        """After a snapshot is loaded and mem_read is set, before the registers move into C: one made before the
        versions came from the program, and after the program asked for them, gets them here (with C and without)."""
        dsp = self.__dict__.get("dspver")                                    # the IC-705 only
        if dsp is not None and dsp.VERSIONS is None and not dsp.booting and self.mem_read is not None:
            self.learn_versions()

    def learn_versions(self) -> None:
        """The partners take the versions the program in RAM wants (none is kept here: program_form.py)."""
        from .program_form import PROGRAM, PROGRAM_SPAN, ic705_versions
        if self.mem_read is None:
            raise RuntimeError("the versions come from the program, and this bus has no memory to read it from")
        self.versions_are(ic705_versions(bytes(self.mem_read(PROGRAM, PROGRAM_SPAN))))

    def versions_are(self, versions: dict[str, str]) -> None:
        """versions: "sub" (d.dd-xxx), "dsp", "fpga" and "dv" (d.dd)."""
        self.dspver.versions_are(versions["dsp"], versions["fpga"])
        self.dvdsp.VERSION = versions["dv"].encode("ascii") + b"-000"
        if hasattr(self.panel, "version_is"):        # (the real sub-CPU's firmware speaks for itself)
            self.panel.version_is(versions["sub"])

    # Memory access for bus masters (DMA). The CPU front end sets these to
    # functions that read/write its RAM; tools/rza1h stays emulator-free.
    mem_read: Callable[[int, int], bytes] | None = None
    mem_write: Callable[[int, bytes], None] | None = None

    def bus_read_bytes(self, addr: int, n: int) -> bytes:
        """A bus master reads n bytes at addr: memory, or registers outside the chip as they stand."""
        for base, size, _ in self.windows[len(PERIPHERAL_WINDOWS):]:
            if base <= addr < base + size:
                return b"".join(self._get(a, 4).to_bytes(4, "little") for a in range(addr, addr + n, 4))[:n]
        return self.mem_read(addr, n)

    def bus_write_bytes(self, addr: int, data: bytes) -> None:
        """A bus master writes `data` at `addr` (MMIO goes through the models)."""
        if 0xE8000000 <= addr < 0xE9000000 or 0xFC000000 <= addr < 0xFE000000:
            for i, b in enumerate(data):
                self.write(0, addr, 1, b)
        elif self.mem_write:
            self.mem_write(addr, data)

    def gate_touch(self, addr: int) -> None:
        """C-2.2-14: a model's state changed without a CPU access (a DMA, a card): the C version marks the
        gate over addr dirty so that update() runs; nothing to do here."""

    def advance(self, ticks: int) -> None:
        """Called by the CPU front end with elapsed P0 ticks."""
        self.ticks += ticks
        for t in self.ostm:
            t.update()
        self.mtu2.update()
        self._advance_rest()

    def _advance_rest(self) -> None:
        """The updates after OSTM and MTU2 (those two are in C with the C register space)."""
        self.panel.update()
        self.panel_hs.update()
        self.riic0.update()
        self.riic1.update()
        for sc in self.scif:
            sc.update()
        for r in self.rspi:
            r.update()
        self.dmac.complete_pending()
        self.dmac.update()
        self.vdc5.update()
        self.gpu.update()
        self.subcpu.update()
        self.gps.update()
        self.dspver.update()
        sd = self.__dict__.get("sdhi")
        if sd is not None:
            sd.update()

    def irq_line(self) -> bool:
        """True when the GIC would signal IRQ to the CPU."""
        return self.gic.irq_line()

    def next_event(self) -> int | None:
        """Earliest bus tick at which a timer, the display or the GPU will
        raise something by itself (None: nothing scheduled). The CPU front
        end uses it to run longer slices when the CPU is not touching
        peripherals, without delivering these interrupts late. Peripherals
        that are busy only because the CPU is driving them are not listed:
        the front end keeps slices short while the CPU accesses peripherals."""
        cands = [t.next_event() for t in self.ostm]
        cands.append(self.mtu2.next_event())
        cands.append(self._next_event_rest())
        cands = [c for c in cands if c is not None]
        return min(cands) if cands else None

    def _next_event_rest(self) -> int | None:
        cands = [self.vdc5.next_frame, self.gpu.next_event()]
        if "sdhi" in self.__dict__:
            cands.append(self.sdhi.next_event())
        cands.append(self.dmac.next_event())
        cands = [c for c in cands if c is not None]
        return min(cands) if cands else None

    # Hooks are keyed by register address and get the register's full width
    # (reg_width), so byte or halfword accesses to part of a register work.
    def on_read(self, addr: int, width: int, fn: Callable[[], int]) -> None:
        self.read_hooks[addr] = (width, fn)

    def on_write(self, addr: int, width: int, fn: Callable[[int], None]) -> None:
        """fn(new_register_value) runs after the write is stored."""
        self.write_hooks[addr] = (width, fn)

    def _overlapping(self, hooks: dict, addr: int, size: int):
        if not hooks:
            return
        blocks = self.__dict__.get("_hook_blocks")
        if blocks is None or self.__dict__.get("_hook_count") != len(self.read_hooks) + len(self.write_hooks):
            # 16-byte blocks that contain a hooked register (rebuilt when
            # hooks are added; registers are at most 4 bytes wide)
            blocks = {a >> 4 for a in self.read_hooks} | {a >> 4 for a in self.write_hooks}
            self._hook_blocks = blocks
            self._hook_count = len(self.read_hooks) + len(self.write_hooks)
        if (addr - 3) >> 4 not in blocks and (addr + size - 1) >> 4 not in blocks:
            return
        for reg in range(addr - 3, addr + size):
            h = hooks.get(reg)
            if h and reg < addr + size and addr < reg + h[0]:
                yield reg, h

    # Hooks that also see the access width, keyed by the exact address
    # (data registers whose behaviour depends on it, such as RSPI SPDR).
    def on_read_sized(self, addr: int, fn: Callable[[int], int]) -> None:
        self.__dict__.setdefault("sized_read_hooks", {})[addr] = fn

    def on_write_sized(self, addr: int, fn: Callable[[int, int], None]) -> None:
        self.__dict__.setdefault("sized_write_hooks", {})[addr] = fn

    def _regs_hit(self, hooks: dict, addr: int, size: int) -> tuple:
        """Hooked registers an access overlaps, cached per (hooks, addr, size).
        Only the register addresses are cached: the hook functions are looked
        up on every access, so replacing a hook needs no invalidation; adding
        or removing one (a change in the number of hooks) clears the cache."""
        d = self.__dict__
        n = len(self.read_hooks) + len(self.write_hooks)
        cache = d.get("_hit_cache")
        if cache is None or d.get("_hit_count") != n:
            cache = d["_hit_cache"] = {}
            d["_hit_count"] = n
        key = (hooks is self.read_hooks, addr, size)
        hit = cache.get(key)
        if hit is None:
            hit = cache[key] = tuple(reg for reg, _ in self._overlapping(hooks, addr, size))
        return hit

    def read(self, pc: int, addr: int, size: int) -> int:
        sized = self.__dict__.get("sized_read_hooks")
        if sized:
            fn = sized.get(addr)
            if fn is not None:
                self._put(addr, size, fn(size))
        hooks = self.read_hooks
        for reg in self._regs_hit(hooks, addr, size):
            width, fn = hooks[reg]
            self._put(reg, width, fn())
        value = self._get(addr, size)
        self._note_fast("R", pc, addr, size, value)
        return value

    def write(self, pc: int, addr: int, size: int, value: int) -> None:
        self._put(addr, size, value)
        if 0xFCFF0200 <= addr < 0xFCFF0330:            # MTU2: compare times may change
            self.mtu2.__dict__.pop("_due", None)
        sized = self.__dict__.get("sized_write_hooks")
        if sized:
            fn = sized.get(addr)
            if fn is not None:
                fn(value, size)
        hooks = self.write_hooks
        for reg in self._regs_hit(hooks, addr, size):
            width, fn = hooks[reg]
            fn(self._get(reg, width))
        self._note_fast("W", pc, addr, size, value)

    def _note_fast(self, kind: str, pc: int, addr: int, size: int, value: int) -> None:
        # same as _note, without building an Access once the log is full
        # (analysis scripts that patch _note get the slow path)
        if "_note" in self.__dict__ or len(self.log) < self.log_limit:
            self._note(Access(pc, kind, addr, size, value))
        else:
            self.seen[(kind, addr, size)] += 1

    def _get(self, addr: int, size: int) -> int:
        g = self.regs.get
        if size == 4:
            return g(addr, 0) | g(addr + 1, 0) << 8 | g(addr + 2, 0) << 16 | g(addr + 3, 0) << 24
        if size == 2:
            return g(addr, 0) | g(addr + 1, 0) << 8
        if size == 1:
            return g(addr, 0)
        return sum(g(addr + i, 0) << (8 * i) for i in range(size))

    def _put(self, addr: int, size: int, value: int) -> None:
        r = self.regs
        r[addr] = value & 0xFF
        for i in range(1, size):
            r[addr + i] = (value >> (8 * i)) & 0xFF

    def _note(self, a: Access) -> None:
        self.seen[(a.kind, a.addr, a.size)] += 1
        if len(self.log) < self.log_limit:
            self.log.append(a)


class SpibscFlash:
    """SPIBSC channel 0 in SPI operating ("manual") mode, with a serial NOR
    flash behind it. Registers (RZ/A1H manual, section 17): CMNCR +0x00 (bit31
    MD: 1 = SPI operating mode, bit24 SFDE: data swap), SMCR +0x20 (bit0 SPIE
    starts a transfer, bit1 SPIWE write data, bit2 SPIRE read data, bit8 SSLKP
    keep the chip select), SMCMR +0x24 (command in bits 23:16), SMADR +0x28,
    SMENR +0x30 (bit14 CDE command, bits 11:8 ADE address, bits 3:0 SPIDE data
    size: 8 = 1, 0xC = 2, 0xF = 4 bytes), SMRDR0 +0x38, SMWDR0 +0x40, CMNSR
    +0x48 (bit0 TEND). With SFDE = 1 the first byte on the bus is bits 7:0 of
    SMWDR0/SMRDR0 (memory order), with SFDE = 0 bits 31:24 (manual 17.5.4).
    Flash commands (generic serial NOR): 0x06/0x04 write enable/disable,
    0x05/0x01 read/write status, 0x02 page program (256-byte pages), 0xD8
    64 KiB block erase, 0x20 4 KiB and 0x52 32 KiB erase, 0x03 read. The
    firmware's updater uses 0x06, 0xD8, 0x02 (0x20069304, 0x200691A0).
    Erasing and programming take time: after an erase or a page program the
    status bit 0 (WIP) reads 1 for ERASE_S / PROGRAM_S seconds of emulated
    time (the firmware waits for it in a loop with interrupts on, 0x200690B0,
    while the flash is not memory-mapped). The values are typical figures of
    serial NOR flash data sheets (64 KiB erase 0.15 s, worst case about 2 s;
    page program 0.5 ms, worst case about 3 ms); the radio's part is not
    identified [G]. Set both to 0 for the old behaviour (no time). The flash
    contents are the CPU's view at 0x18000000 (Bus.mem_read/mem_write).
    `on_mode(manual: bool)` is called when MD changes (the CPU front end uses
    it to catch reads of the memory-mapped flash while it is not mapped)."""

    BASE = 0x3FEFA000
    FLASH = 0x18000000
    SIZE = 0x01000000
    ERASE = {0x20: 0x1000, 0x52: 0x8000, 0xD8: 0x10000}
    ERASE_S = {0x20: 0.045, 0x52: 0.12, 0xD8: 0.15}
    PROGRAM_S = 0.0005
    TICK_HZ = 32_000_000       # bus.ticks per second (P0)
    busy_until = 0             # bus tick until which WIP reads 1 (class default: older snapshots)

    def __init__(self, bus: Bus):
        self.bus = bus
        self.status = 0x40
        self.cmd = None
        self.addr = 0
        self.writes: list[tuple[str, int, int]] = []     # (kind, flash offset, length)
        bus.spibsc = self
        bus._put(self.BASE + 0x00, 4, 0x01000000)          # CMNCR: SFDE = 1 (initial value)
        bus.on_read(self.BASE + 0x48, 4, lambda: 0x00000001)     # CMNSR.TEND
        bus.on_write(self.BASE + 0x20, 4, self._smcr)
        bus.on_write(self.BASE + 0x00, 4, self._cmncr)

    on_mode = None
    manual = False
    config = 0                 # the configuration register (command 0x35), when the board gives one
    cmd = None                 # class defaults for instances from older snapshots
    addr = 0

    @property
    def log(self) -> list:
        return self.__dict__.setdefault("writes", [])

    def _cmncr(self, value: int) -> None:
        manual = bool(value >> 31 & 1)
        if manual != self.__dict__.get("manual", False):
            self.manual = manual
            if self.on_mode:
                self.on_mode(manual)

    def _data_bytes(self, word: int, n: int) -> bytes:
        sfde = self.bus._get(self.BASE + 0x00, 4) >> 24 & 1
        b = word.to_bytes(4, "little")
        return b[:n] if sfde else word.to_bytes(4, "big")[4 - n:]

    def _smcr(self, value: int) -> None:
        if not value & 1:
            return
        enr = self.bus._get(self.BASE + 0x30, 4)
        if enr >> 14 & 1:                                   # a command starts
            self.cmd = (self.bus._get(self.BASE + 0x24, 4) >> 16) & 0xFF
            if enr >> 8 & 0xF:
                self.addr = self.bus._get(self.BASE + 0x28, 4) & (self.SIZE - 1)
            cmd = self.cmd
            if cmd == 0x06:            # write enable
                self.status |= 0x02
            elif cmd == 0x04:          # write disable
                self.status &= ~0x02
            elif cmd == 0x01:          # write status register
                self.status = (self.bus._get(self.BASE + 0x40, 1) & 0xFC) | (self.status & 0x01)
            elif cmd in self.ERASE and self.status & 0x02:
                size = self.ERASE[cmd]
                start = self.addr & ~(size - 1)
                if self.bus.mem_write:
                    self.bus.mem_write(self.FLASH + start, bytes([0xFF]) * size)
                self.log.append(("erase", start, size))
                self.status &= ~0x02
                self.busy_until = self.bus.ticks + int(self.ERASE_S[cmd] * self.TICK_HZ)
        n = {0x8: 1, 0xC: 2, 0xF: 4}.get(enr & 0xF, 0)
        if n and value & 0x02 and self.cmd == 0x02 and self.status & 0x02 and self.bus.mem_read:
            data = self._data_bytes(self.bus._get(self.BASE + 0x40, 4), n)
            for b in data:                                  # NOR: bits only go 1 -> 0
                a = self.FLASH + self.addr
                old = self.bus.mem_read(a, 1)[0]
                self.bus.mem_write(a, bytes([old & b]))
                self.addr = (self.addr & ~0xFF) | ((self.addr + 1) & 0xFF)   # wrap in the page
            self.log.append(("program", self.addr - n & (self.SIZE - 1), n))
        busy = 1 if self.bus.ticks < self.busy_until else 0
        reply = (self.status | busy) * 0x01010101 if self.cmd == 0x05 else self.config * 0x01010101 if self.cmd == 0x35 else 0
        if n and value & 0x04 and self.cmd in (0x03, 0x0B) and self.bus.mem_read:
            data = self.bus.mem_read(self.FLASH + self.addr, n)
            self.addr += n
            swap = self.bus._get(self.BASE, 4) >> 24 & 1
            reply = int.from_bytes(data + bytes(4 - n), "little") if swap else int.from_bytes(data, "big")
        self.bus._put(self.BASE + 0x38, 4, reply)
        if not value >> 8 & 1:                              # chip select released
            if self.cmd == 0x02:
                self.status &= ~0x02
                self.busy_until = self.bus.ticks + int(self.PROGRAM_S * self.TICK_HZ)
            self.cmd = None if self.cmd != 0x05 else self.cmd


class Gic:
    """Arm GIC as used by the RZ/A1H INTC (addresses from the RZ/A1H manual).
    Distributor 0xE8201000: ICDDCR +0x000, ICDISERn +0x100, ICDICERn +0x180, ICDSGIR +0xF00,
    ICDISPRn +0x200, ICDICPRn +0x280, ICDABRn +0x300 (active), ICDIPRn +0x400 (one byte per ID).
    CPU interface 0xE8202000: ICCICR +0x00, ICCPMR +0x04, ICCIAR +0x0C,
    ICCEOIR +0x10, ICCRPR +0x14, ICCHPIR +0x18.
    Modelled: enable/pending/active sets, priority mask, acknowledge/EOI.
    Not modelled: preemption by priority, binary point, targets, security."""

    DIST = 0xE8201000
    CPU = 0xE8202000
    SPURIOUS = 1023
    NUM_IDS = 587

    def __init__(self, bus: Bus):
        self.bus = bus
        self.enabled: set[int] = set()
        self.pending: set[int] = set()
        self.active: list[int] = []
        words = (self.NUM_IDS + 31) // 32
        for n in range(words):
            bus.on_write(self.DIST + 0x100 + 4 * n, 4, lambda v, n=n: self._set(self.enabled, n, v))
            bus.on_write(self.DIST + 0x180 + 4 * n, 4, lambda v, n=n: self._clear(self.enabled, n, v))
            bus.on_write(self.DIST + 0x200 + 4 * n, 4, lambda v, n=n: self._set(self.pending, n, v))
            bus.on_write(self.DIST + 0x280 + 4 * n, 4, lambda v, n=n: self._clear(self.pending, n, v))
            for off in (0x100, 0x180):
                bus.on_read(self.DIST + off + 4 * n, 4, lambda n=n: self._bits(self.enabled, n))
            for off in (0x200, 0x280):
                bus.on_read(self.DIST + off + 4 * n, 4, lambda n=n: self._bits(self.pending, n))
            # ICDABRn: active bits. The firmware's IRQ entry (0x200051C8) reads
            # ICDABR0 bit 0 to tell SGI 0 from a spurious ID 0.
            bus.on_read(self.DIST + 0x300 + 4 * n, 4, lambda n=n: self._bits(set(self.active), n))
        bus.on_write(self.DIST + 0xF00, 4, self._sgi)        # ICDSGIR
        bus.on_read(self.CPU + 0x0C, 4, self._acknowledge)
        bus.on_write(self.CPU + 0x10, 4, self._eoi)
        bus.on_read(self.CPU + 0x18, 4, lambda: self._best() or self.SPURIOUS)
        bus.on_read(self.CPU + 0x14, 4, lambda: self._prio(self.active[-1]) if self.active else 0xFF)
        self.acks = collections.Counter()
        self.trace: list[tuple] = []      # (ticks, event, id) for debugging

    @staticmethod
    def _set(s: set, n: int, v: int) -> None:
        s.update(32 * n + b for b in range(32) if v >> b & 1)

    @staticmethod
    def _clear(s: set, n: int, v: int) -> None:
        s.difference_update(32 * n + b for b in range(32) if v >> b & 1)

    @staticmethod
    def _bits(s: set, n: int) -> int:
        return sum(1 << b for b in range(32) if 32 * n + b in s)

    def _prio(self, irq: int) -> int:
        return self.bus._get(self.DIST + 0x400 + irq, 1)

    def _ready(self) -> list[int]:
        if not (self.bus._get(self.DIST, 4) & 1 and self.bus._get(self.CPU, 4) & 1):
            return []
        pmr = self.bus._get(self.CPU + 0x04, 4) & 0xFF
        running = self._prio(self.active[-1]) if self.active else 0x100
        return [i for i in self.pending & self.enabled
                if self._prio(i) < pmr and self._prio(i) < running]

    def _best(self) -> int | None:
        ready = self._ready()
        return min(ready, key=lambda i: (self._prio(i), i)) if ready else None

    def _sgi(self, value: int) -> None:
        """ICDSGIR: software generated interrupt. Single core: any target that
        includes CPU0 (filter 0 with bit 16 set, or filter 2 = self) pends it.
        The RTOS uses SGI 0 to request a task switch (0x202D543C)."""
        filt = (value >> 24) & 3
        if filt == 2 or (filt == 0 and value & 0x10000) or filt == 1:
            self.raise_irq(value & 0xF)

    def raise_irq(self, irq: int) -> None:
        if irq not in self.pending:
            self.trace.append((self.bus.ticks, 'raise', irq))
        self.pending.add(irq)

    def __reduce__(self):
        return (_new_gic, (), dict(self.__dict__))

    def irq_line(self) -> bool:
        return bool(self._ready())

    def waiting(self) -> bool:
        """T-3: an enabled pending interrupt below PMR that irq_line does not show only because of
        the running priority (a handler is active): the CPU would take it right after the EOI."""
        if not (self.bus._get(self.DIST, 4) & 1 and self.bus._get(self.CPU, 4) & 1):
            return False
        pmr = self.bus._get(self.CPU + 0x04, 4) & 0xFF
        return any(self._prio(i) < pmr for i in self.pending & self.enabled)

    # Used by the models instead of reading `active` / `enabled` themselves, so that
    # the C version of the GIC (tools/rza1h/rzabus.py) can answer.
    def is_active(self, irq: int) -> bool:
        return irq in self.active

    def is_enabled(self, irq: int) -> bool:
        return irq in self.enabled

    def _acknowledge(self) -> int:
        irq = self._best()
        if irq is None:
            return self.SPURIOUS
        self.pending.discard(irq)
        self.active.append(irq)
        self.acks[irq] += 1
        self.trace.append((self.bus.ticks, 'ack', irq))
        return irq

    def _eoi(self, value: int) -> None:
        irq = value & 0x3FF
        self.trace.append((self.bus.ticks, 'eoi', irq))
        if irq in self.active:
            self.active.remove(irq)


class Ostm:
    """OS timer channel (RZ/A1H manual, OSTM). Registers from <base>:
    CMP +0x00, CNT +0x04, TE +0x10, TS +0x14, TT +0x18, CTL +0x20.
    CTL bit1 MD1: 0 interval mode (counts down from CMP), 1 free-running
    comparison mode (counts up from 0). CTL bit0 MD0: interrupt also at the
    start of counting. Time comes from Bus.ticks; each CNT read also advances
    time a little so polling loops make progress.
    Interrupt (OSTMnTINT, edge, GIC ID 134 / 135): in interval mode one per
    period of CMP + 1 ticks. Free-running compare interrupts are not modelled."""

    READ_STEP = 1           # one P0 tick per CNT read (a polling loop iteration is a few instructions)

    def __init__(self, bus: Bus, base: int, irq_id: int):
        self.bus = bus
        self.base = base
        self.irq_id = irq_id
        self.running = False
        self.start = 0
        self.periods_signalled = 0
        bus.on_write(base + 0x14, 1, self._start)
        bus.on_write(base + 0x18, 1, self._stop)
        bus.on_read(base + 0x04, 4, self._cnt)
        bus.on_read(base + 0x10, 1, lambda: 1 if self.running else 0)

    def __reduce__(self):
        return (_new_ostm, (), dict(self.__dict__))

    def _start(self, value: int) -> None:
        if value & 1:
            self.running = True
            self.start = self.bus.ticks
            self.periods_signalled = 0
            if self.bus._get(self.base + 0x20, 1) & 0x01:
                self.bus.gic.raise_irq(self.irq_id)

    def update(self) -> None:
        """Raise one edge interrupt for every interval period that has passed."""
        if not self.running or self.bus._get(self.base + 0x20, 1) & 0x02:
            return
        period = self.bus._get(self.base + 0x00, 4) + 1
        periods = (self.bus.ticks - self.start) // period
        if periods > self.periods_signalled:
            self.periods_signalled = periods
            self.bus.gic.raise_irq(self.irq_id)

    def _stop(self, value: int) -> None:
        if value & 1:
            self.running = False

    def next_event(self) -> int | None:
        if not self.running or self.bus._get(self.base + 0x20, 1) & 0x02:
            return None
        period = self.bus._get(self.base + 0x00, 4) + 1
        return self.start + (self.periods_signalled + 1) * period

    def _cnt(self) -> int:
        if not self.running:
            return 0
        self.bus.ticks += self.READ_STEP
        elapsed = self.bus.ticks - self.start
        free_run = self.bus._get(self.base + 0x20, 1) & 0x02
        if free_run:
            return elapsed & 0xFFFFFFFF
        cmp = self.bus._get(self.base + 0x00, 4) or 1
        return (cmp - elapsed % (cmp + 1)) & 0xFFFFFFFF


class Mtu2:
    """MTU2 channels 0, 3 and 4, compare matches A-D (RZ/A1H manual, MTU2).
    TSTR 0xFCFF0280 (bit0 CST0, bit6 CST3, bit7 CST4). Per channel: TCR (TPSC bits 2:0 =
    P0/1, /4, /16, /64, /256, /1024; CCLR bits 7:5 = 001 clear on TGRA),
    TIER (bits 0-3 TGIEA-D), TSR (bits 0-3 TGFA-D), TCNT, TGRA-TGRD.
    GIC IDs: TGI0A-D = 139-142, TGI3A-D = 154-157, TGI4A-D = 159-162, level:
    asserted while the flag and its enable are both 1. The firmware uses A as
    a periodic tick (advancing TGRA each time), 4C as a one-shot timeout, and
    0B as a polled timeout (0x20006008 sets TGRB_0 = TCNT_0 + t, then the
    caller polls TSR_0 bit1)."""

    TSTR = 0xFCFF0280
    PRESCALE = (1, 4, 16, 64, 256, 1024)
    #   ch: (cst_bit, TCR, TIER, TSR, TCNT, (TGRA, TGRB, TGRC, TGRD), first irq)
    CH = {0: (0, 0xFCFF0300, 0xFCFF0304, 0xFCFF0305, 0xFCFF0306,
              (0xFCFF0308, 0xFCFF030A, 0xFCFF030C, 0xFCFF030E), 139),
          3: (6, 0xFCFF0200, 0xFCFF0208, 0xFCFF022C, 0xFCFF0210,
              (0xFCFF0218, 0xFCFF021A, 0xFCFF0224, 0xFCFF0226), 154),
          4: (7, 0xFCFF0201, 0xFCFF0209, 0xFCFF022D, 0xFCFF0212,
              (0xFCFF021C, 0xFCFF021E, 0xFCFF0228, 0xFCFF022A), 159)}

    # channel 0 also has compare E and F (TGRE_0 0xFCFF0320, TGRF_0 0xFCFF0322)
    # with flags TGFE/TGFF in TSR2_0 0xFCFF0325 bits 0/1, enables in TIER2_0
    # 0xFCFF0324, interrupts TGI0E/TGI0F = 144/145 (manual); the firmware
    # uses F as another polled timeout (0x20006188)
    EXTRA = {0: ((0xFCFF0320, 0), (0xFCFF0322, 1))}
    TSR2, TIER2, EXTRA_IRQ = 0xFCFF0325, 0xFCFF0324, 144

    def __init__(self, bus: Bus):
        self.bus = bus
        self.running: set[int] = set()
        self.tcnt: dict[int, int] = {}       # TCNT at `stamp`
        self.stamp: dict[int, int] = {}      # bus.ticks when tcnt was valid
        for ch, (_, _, _, tsr, tcnt, tgrs, _) in self.CH.items():
            bus._put(tsr, 1, 0xC0)
            for tgr in tgrs:
                bus._put(tgr, 2, 0xFFFF)
            bus.on_read(tcnt, 2, lambda ch=ch: self._sync(ch))
        bus.on_write(self.TSTR, 1, self._tstr)

    def __reduce__(self):
        # sorted: the same bytes whatever the history (and with the C version, rzabus.py)
        d = dict(self.__dict__)
        d["running"] = sorted(self.running)
        d["tcnt"] = dict(sorted(self.tcnt.items()))
        d["stamp"] = dict(sorted(self.stamp.items()))
        return (_new_mtu2, (), d)

    def __setstate__(self, state: dict) -> None:
        state = dict(state)
        state["running"] = set(state.get("running", ()))
        self.__dict__.update(state)

    def _tstr(self, value: int) -> None:
        for ch, (bit, _, _, _, tcnt, _, _) in self.CH.items():
            on = bool(value >> bit & 1)
            if on and ch not in self.running:
                self.running.add(ch)
                self.tcnt[ch] = self.bus._get(tcnt, 2)
                self.stamp[ch] = self.bus.ticks
            elif not on and ch in self.running:
                self._sync(ch)
                self.running.discard(ch)

    def _sync(self, ch: int) -> int:
        """Advance channel `ch` to bus.ticks; set TGFx for every TGRx passed."""
        _, tcr, _, tsr, tcnt_reg, tgrs, _ = self.CH[ch]
        if ch not in self.running:
            return self.bus._get(tcnt_reg, 2)
        tcr_v = self.bus._get(tcr, 1)
        prescale = self.PRESCALE[min(tcr_v & 7, 5)]
        steps = (self.bus.ticks - self.stamp[ch]) // prescale
        if steps <= 0:
            return self.tcnt[ch]
        self.stamp[ch] += steps * prescale
        clear_on_a = (tcr_v >> 5) & 7 == 1
        modulus = self.bus._get(tgrs[0], 2) + 1 if clear_on_a else 0x10000
        cur = self.tcnt[ch] % modulus
        flags = self.bus._get(tsr, 1)
        for i, tgr in enumerate(tgrs):
            top = self.bus._get(tgr, 2)
            if top >= modulus:
                continue
            dist = (top - cur) % modulus or modulus      # counts until TCNT == TGRx
            if steps >= dist:
                flags |= 1 << i
        self.bus._put(tsr, 1, flags)
        self.__dict__["_pend"] = None
        if ch in self.EXTRA:
            f2 = self.bus._get(self.TSR2, 1)
            for tgr, bit in self.EXTRA[ch]:
                top = self.bus._get(tgr, 2)
                if top < modulus and steps >= ((top - cur) % modulus or modulus):
                    f2 |= 1 << bit
            self.bus._put(self.TSR2, 1, f2)
        self.tcnt[ch] = (cur + steps) % modulus
        self.bus._put(tcnt_reg, 2, self.tcnt[ch])
        return self.tcnt[ch]

    def _next_match(self, ch: int) -> int:
        """Earliest tick at which channel ch reaches any TGR (enabled or not)."""
        _, tcr, _, _, _, tgrs, _ = self.CH[ch]
        tcr_v = self.bus._get(tcr, 1)
        prescale = self.PRESCALE[min(tcr_v & 7, 5)]
        modulus = self.bus._get(tgrs[0], 2) + 1 if (tcr_v >> 5) & 7 == 1 else 0x10000
        cur = self.tcnt[ch] % modulus
        tops = [self.bus._get(t, 2) for t in tgrs] + [self.bus._get(t, 2) for t, _ in self.EXTRA.get(ch, ())]
        dists = [(top - cur) % modulus or modulus for top in tops if top < modulus] or [modulus]
        return self.stamp[ch] + min(dists) * prescale

    def next_event(self) -> int | None:
        """Tick of the next compare match whose interrupt is enabled."""
        best = None
        for ch in self.running:
            _, tcr, tier, tsr, _, tgrs, _ = self.CH[ch]
            tcr_v = self.bus._get(tcr, 1)
            prescale = self.PRESCALE[min(tcr_v & 7, 5)]
            modulus = self.bus._get(tgrs[0], 2) + 1 if (tcr_v >> 5) & 7 == 1 else 0x10000
            cur = self.tcnt[ch] % modulus
            regs = [(tgr, self.bus._get(tier, 1) >> i & 1) for i, tgr in enumerate(tgrs)]
            if ch in self.EXTRA:
                regs += [(tgr, self.bus._get(self.TIER2, 1) >> bit & 1) for tgr, bit in self.EXTRA[ch]]
            for tgr, enabled in regs:
                top = self.bus._get(tgr, 2)
                if not enabled or top >= modulus:
                    continue
                dist = (top - cur) % modulus or modulus
                t = self.stamp[ch] + dist * prescale
                best = t if best is None else min(best, t)
        return best

    def update(self) -> None:
        d = self.__dict__
        due = d.get("_due")
        if due is None:                 # cleared by Bus.write on any MTU2 register write
            due = d["_due"] = {}
            d["_pend"] = None
        for ch in self.running:
            # resynchronise only when a compare match may have happened
            if self.bus.ticks >= due.get(ch, 0):
                self._sync(ch)
                due[ch] = self._next_match(ch)
        pend = d.get("_pend")
        if pend is None:                # flags or enables changed: list the level IRQs
            pend = []
            p2 = self.bus._get(self.TSR2, 1) & self.bus._get(self.TIER2, 1) & 0x03
            pend += [self.EXTRA_IRQ + i for i in range(2) if p2 >> i & 1]
            for ch, (_, _, tier, tsr, _, _, irq0) in self.CH.items():
                p = self.bus._get(tsr, 1) & self.bus._get(tier, 1) & 0x0F
                pend += [irq0 + i for i in range(4) if p >> i & 1]
            d["_pend"] = pend
        gic = self.bus.gic
        for irq in pend:
            if not gic.is_active(irq):
                gic.raise_irq(irq)


class Dmac:
    """DMA controller, register set 0 only (RZ/A1H manual, DMAC).
    Channel n registers at 0xE8200000 + 0x40 * n (n < 8) or 0xE8200400 +
    0x40 * (n - 8): N0SA +0x00, N0DA +0x04, N0TB +0x08, CHSTAT +0x24
    (bit5 END, bit6 TC), CHCTRL +0x28 (bit0 SETEN, bit3 SWRST, bit5 CLREND,
    bit6 CLRTC; command bits, read as 0 -
    the DMA-end ISR does CHCTRL |= 0x62), CHCFG +0x2C.
    On SETEN the whole N0TB bytes are copied at once (source from RAM,
    destination RAM or a peripheral register such as an SCIF TDR), END is set
    and DMAINTn (GIC ID 41 + n) is raised. Request sources and transfer
    sizes other than bytes are not modelled."""

    TRIM = 1024

    def _trim(self) -> None:
        """Dmac.transfers is a record for tools (c215check, rzabus's DMAC_FAST_CHECK). Unless
        IC705_KEEP_DMA=1 or IC705_C_DMAC_FAST_CHECK=1, only the last transfer is kept once there
        are TRIM: kept whole it grew every machine for as long as it ran (2026-12-18). Emptied in
        place: it stays the same list (rzabus checks its type)."""
        tr = self.transfers
        if len(tr) > self.TRIM and os.environ.get("IC705_KEEP_DMA") != "1" \
                and os.environ.get("IC705_C_DMAC_FAST_CHECK") != "1":
            del tr[:-1]

    def __init__(self, bus: Bus):
        self.bus = bus
        self.transfers: list[tuple[int, int, int, bytes]] = []
        for n in range(16):
            base = (0xE8200000 + 0x40 * n) if n < 8 else (0xE8200400 + 0x40 * (n - 8))
            bus.on_write(base + 0x28, 4, lambda v, n=n, base=base: self._ctrl(n, base, v))
            bus.on_read(base + 0x28, 4, lambda: 0)          # command bits read as 0

    def __reduce__(self):
        # the same pickle (and key order) with the C version (tools/rza1h/rzabus.py, C-2.3)
        return (_new_dmac, (), dict(sorted(self.__dict__.items())))

    # C-2.9: the gate of complete_pending in the C bus (tools/rza1h/rzabus.py) covers only this address,
    # which no CPU access reaches; a new entry of `pending` touches it (complete_pending does nothing
    # while `pending` is empty, and is retried every slice while it is not)
    PENDING_GATE = 0xFFFFFFF0

    def _pending_added(self) -> None:
        self.bus.gate_touch(self.PENDING_GATE)

    never = ()            # channels whose external request never comes: started, they wait for ever

    def _ctrl(self, n: int, base: int, v: int) -> None:
        if v & 0x0A:                                     # CLREN / SWRST: a stream stops
            self.__dict__.setdefault("streams", {}).pop(n, None)
            # and so does a receive waiting for its bytes (MODEL_VERSION 13): CLREN / SWRST clear EN
            # (hardware manual 9.4.7 CHSTAT_n EN, 9.4.8 CHCTRL_n CLREN "Stops the DMA transfer",
            # 9.7.11 (2) Transfer Stop). The firmware starts the RSPI3 receive DMA (ch 1, 524280
            # bytes) and stops it 417 ticks later (0x2011D018: CHCTRL |= 0x62); before 13 the
            # stopped receive stayed in `pending` and complete_pending looked at it every slice.
            pend = self.__dict__.get("pending")
            if pend:
                pend.pop(n, None)
        if v & 0x08:                                     # SWRST: clear status
            self.bus._put(base + 0x24, 4, 0)
        if v & 0x60:                                     # CLREND (bit5) / CLRTC (bit6)
            self.bus._put(base + 0x24, 4, self.bus._get(base + 0x24, 4) & ~(v & 0x60))
        if not v & 0x01 or self.bus.mem_read is None or n in self.never:   # SETEN
            return
        src = self.bus._get(base + 0x00, 4)
        dst = self.bus._get(base + 0x04, 4)
        count = self.bus._get(base + 0x08, 4)
        from .ssif import channel_of
        if (channel_of(src) is not None or channel_of(dst) is not None) and "ssif" in self.bus.__dict__:
            # SSIF audio in continuous mode: transfers happen at the audio rate (update())
            self.__dict__.setdefault("streams", {})[n] = {
                "base": base, "set": 0, "due": self.bus.ticks + self.bus.ssif.frame_ticks(self.bus.ssif.frames_in(count))}
            return
        if 0xE800C804 <= src < 0xE800F000 and (src - 0xE800C804) % 0x800 == 0:
            # receive DMA from an RSPI SPDR: the bytes exist
            # only after the transmit DMA (started later) has clocked them,
            # so the transfer waits until the channel's FIFO holds `count`
            if not hasattr(self, "pending"):
                self.pending = {}
            self.pending[n] = (base, src, dst, count)
            self._pending_added()
            return
        if 0xE804E000 <= src < 0xE804E100 and "sdhi" in self.bus.__dict__:
            # SD_BUF of the SD host (0xE804E000 in 64-byte DMA mode, or SD_BUF0):
            # the block exists only after the read command, so wait for it
            if not hasattr(self, "pending"):
                self.pending = {}
            self.pending[n] = (base, src, dst, count)
            self._pending_added()
            return
        if 0xE804E000 <= dst < 0xE804E100 and "sdhi" in self.bus.__dict__:
            data = bytes(self.bus.mem_read(src, count))
            self.bus.sdhi.dma_write(data)
            self.transfers.append((n, src, dst, data))
            self._trim()
            self.bus._put(base + 0x24, 4, 0x20)          # END
            self.bus.gic.raise_irq(41 + n)
            return
        data = bytes(self.bus.bus_read_bytes(src, count))
        if 0xFCFE3000 <= dst < 0xFCFE4000:              # a port register (PSR3 for the touch
            for i in range(0, count - 3, 4):            # A/D bit-bang, 0x2008CF64): fixed address,
                self.bus.write(0, dst, 4, int.from_bytes(data[i:i + 4], "little"))   # 32-bit words
        elif 0xE8000000 <= dst < 0xE9000000:            # fixed peripheral register
            for b in data:
                self.bus.write(0, dst, 1, b)
        else:
            self.bus.bus_write_bytes(dst, data)
        self.transfers.append((n, src, dst, data))
        self._trim()
        self.bus._put(base + 0x24, 4, 0x20)              # END
        self.bus.gic.raise_irq(41 + n)
        self.complete_pending()

    # Continuous mode (CHCFG REN = 1, RSW = 1): register sets Next0 (+0x00..+0x08)
    # and Next1 (+0x0C..+0x14) are used alternately; after each set the
    # selected set (CHCFG RSEL bit28, CHSTAT SR bit7) switches and the current
    # registers CRSA/CRDA/CRTB (+0x18..+0x20) show the set now in progress.
    # The end interrupt is raised only when CHCFG DEM (bit24) is 0.
    def update(self) -> None:
        streams = self.__dict__.get("streams")
        if not streams:
            return
        for n, st in list(streams.items()):
            while self.bus.ticks >= st["due"]:
                if not self._frame(n, st, streams):
                    break

    def _frame(self, n: int, st: dict, streams: dict) -> bool:
        """One register set of continuous stream n (C-2.3: split out of update(), the same steps).
        False when the stream ended (REN = 0)."""
        bus, ssif = self.bus, self.bus.ssif
        base = st["base"]
        off = 0x0C if st["set"] else 0x00
        src = bus._get(base + off, 4)
        dst = bus._get(base + off + 4, 4)
        count = bus._get(base + off + 8, 4)
        rx = channel_of_safe(src)
        tx = channel_of_safe(dst)
        if rx is not None:
            bus.mem_write(dst, ssif.rx_bytes(rx, count))
        elif tx is not None:
            ssif.tx_bytes(tx, bytes(bus.mem_read(src, count)))
        cfg = bus._get(base + 0x2C, 4)
        st["set"] ^= 1 if cfg >> 29 & 1 else 0           # RSW: switch sets
        bus._put(base + 0x2C, 4, (cfg & ~(1 << 28)) | (st["set"] << 28))
        nxt = 0x0C if st["set"] else 0x00
        for k in range(3):                              # current registers
            bus._put(base + 0x18 + 4 * k, 4, bus._get(base + nxt + 4 * k, 4))
        stat = (bus._get(base + 0x24, 4) & ~0x80) | (st["set"] << 7) | 0x40 | 0x01
        if not cfg >> 24 & 1:
            stat |= 0x20
            bus.gic.raise_irq(41 + n)
        bus._put(base + 0x24, 4, stat)
        if not cfg >> 30 & 1:                           # REN = 0: one set only
            del streams[n]
            return False
        st["due"] += ssif.frame_ticks(ssif.frames_in(count))
        return True

    def resume_streams(self) -> None:
        """Start the continuous SSIF transfers of channels already enabled
        (CHCTRL SETEN written before this model existed)."""
        streams = self.__dict__.setdefault("streams", {})
        for n in range(16):
            base = (0xE8200000 + 0x40 * n) if n < 8 else (0xE8200400 + 0x40 * (n - 8))
            src, dst = self.bus._get(base, 4), self.bus._get(base + 4, 4)
            cfg = self.bus._get(base + 0x2C, 4)
            if cfg >> 30 & 1 and (channel_of_safe(src) is not None or channel_of_safe(dst) is not None):
                count = self.bus._get(base + 0x08, 4)
                streams.setdefault(n, {"base": base, "set": 0,
                                       "due": self.bus.ticks + self.bus.ssif.frame_ticks(self.bus.ssif.frames_in(count))})

    def next_event(self):
        streams = self.__dict__.get("streams")
        return min((st["due"] for st in streams.values()), default=None) if streams else None

    def complete_pending(self) -> None:
        """Finish receive DMAs from an RSPI SPDR whose bytes
        have arrived (see _ctrl)."""
        for n, (base, src, dst, count) in list(getattr(self, "pending", {}).items()):
            if 0xE804E000 <= src < 0xE804E100:
                data = self.bus.sdhi.dma_read(count)
                if data is None:
                    continue
                del self.pending[n]
            else:
                ch = (src - 0xE800C804) // 0x800
                r = self.bus.rspi[ch]
                if len(r.rx) < count:
                    continue
                del self.pending[n]
                data = bytes(r.rx[:count]); del r.rx[:count]
            self.bus.bus_write_bytes(dst, data)
            self.transfers.append((n, src, dst, data))
            self._trim()
            self.bus._put(base + 0x24, 4, 0x20)          # END
            self.bus.gic.raise_irq(41 + n)


def channel_of_safe(addr: int):
    from .ssif import channel_of
    return channel_of(addr)


class Rspi:
    """Renesas SPI (RSPI) channel n as a master, byte access only (RZ/A1H
    manual, RSPI). Base 0xE800C800 + 0x800 n: SPCR +0x00 (bit7 SPRIE, bit6
    SPE, bit5 SPTIE, bit3 MSTR), SPSR +0x03 (bit7 SPRF, bit6 TEND, bit5
    SPTEF), SPDR +0x04, SPBFCR +0x20 (bit7 TXRST, bit6 RXRST, bits 2:0
    RXTRG = 1, 2, 4, 8, 16, 24, 32 bytes; only the first three are checked in
    the manual), SPBFDR +0x22 (bits 11:8 transmit, 5:0 receive count).
    Interrupts (level): SPEIn = 270 + 3n, SPRIn = 271 + 3n, SPTIn = 272 + 3n.
    A write to SPDR shifts out its bytes at once, most significant first (the
    access width follows SPDCR SPLW, e.g. 32-bit on channel 4); each byte
    shifted in comes from `peer(channel, byte)` (default: `fill`), and a read
    of the same width takes as many bytes. SPRF follows the receive trigger
    level, after a transfer time of BYTE_TICKS per byte: with data at once,
    the receive interrupt (priority 0x18) was always pending again when its
    handler returned, so the RTOS's SGI 0 (0xFE) never ran and its service
    call queue overflowed (0x202D54AE). Interrupts are delivered only between
    5,000-instruction slices (~400-700 ticks), so a 4-byte frame must take
    longer than a slice for SGI 0 to get a turn: hence ~1 Mbit/s, slower
    than the real bus probably is. Clearing SPE calls `select_end(channel)` (taken as the end of a
    chip-select period; SSL negation itself is not modelled)."""

    TRIG = (1, 2, 4, 8, 16, 24, 32, 32)
    # The transfer time of an SPDR access follows the bit rate the firmware set (T-2):
    # f(RSPCK) = f(P1) / (2 (n + 1) 2^N), n = SPBR, N = BRDV[1:0] of SPCMD0 (RZ/A1H manual,
    # 16.3.8), and P1 = 2 x P0 (64 MHz with the 32 MHz tick), so one bit takes (n + 1) 2^N P0
    # ticks. RSPCK / SSL / next-access delays are left out. MIN_FRAME_TICKS was an emulator
    # floor (T-2): interrupts were taken only at the end of a slice, so a frame shorter than a
    # slice kept the receive interrupt (priority 0x18) pending at every slice end and the RTOS's
    # SGI 0 (0xFE) never ran (service call queue overflow). Since T-3 the
    # front end looks again soon after an interrupt was taken (UnicornMachine.SHORT_SLICE), and
    # the floor is 0; the attribute stays for experiments.
    MIN_FRAME_TICKS = 0
    # Extra time for a 1-byte 0xFF poll that the peer answers with 0xFF
    # ("nothing to send"). The DV DSP driver polls RSPI0 back to back, one
    # byte per receive interrupt; at 1,000 ticks per poll that
    # was about half of all interrupts at the main screen. The real bus speed
    # is not known either way; a longer idle poll only delays the DSP's next
    # frame. Set per channel (Bus.ensure_models sets it for RSPI0).
    idle_poll_ticks = 0

    def __init__(self, bus: Bus, n: int, fill: int = 0xFF):
        self.bus, self.n, self.fill = bus, n, fill
        self.ready_at = 0         # received bytes become visible at this time
        self.base = 0xE800C800 + 0x800 * n
        self.rx = bytearray()
        self.tx = bytearray()
        self.peer: Callable[[int, int], int] | None = None
        self.select_end: Callable[[int], None] | None = None
        bus.on_write_sized(self.base + 0x04, self._spdr_write)
        bus.on_read_sized(self.base + 0x04, self._spdr_read)
        bus.on_write(self.base + 0x00, 1, self._spcr)
        bus.on_read(self.base + 0x03, 1, self._spsr)
        bus.on_write(self.base + 0x20, 1, self._spbfcr)
        bus.on_read(self.base + 0x22, 2, lambda: len(self.rx) & 0x3F)

    def __reduce__(self):
        # the same pickle (and key order) with the C version (tools/rza1h/rzabus.py, C-2.2-4)
        return (_new_rspi, (), dict(sorted(self.__dict__.items())))

    def _xfer_ticks(self, size: int) -> int:
        spbr = self.bus._get(self.base + 0x0A, 1)
        brdv = (self.bus._get(self.base + 0x10, 2) >> 2) & 3
        return 8 * size * ((spbr + 1) << brdv)

    def _trig(self) -> int:
        return self.TRIG[self.bus._get(self.base + 0x20, 1) & 7]

    def _full(self) -> bool:
        return self.bus.ticks >= self.ready_at and len(self.rx) >= self._trig()

    def _spdr_write(self, v: int, size: int) -> None:
        self.ready_at = max(self.ready_at, self.bus.ticks) + max(self._xfer_ticks(size), self.MIN_FRAME_TICKS)
        for i in reversed(range(size)):               # most significant byte first
            b = (v >> (8 * i)) & 0xFF
            self.tx.append(b)
            self.rx.append(self.peer(self.n, b) if self.peer else self.fill)
        if self.idle_poll_ticks and size == 1 and v & 0xFF == 0xFF and self.rx[-1] == 0xFF:
            self.ready_at += self.idle_poll_ticks

    def _spdr_read(self, size: int) -> int:
        v = 0
        for _ in range(size):
            v = (v << 8) | (self.rx.pop(0) if self.rx else 0)
        return v

    def _spcr(self, v: int) -> None:
        if not v & 0x40 and self.select_end:          # SPE off: end of the transfer
            self.select_end(self.n)

    def _spsr(self) -> int:
        return (0x80 if self._full() else 0) | 0x60

    def _spbfcr(self, v: int) -> None:
        if v & 0x40:
            self.rx.clear()

    def update(self) -> None:
        spcr = self.bus._get(self.base, 1)
        if not spcr & 0x40:
            return
        if spcr & 0x80 and self._full():
            self.bus.gic.raise_irq(271 + 3 * self.n)
        if spcr & 0x20:
            self.bus.gic.raise_irq(272 + 3 * self.n)


class Vdc5:
    """Video display controller 5, channel 0: frame-timing interrupts only
    (RZ/A1H manual, VDC5). SYSCNT_INT1 0xFCFF7A80 holds status bits 0, 4, 8,
    12 (S0_VI_VSYNC, S0_LO_VSYNC, S0_VSYNCERR, GR3_VLINE); writing 0 to a bit
    clears it. SYSCNT_INT4 0xFCFF7A8C turns each one's output on (same bit).
    GIC IDs 75-78 (level). Once a frame (`frame_ticks`, 60 Hz) the model
    sets S0_VI_VSYNC, S0_LO_VSYNC and GR3_VLINE (the line-compare position
    is not modelled), and clears the *_UPDATE request bits. Pixels are not
    generated: the frame buffer is read from RAM by tools/rza1h/display.py."""

    INT1, INT4 = 0xFCFF7A80, 0xFCFF7A8C
    # *_UPDATE registers (R/WC1 in the manual): software sets update-request
    # bits, the hardware clears them when the new settings take effect at
    # the frame boundary. The display task waits for GR2_UPDATE to read 0.
    UPDATE_REGS = (0xFCFF7400, 0xFCFF7480, 0xFCFF7500, 0xFCFF7580, 0xFCFF7600,
                   0xFCFF7680, 0xFCFF7700, 0xFCFF7780, 0xFCFF7800, 0xFCFF7880,
                   0xFCFF7900, 0xFCFF7980, 0xFCFF7A00, 0xFCFF7C00, 0xFCFF7C80,
                   0xFCFF7D00, 0xFCFF7D80, 0xFCFF7E00, 0xFCFF7E80, 0xFCFF7F00,
                   0xFCFF7F80)
    SOURCES = {0: 75, 4: 76, 12: 78}        # status bit -> GIC ID (VSYNCERR never)

    def __init__(self, bus: Bus, frame_ticks: int = 32_000_000 // 60):
        self.bus = bus
        self.frame_ticks = frame_ticks
        self.status = 0
        self.next_frame = frame_ticks
        self.frames = 0
        bus.on_write(self.INT1, 4, self._int1)
        bus.on_read(self.INT1, 4, lambda: self.status)
        self._clut_hooks()

    # The colour table of graphics 3 (manual 35.1.15): two tables at the same addresses. The layer
    # shows table CLT_SEL (GR3_CLUT_INT bit 16, taken over at the frame boundary when GR3_UPDATE's
    # P_VEN was set); the processor reads and writes the other one. clut3[t] = table t; clut3_shown
    # = the table the layer shows now. Class defaults: a model from an older snapshot.
    CLUT3, GR3_UPDATE, GR3_CLUT_INT = 0xFCFF6C00, 0xFCFF7780, 0xFCFF77D0
    clut3 = None
    clut3_shown = 0

    def _clut_hooks(self) -> None:
        if self.clut3 is None:
            self.clut3 = [[0] * 256, [0] * 256]
        for i in range(256):
            a = self.CLUT3 + 4 * i
            self.bus.on_write(a, 4, lambda v, i=i: self._clut_put(i, v))
            self.bus.on_read(a, 4, lambda i=i: self.clut3[1 - self.clut3_shown][i])

    def _clut_put(self, i: int, v: int) -> None:
        self.clut3[1 - self.clut3_shown][i] = v & 0xFFFFFFFF

    def shown_clut(self, layer: str = "GR3"):
        """The table the layer shows (display.overlay), or None for a layer that is not modelled."""
        return list(self.clut3[self.clut3_shown]) if layer == "GR3" and self.clut3 is not None else None

    def _int1(self, v: int) -> None:
        self.status &= v                      # 0 clears, 1 keeps

    def update(self) -> None:
        if self.bus.ticks >= self.next_frame:
            self.next_frame += self.frame_ticks * max(1, (self.bus.ticks - self.next_frame) // self.frame_ticks + 1)
            self.frames += 1
            self.status |= sum(1 << b for b in self.SOURCES)
            if self.clut3 is not None and self.bus._get(self.GR3_UPDATE, 4) & 0x10:      # P_VEN
                self.clut3_shown = self.bus._get(self.GR3_CLUT_INT, 4) >> 16 & 1
            for reg in self.UPDATE_REGS:
                self.bus._put(reg, 4, 0)
        on = self.bus._get(self.INT4, 4)
        for bit, irq in self.SOURCES.items():
            if self.status & on & (1 << bit):
                self.bus.gic.raise_irq(irq)


class Rgpvg:
    """OpenVG graphics processor (R-GPVG), a minimal stand-in inferred from
    the firmware's driver (0x2029Cxxx-0x2029Exxx); its registers are not in
    the public RZ/A1H manual. Base 0xE8100000:
    +0x4000 command FIFO (words such as 0xA0000054, 0x09000000), +0x4014
    interrupt mask, +0x4018 status, +0x401C status clear (the interrupt
    handler 0x2029CA70 writes back what it read). The handler turns status
    bit 0 into "commands done" and bits 0x104 into "FIFO space"; all four
    GIC IDs 130-133 go to the same handler, so only 130 is raised. Register
    writes from the FIFO and from command lists go to one register file;
    a list's paths or image are drawn by the FIFO command 0xD8000000 that
    follows its start, into the RGB565 destination the FIFO names then
    (else the last rectangle operation's surface; tools/rza1h/vg.py); rectangle
    operations (0xDA) copy and clear at position 0x0818. Nothing else is drawn
    (no paint, images, masks or shaders). FIFO commands are parsed for their length (0xA0NNRRRR writes
    NN + 1 registers from RRRR; other non-zero words are single commands,
    e.g. 0xDA000000 after a clear rectangle). `delay` ticks after commands
    were written, the FIFO-space bit (0x4) is set, and bit 0 too if a zero
    word was written in command position: the driver ends each batch with
    one (0x2029E4AC) and then waits for bit 0."""

    BASE = 0xE8100000
    FIFO, MASK, STATUS, CLEAR = 0x4000, 0x4014, 0x4018, 0x401C
    # Writing 7 to +0x2000 starts a command list in RAM (0x202AC12E builds it,
    # +0x2070 / +0x4020 get its address); the driver then waits for status
    # bit 0x2 (the 0x60A group). +0x3000 -> 0x8 is a guess by analogy.
    KICKS = {0x2000: 0x2, 0x3000: 0x8}
    lists_due: dict = {}
    kicks = 0
    data_left = 0
    reg_next = 0
    drawn = 0                 # pixels filled by the path renderer
    regs: dict = {}
    render = True             # fill list paths into the destination surface

    def __init__(self, bus: Bus, delay: int = 1000):
        self.bus, self.delay = bus, delay
        self.status = 0
        self.words = 0
        self.total = 0
        self.syncs = 0
        self.event = False
        self.ready_at = 0
        self.lists_due = {}
        self.regs = {}
        self.log: list[int] = []
        bus.on_write(self.BASE + self.FIFO, 4, self._fifo)
        bus.on_read(self.BASE + self.STATUS, 4, lambda: self.status)
        bus.on_write(self.BASE + self.CLEAR, 4, self._clear)
        for off, bit in self.KICKS.items():
            bus.on_write(self.BASE + off, 4, lambda v, bit=bit: self._kick(v, bit))

    def _kick(self, v: int, bit: int) -> None:
        if v:
            self.lists_due[bit] = self.bus.ticks + self.delay
            self.kicks += 1
            if self.render and self.bus.mem_read:
                self._run_list(self.bus._get(self.BASE + 0x2070, 4) & ~3)

    def _flash_source(self, addr: int, what: str) -> None:
        """Note a GPU read of the memory-mapped flash while the SPIBSC is in manual SPI mode (the flash
        is not mapped then on the radio: an erase or a program is going on). The CPU's own reads are
        caught by the front end (flash_reads_while_manual); the GPU's are kept in gpu_flash_reads."""
        sp = self.bus.__dict__.get("spibsc")
        if sp is not None and sp.__dict__.get("manual") and 0x18000000 <= addr < 0x19000000:
            self.__dict__.setdefault("gpu_flash_reads", []).append((self.bus.ticks, addr, what))

    def _run_list(self, addr: int) -> None:
        from . import vg
        self._flash_source(addr, "list")
        raw = self.bus.mem_read(addr, 0x4000)
        items = vg.parse(struct.unpack(f"<{len(raw) // 4}I", raw))
        regs = self.__dict__.setdefault("regs", {})
        for item in items:
            if item[0] == "reg":
                regs[item[1]] = item[2]
        target = self.__dict__.get("target")
        if target and self.bus.mem_write:
            base, stride = target
            tw, th = self.__dict__.get("extent", {}).get(base, (480, 272))
            tw = min(tw or 480, abs(stride - (1 << 32) if stride >= 0x80000000 else stride) // 2)
            image = self.__dict__.get("image")
            # image lists write register 0x000B (0x5901000B) before 0x1B000000
            is_image = any(i[0] == "reg" and i[1] == 0x000B for i in items)
            if image and len(image) == 5 and is_image and ("cmd", 0x1B000000) in items and self.bus.mem_read:
                # drawn by the FIFO command 0xD8000000 that follows, as paths are: the driver writes the
                # destination (0x0010 / 0x0014 / 0x0018), the paint and the image source only after the
                # kick (MODEL_VERSION 14; before, the image went to the last rectangle operation's surface)
                self._composite()
                self.pending_image = (image, dict(regs), base, stride, tw, th)
            if any(item[0] == "seg" for item in items):
                # the list's own target is a coverage buffer; the FIFO command
                # 0xD8000000 that follows composites it with the paint colour
                # (registers 0x00F0-0x00FC, often written after the kick), so
                # draw then (_composite). A list still pending is drawn first.
                self._composite()
                self.pending = (items, dict(regs), base, stride, tw, th)

    pending = None

    def _composite(self) -> None:
        """Fill the paths of the last list into its destination with the
        current paint colour (vg.paint_rgba; white when never written); or draw
        the image of the last image list into the destination the FIFO set."""
        from . import vg
        if self.__dict__.get("pending_image"):
            self._draw_pending_image()
        if not self.pending:
            return
        items, lregs, base, stride, tw, th = self.pending
        self.pending = None
        regs = self.__dict__.setdefault("regs", {})
        # Drawn into the destination the FIFO names now (0x0010 address, 0x0014 stride, 0x0018 format
        # 3 = RGB565), as images are (MODEL_VERSION 14): the driver writes it after the kick (item 67).
        # Before, always the last rectangle operation's surface, so text drawn into a work surface that
        # was not cleared first went to the last copy's destination. Stock firmware: the two were the
        # same surface for every path seen (main screen, MENU, M.SCOPE, QUICK, FUNCTION; boot compare).
        dst, dstr = regs.get(0x0010, 0), regs.get(0x0014, 0)
        sdstr = dstr - (1 << 32) if dstr >= 0x80000000 else dstr
        if dst and regs.get(0x0018) == 0x03 and abs(sdstr) >= 2 and (dst, sdstr) != (base, stride):
            tw, th = self.__dict__.get("extent", {}).get(dst, (abs(sdstr) // 2, 1024))
            tw = min(tw or abs(sdstr) // 2, abs(sdstr) // 2)
            base, stride = dst, sdstr
        target_regs = dict(lregs)
        target_regs[0x0010], target_regs[0x0014] = base, stride
        self.drawn = self.drawn + vg.draw_paths(items, target_regs, self.bus.mem_write,
                                                width=tw, height=th, rgba=vg.paint_rgba(regs),
                                                read=self.bus.mem_read)

    def _draw_pending_image(self) -> None:
        """MODEL_VERSION 14: the image of the last image list, drawn when 0xD8000000 comes (or before the
        next list). The destination is the one the FIFO set after the kick (0x0010 address, 0x0014
        stride, 0x0018 format 3 = RGB565); without one, the surface remembered at the kick."""
        from . import vg
        # popped, not set to None: the model's state (snapshots, compare) keeps the shape it had
        image, lregs, base, stride, tw, th = self.__dict__.pop("pending_image")
        regs = self.__dict__.setdefault("regs", {})
        dst, dstr = regs.get(0x0010, 0), regs.get(0x0014, 0)
        sdstr = dstr - (1 << 32) if dstr >= 0x80000000 else dstr
        if dst and regs.get(0x0018) == 0x03 and abs(sdstr) >= 2:
            if (dst, dstr) != (base, stride):
                tw, th = self.__dict__.get("extent", {}).get(dst, (abs(sdstr) // 2, 1024))
                tw = min(tw or abs(sdstr) // 2, abs(sdstr) // 2)
            base, stride = dst, dstr
        idst, idstr, w, h, bpp = image
        self._flash_source(idst, "image")
        rows = [self.bus.mem_read(idst + idstr * r, w * bpp) for r in range(h)]
        cbus = self.bus.__dict__.get("_cbus")
        lib = cbus.L if cbus is not None else None        # the C version: whole rows at a time
        if bpp == 1:
            # The pixel pipeline's program (registers from 0x8000, written after the kick like the paint)
            # starts with 0xD00201D2 when the image is the coverage of the paint colour: the boot logo's
            # ring (red) and letters (grey while they fade). When the paint is white the driver leaves
            # that step out (first word 0x61000092) and does not write the paint: grey levels as they are.
            paint = vg.paint_rgba(regs) if regs.get(0x8000) == 0xD00201D2 else None
            self.drawn = self.drawn + vg.draw_image(rows, lregs, base, stride, self.bus.mem_write, tw, th,
                                                    rgba=paint, read=self.bus.mem_read, lib=lib)
        else:
            self.drawn = self.drawn + vg.draw_image_argb(rows, lregs, base, stride, self.bus.mem_read,
                                                         self.bus.mem_write, tw, th, lib=lib)

    def _fifo(self, v: int) -> None:
        self.words += 1
        self.total += 1
        if len(self.log) < 4096:
            self.log.append(v)
        if self.data_left:                     # data of a register-write command
            regs = self.__dict__.setdefault("regs", {})
            regs[self.reg_next] = v
            self.reg_next += 4
            self.data_left -= 1
        elif v >> 24 == 0xA0:                  # 0xA0NNRRRR: NN + 1 data words follow
            self.data_left = ((v >> 16) & 0xFF) + 1
            self.reg_next = v & 0xFFFF
        elif v == 0:                           # a zero command: wait for idle / sync
            self.event = True
        elif v == 0xDA000000:                  # rectangle operation (clear or copy)
            self._rect_op()
        elif v == 0xD8000000:                  # composite the list's coverage with the paint
            self._composite()
        self.ready_at = self.bus.ticks + self.delay

    def _rect_op(self) -> None:
        """Remember an 8-bit image copied from a source surface (0x0110 bit0 =
        copy, 0x0208 = 0x0B 8-bit, 0x0200 address, 0x0204 stride, 0x0814 =
        (w - 1) << 16 | (h - 1)); a following 0x1B list draws it."""
        regs = self.__dict__.setdefault("regs", {})
        signed = lambda x: x - (1 << 32) if x >= 0x80000000 else x
        size, pos = regs.get(0x0814, 0), regs.get(0x0818, 0)
        w, h = (size >> 16) + 1, (size & 0xFFFF) + 1
        # 0x0818 = destination position x << 16 | y (GPU rows, bottom up)
        x, y = (pos >> 16) & 0xFFFF, pos & 0xFFFF
        # 0x081C = source position, the same way: the IC-7300 draws its screen in the
        # right half of a 960 x 552 surface and copies it from (480, 1) to (0, 0) and on to the display;
        # its message window comes from (376, 273). The IC-705 leaves it 0 (its copies are unchanged).
        spos = regs.get(0x081C, 0)
        sx, sy = (spos >> 16) & 0xFFFF, spos & 0xFFFF
        dst, dstr = regs.get(0x0010, 0), signed(regs.get(0x0014, 0))
        # 0x0208 is the destination's format (3 = RGB565, 0x0B = 8-bit,
        # 0x41 = 32-bit); 0x0018 can be left over from an earlier surface
        if regs.get(0x0208) == 0x03 and dst and abs(dstr) >= 2 and self.bus.mem_write:
            # RGB565 destination: remember it as the target of the following
            # lists (their matrices are in this surface's coordinates)
            ext = self.__dict__.setdefault("extent", {})
            ew, eh = ext.get(dst, (0, 0))
            ext[dst] = (max(ew, min(x + w, abs(dstr) // 2)), max(eh, min(y + h, 1024)))
            self.target = (dst, dstr)
            w = max(0, min(w, abs(dstr) // 2 - x))
            if not regs.get(0x0110, 0) & 1:
                # clear (colour register unknown; black matches the UI): the
                # UI also uses small positioned clears to erase text fields
                # 0x080C = clear colour already converted by the driver
                # (0x202A93A0) to the destination format; RGB565 is repeated
                # in both halves (0xA514A514, 0xFFFFFFFF, 0xCE79CE79 seen)
                fill = struct.pack("<H", regs.get(0x080C, 0) & 0xFFFF) * w
                for row in range(y, y + min(h, 1024)):
                    self.bus.mem_write(dst + dstr * row + 2 * x, fill)
                return
            src, sst = regs.get(0x0200, 0), signed(regs.get(0x0204, 0))
            if regs.get(0x0208) == 0x03 and src and abs(sst) >= 2 * (sx + w) and self.bus.mem_read:
                # RGB565 copy from the source's origin to (x, y): the UI
                # composes the display from layers and sub-surfaces this way
                self._flash_source(src, "copy")
                for row in range(min(h, 1024)):
                    try:
                        data = self.bus.mem_read(src + sst * (sy + row) + 2 * sx, 2 * w)
                    except Exception:
                        # a source row outside the memory map: the firmware draws the opening picture
                        # (flash 0xFC0000, 480 x 272) in strips of 34 rows and asks for a ninth strip,
                        # which starts at the picture's end and runs past the flash's 16 MiB. What the
                        # radio's GPU reads there is not known [G]; the row is left as it is.
                        continue
                    self.bus.mem_write(dst + dstr * (y + row) + 2 * x, data)
            return
        bpp = {0x0B: 1, 0x41: 4}.get(regs.get(0x0208))
        if bpp and self.bus.mem_read and self.bus.mem_write:
            # image surfaces: 0x0B = 8-bit grey/alpha, 0x41 = 32-bit B,G,R,A
            # (checked against images in the flash). Copy (0x0110 bit0) or
            # clear, then remember the destination: the next image list draws it
            src, sst = regs.get(0x0200, 0), signed(regs.get(0x0204, 0))
            copy = regs.get(0x0110, 0) & 1 and src and abs(sst) >= (sx + w) * bpp
            # copies go to the position 0x0818 (x << 16 | y): a button face
            # is assembled from one narrow piece copied side by side (5 x 43
            # sixteen times, 4 pixels apart, in the mode list), and the image
            # drawn next is everything copied since the surface was cleared
            # (a clear can be wider than the image: 8 pixels for 1)
            if not copy:
                x = y = 0
            if not dst or abs(dstr) < (x + w) * bpp or h > 1024:
                return
            if copy:
                self._flash_source(src, "copy8")
            for row in range(h):
                clear = struct.pack("<I", regs.get(0x080C, 0))[:bpp] * w
                data = self.bus.mem_read(src + sst * (sy + row) + sx * bpp, w * bpp) if copy else clear
                self.bus.mem_write(dst + dstr * (y + row) + x * bpp, data)
            ext = self.__dict__.setdefault("copied", {})
            if not copy:
                ext[dst] = (0, 0)
            else:
                ew, eh = ext.get(dst, (0, 0))
                ext[dst] = (max(ew, x + w), max(eh, y + h))
            ew, eh = ext.get(dst, (0, 0))
            self.image = (dst, dstr, ew or w, eh or h, bpp)

    def _clear(self, v: int) -> None:
        self.status &= ~v

    def next_event(self) -> int | None:
        c = list(self.lists_due.values())
        if self.words or self.event:
            c.append(self.ready_at)
        return min(c) if c else None

    def update(self) -> None:
        if (self.words or self.event) and self.bus.ticks >= self.ready_at:
            self.status |= 0x4
            if self.event:
                self.status |= 0x1
                self.syncs += 1
            self.words, self.event = 0, False
        for bit, due in list(self.lists_due.items()):
            if self.bus.ticks >= due:
                self.status |= bit
                del self.lists_due[bit]
        if self.status & self.bus._get(self.BASE + self.MASK, 4):
            self.bus.gic.raise_irq(130)


class Scif:
    """Serial communication interface with FIFO, channels 0-4 at
    0xE8007000 + 0x800 * n (RZ/A1H manual, SCIF). Registers used: SCSCR +0x08
    (bit6 RIE, bit7 TIE), SCFTDR +0x0C (8-bit), SCFSR +0x10 (bit6 TEND,
    bit5 TDFE, bit1 RDF, bit0 DR), SCFRDR +0x14 (8-bit), SCFDR +0x1C (rx count
    in bits 4:0). Every byte written is kept in `tx`; TEND/TDFE come back
    BYTE_TICKS later, and TXI is raised while TDFE and TIE are set. Bytes put
    in `rx` are received; RXI is raised while data is waiting and RIE is set."""

    # GIC IDs (manual): RXI2/TXI2 = 231/232, RXI3/TXI3 = 235/236, RXI4/TXI4 = 239/240
    RXI = {2: 231, 3: 235, 4: 239}
    TXI = {2: 232, 3: 236, 4: 240}
    BYTE_TICKS = 800          # TDFE comes back one slice-length after a write
    tx_ready_at = 0           # class default: older snapshots lack it
    # Channels whose receive handler keeps only the last byte it reads per
    # interrupt (SCIF2, the GPS driver 0x201228B0): bytes put in `rx_paced`
    # enter the FIFO one at a time, RX_BYTE_TICKS apart (~115200 baud).
    PACED = (2,)
    RX_BYTE_TICKS = 2800
    rx_next_at = 0

    def __init__(self, bus: Bus, n: int):
        self.bus = bus
        self.n = n
        self.base = 0xE8007000 + 0x800 * n
        self.tx = bytearray()
        self.rx = bytearray()
        bus.on_write(self.base + 0x0C, 1, self._tdr)
        bus.on_read(self.base + 0x10, 2, self._fsr)
        bus.on_read(self.base + 0x14, 1, self._rdr)
        bus.on_read(self.base + 0x1C, 2, lambda: min(len(self.rx), 16))

    def __reduce__(self):
        # the same pickle (and key order) with the C version (tools/rza1h/rzabus.py, C-2.2-4)
        return (_new_scif, (), dict(sorted(self.__dict__.items())))

    def paced(self):
        """The FIFO of bytes that enter `rx` one at a time (created on first use)."""
        return self.__dict__.setdefault("rx_paced", bytearray())

    def _tdr(self, value: int) -> None:
        self.tx.append(value & 0xFF)
        if self.n in self.TXI:
            self.tx_ready_at = self.bus.ticks + self.BYTE_TICKS

    def _fsr(self) -> int:
        v = 0x60 if self.bus.ticks >= self.tx_ready_at else 0   # TEND | TDFE
        if self.rx:
            v |= 0x03                                # RDF | DR
        return v

    def _rdr(self) -> int:
        return self.rx.pop(0) if self.rx else 0

    def update(self) -> None:
        paced = self.paced()
        if paced and not self.rx and self.bus.ticks >= self.rx_next_at:
            self.rx.append(paced.pop(0))
            self.rx_next_at = self.bus.ticks + self.RX_BYTE_TICKS
        scr = self.bus._get(self.base + 0x08, 2)
        irq = self.RXI.get(self.n)
        if irq and self.rx and scr & 0x40 and not self.bus.gic.is_active(irq):
            self.bus.gic.raise_irq(irq)
        irq = self.TXI.get(self.n)
        if (irq and scr & 0x80 and self.bus.ticks >= self.tx_ready_at
                and not self.bus.gic.is_active(irq)):
            self.bus.gic.raise_irq(irq)


# Standby request / acknowledge (RZ/A1H manual 55.2.21-55.2.24): STBREQ1 0xFCFE0030, STBREQ2 0xFCFE0034,
# STBACK1 0xFCFE0040, STBACK2 0xFCFE0044. On the way to "off" the program sets STBREQ2 bit 0 and waits
# for STBACK2 bit 0 (the IC-7300: 0x2007EC04-0x2007EC20; the IC-705: 0x2019B574). The modules here are always idle: each acknowledge
# reads as its request.
STB_PAIRS = ((0xFCFE0030, 0xFCFE0040), (0xFCFE0034, 0xFCFE0044))


def _standby_acks(bus: "Bus") -> bool:
    """STBACKn reads as its STBREQn (STB_PAIRS)."""
    for req, ack in STB_PAIRS:
        bus.on_read(ack, 1, lambda req=req: bus._get(req, 1))
    return True


class Ports:
    """General-purpose ports 0..11 (RZ/A1H manual, PORT).
    Pn 0xFCFE3000 + 4n (16-bit output latch), PSRn 0xFCFE3100 + 4n (32-bit:
    bits 31:16 select which bits to change, bits 15:0 the new values),
    PPRn 0xFCFE3200 + 4n (16-bit pin read).
    Pin levels = `inputs` (default all high, as with pull-ups) overridden by
    `wires`: {(port, bit): (out_port, out_bit)} copies an output to an input,
    which models a peer device that answers a control line.

    Board wiring found so far (inferred from the firmware, not from hardware):
      P7_9 / P7_11 — a request / acknowledge pair of the panel link (see
      peers.PanelHandshake; P7_9 is driven by that model).
      P5_4 held low — after a command (0x2012087C) the routine at 0x20121414
      waits for P5_4 to go low (a ready line of the same peer, assumed ready).
      P3_9 held low — the start-up decision at 0x2007BF..0x2007C310 powers
      the CPU off (deep standby, 0x200786DC) when P3_9 reads high and the
      version string in the EEPROM does not match; what P3_9 is (a key, a
      supply-detect line) is not known.
      P1_0 / P1_1 = a bit-banged I2C bus (SCL push-pull via PSR1, SDA open
      drain via PM1 bit 1); see peers.I2cBitBangPeer.
    PMn 0xFCFE3300 + 4n (1 = input) and PMSRn 0xFCFE3800 + 4n are tracked so
    that open-drain lines can be modelled."""

    P, PSR, PPR, PM, PMSR = 0xFCFE3000, 0xFCFE3100, 0xFCFE3200, 0xFCFE3300, 0xFCFE3800

    def __init__(self, bus: Bus):
        self.bus = bus
        self.inputs = [0xFFFF] * 12
        self.inputs[5] &= ~(1 << 4)      # P5_4 low: peer ready (see class doc)
        self.inputs[3] &= ~(1 << 9)      # P3_9 low: keeps the boot from powering off
        self.ptt_idle()
        self.out = [0] * 12
        self.pm = [0xFFFF] * 12          # PMn: 1 = input (pin released), 0 = output
        self.wires: dict[tuple[int, int], tuple[int, int]] = {}
        # Called for every write to Pn / PSRn: fn(port, mask, value)
        self.out_writes: list[Callable[[int, int, int], None]] = []
        # Peers that drive pins low (open drain): {(port, bit): callable -> 0/1}
        self.pull_downs: dict[tuple[int, int], Callable[[], int]] = {}
        # Called after any change of an output or direction: fn(port)
        self.listeners: list[Callable[[int], None]] = []
        for n in range(12):
            bus.on_write(self.P + 4 * n, 2, lambda v, n=n: self._set_out(n, v))
            bus.on_write(self.PSR + 4 * n, 4, lambda v, n=n: self._psr(n, v))
            bus.on_write(self.PM + 4 * n, 2, lambda v, n=n: self._set_pm(n, v))
            bus.on_write(self.PMSR + 4 * n, 4, lambda v, n=n: self._pmsr(n, v))
            bus.on_read(self.PPR + 4 * n, 2, lambda n=n: self.level(n))
            bus._put(self.PM + 4 * n, 2, 0xFFFF)

    def __reduce__(self):
        """Sorted state, as the C version (rzabus CPorts, C-2.2-15) pickles it."""
        return (_new_ports, (), dict(sorted(self.__dict__.items())))

    def ptt_idle(self) -> None:
        """P5_5 and P5_1 low: no transmit request. The transmit arbiter
        (0x20109514) turns P5_5 high (via 0x203E1B30+0x33B, 0x2011DE70) into
        request 0x400 and P5_1 high (0x203E1B30+0x33A, 0x201223B8) into 0x800;
        with all pins high the radio asked to transmit from power-on. Which connector pins these are is not known."""
        self.inputs[5] &= ~((1 << 5) | (1 << 1))
        self.ptt_idle_set = True

    def _changed(self, n: int) -> None:
        for fn in self.listeners:
            fn(n)

    def _set_out(self, n: int, v: int) -> None:
        self.out[n] = v & 0xFFFF
        for fn in self.out_writes:
            fn(n, 0xFFFF, v & 0xFFFF)
        self._changed(n)

    def _psr(self, n: int, v: int) -> None:
        mask = v >> 16
        self.out[n] = (self.out[n] & ~mask) | (v & mask)
        self.bus._put(self.P + 4 * n, 2, self.out[n])
        for fn in self.out_writes:
            fn(n, mask, v & mask)
        self._changed(n)

    def _set_pm(self, n: int, v: int) -> None:
        self.pm[n] = v & 0xFFFF
        self._changed(n)

    def _pmsr(self, n: int, v: int) -> None:
        mask = v >> 16
        self.pm[n] = (self.pm[n] & ~mask) | (v & mask)
        self.bus._put(self.PM + 4 * n, 2, self.pm[n])
        self._changed(n)

    def driven(self, n: int, bit: int) -> int:
        """Level the RZ/A1H itself puts on a pin: its output if the pin is an
        output, otherwise released (1, pulled up)."""
        if (self.pm[n] >> bit) & 1:
            return 1
        return (self.out[n] >> bit) & 1

    def line(self, n: int, bit: int) -> int:
        """Actual level of an open-drain line: CPU drive AND any peer pull-down."""
        v = self.driven(n, bit)
        pd = self.pull_downs.get((n, bit))
        if pd is not None and not pd():
            v = 0
        return v

    def level(self, n: int) -> int:
        v = self.inputs[n]
        for (port, bit), (oport, obit) in self.wires.items():
            if port == n:
                v = (v & ~(1 << bit)) | (((self.out[oport] >> obit) & 1) << bit)
        for (port, bit) in self.pull_downs:
            if port == n:
                v = (v & ~(1 << bit)) | (self.line(port, bit) << bit)
        return v


class Riic:
    """I2C bus interface (RIIC) channel 0 as a master (RZ/A1H manual, RIIC).
    Registers at 0xFCFEE000: CR2 +0x04, IER +0x1C, SR2 +0x24, DRT +0x3C,
    DRR +0x40. Bit layout: SR2 TDRE 7 (checked in the manual), TEND 6,
    RDRF 5, NACKF 4, STOP 3, START 2; CR2 BBSY 7, MST 6, TRS 5, SP 3, RS 2,
    ST 1; IER TIE 7 (checked), TEIE 6, RIE 5, NAKIE 4, SPIE 3, STIE 2
    (the rest follow the usual RIIC layout and are assumptions).
    Bytes go to peers.I2cTargets at once, but TDRE/TEND/RDRF appear only
    after BYTE_TICKS (400 kHz): with instant flags the transmit interrupt
    fired every slice and starved the RTOS's SGI 0 (service call queue
    overflow while writing settings to the EEPROM). Receive: after the address of a
    read, RDRF is set with a dummy byte (the driver's first DRR read is a
    dummy); every DRR read returns the current byte and fetches the next.
    Interrupts (level): TEI0 189, RI0 190, TI0 191, SPI0 192, STI0 193,
    NAKI0 194."""

    BASE = 0xFCFEE000
    CR2, IER, SR2, DRT, DRR = 0x04, 0x1C, 0x24, 0x3C, 0x40
    IRQ = {7: 191, 6: 189, 5: 190, 4: 194, 3: 192, 2: 193}   # IER/SR2 bit -> GIC ID

    def __init__(self, bus: Bus, targets=None, channel: int = 0):
        from .peers import I2cTargets
        self.bus = bus
        self.channel = channel
        if channel:                           # channel n: base + 0x400 n, IDs + 8 n
            self.BASE = 0xFCFEE000 + 0x400 * channel
            self.IRQ = {bit: irq + 8 * channel for bit, irq in Riic.IRQ.items()}
        self.targets = targets if targets is not None else I2cTargets()
        self.state = "idle"
        self.rx = 0xFF
        self.later = 0            # SR2 bits that appear when the byte is on the wire
        self.ready_at = 0
        bus.on_write(self.BASE + self.CR2, 4, self._cr2)
        bus.on_write(self.BASE + self.DRT, 4, self._drt)
        bus.on_read(self.BASE + self.DRR, 4, self._drr)

    def _get(self, off: int) -> int:
        return self.bus._get(self.BASE + off, 4)

    def _put(self, off: int, v: int) -> None:
        self.bus._put(self.BASE + off, 4, v)

    def _sr2(self, set_bits: int = 0, clear_bits: int = 0) -> None:
        self._put(self.SR2, (self._get(self.SR2) | set_bits) & ~clear_bits)

    def _cr2(self, v: int) -> None:
        if v & 0x06:                                  # ST or RS: (re)start
            self._put(self.CR2, (v & ~0x06) | 0xE0)    # BBSY, MST, TRS
            self._sr2(0x84, 0x58)                      # START, TDRE; clear TEND/NACKF/STOP
            self.state = "addr"
        elif v & 0x08:                                # SP: stop
            self._put(self.CR2, v & ~0xE8)
            self._sr2(0x08, 0x04)                      # STOP; clear START
            self.targets.end()
            self.state = "idle"

    def _drt(self, v: int) -> None:
        byte = v & 0xFF
        if self.state == "addr":
            if not self.targets.start(byte):
                self._sr2(0x10 | 0x40, 0)              # NACKF, TEND
                self.state = "nack"
                return
            if byte & 1:                               # read
                self._put(self.CR2, self._get(self.CR2) & ~0x20)    # TRS = 0
                self.state = "read"
                self.rx = 0xFF
                self._after(0x20 | 0x40, 0x80)         # RDRF, TEND
                return
            self.state = "write"
        elif self.state == "write":
            self.targets.write(byte)
        self._after(0xC0, 0xC0)                        # TDRE, TEND once sent

    def _drr(self) -> int:
        v = self.rx
        if self.state == "read":
            self.rx = self.targets.read()
            self._after(0x20, 0x20)                    # RDRF for the next byte
        return v

    BYTE_TICKS = 720          # 9 bits at 400 kHz, in 32 MHz P0 ticks
    later = 0                 # class defaults: older snapshots lack these
    ready_at = 0

    def _after(self, set_bits: int, clear_bits: int) -> None:
        """Clear `clear_bits` now; set `set_bits` after one byte time."""
        self._sr2(0, clear_bits)
        self.later |= set_bits
        self.ready_at = self.bus.ticks + self.BYTE_TICKS

    def update(self) -> None:
        if self.later and self.bus.ticks >= self.ready_at:
            self._sr2(self.later, 0)
            self.later = 0
        pending = self._get(self.SR2) & self._get(self.IER)
        for bit, irq in self.IRQ.items():
            if pending >> bit & 1 and not self.bus.gic.is_active(irq):
                self.bus.gic.raise_irq(irq)


class Adc:
    """A/D converter (RZ/A1H manual). ADDRA..ADDRH at 0xE8005800 + 2*ch hold the
    10-bit result left-aligned (bits 15:6). ADCSR at 0xE8005860: bit15 ADF
    (conversion end), bit13 ADST (start). A start completes at once: ADF=1,
    ADST=0. Channel values (0..1023) are inputs to the model; what each
    channel measures on the IC-705 is not known yet, so all start mid-scale,
    except channels 4-6: resistor ladders of keys (ch4 -> key
    row 4 bits 0-3, ch5 -> bits 4-7, ch6 -> the microphone keys, row 3). Any
    band in between reads as a held key, so they idle at full scale."""

    BASE = 0xE8005800
    ADCSR = BASE + 0x60

    def __init__(self, bus: Bus):
        self.bus = bus
        self.values = [0x200] * 4 + [0x3FF] * 3 + [0x200]
        bus.on_write(self.ADCSR, 2, self._csr)

    def _csr(self, value: int) -> None:
        csr = value & 0xFFFF
        if csr & 0x2000:                        # ADST: run the conversion now
            for ch, v in enumerate(self.values):
                self.bus._put(self.BASE + 2 * ch, 2, (v & 0x3FF) << 6)
            csr = (csr & ~0x2000) | 0x8000      # ADST cleared, ADF set
        self.bus._put(self.ADCSR, 2, csr)


def name(addr: int) -> str:
    return REGISTER_NAMES.get(addr, "")
