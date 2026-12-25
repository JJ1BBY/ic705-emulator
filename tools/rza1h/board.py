"""One way to wire the RZ/A1H models for a radio: a `Board` (a table of values) and `BoardBus`, which builds
the bus from it.

The chip's own models are the IC-705's (tools/rza1h/machine.py). What differs between radios is in the
Board: which partner chips there are and what they hang on, the levels of the pins at rest, the power key, the I2C
buses, memory outside the chip. The IC-7300's table is tools/rza1h/board7300.py, the IC-9700's board9700.py; the
IC-705's `machine.Bus` keeps its own wiring. BoardBus never asks which radio it is.

A partner is an object with, as far as it needs them:
    update()       its work between slices (Board.updates: which partners, in which order)
    c_gates(q)     the same for the C slice loop: [(function, lo, hi, quiet, name), ...]; the function runs
                   only after an access to [lo, hi) or from the tick quiet() returns (q.INF: nothing by itself)
    c_attach(cb)   moves (a part of) it into C (tools/rza1h/rzabus.py CBus)
No CPU emulator is imported here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .machine import (PERIPHERAL_WINDOWS, STB_PAIRS, Adc, Bus, Dmac, Gic, Mtu2, Ostm, Ports, Rgpvg, Riic, Rspi, Scif,
                      SpibscFlash, Vdc5, _standby_acks)  # noqa: F401  (STB_PAIRS, _standby_acks: for the radios' tables)
from .ssif import Ssif

# SCIF channels 0-7 (0xE8007000 + 0x800 n). GIC IDs from the hardware manual
# (R01UH0403EJ0700, table 7.3): RXIn = 223 + 4 n, TXIn = 224 + 4 n.
SCIF_CHANNELS = range(8)
SCIF_RXI = {n: 223 + 4 * n for n in SCIF_CHANNELS}
SCIF_TXI = {n: 224 + 4 * n for n in SCIF_CHANNELS}

IRQRR = 0xFCFEF804               # the external interrupt pins' request flags (bit n = IRQn, GIC 32 + n)
# The C version's gate of the power key's update is woken only by power_key(), through Bus.gate_touch of this
# address, which no CPU access reaches (outside every peripheral window).
POWER_GATE = 0xFFFFFFF0
POWER_HOLD_TICKS = 32_000_000 * 3 // 10      # 0.3 s of P0 ticks: longer than the programs' limit (90 ms)

SYNC_RX_BYTES = 4
SYNC_RX_DEFAULT = bytes((0x04, 0, 0, 0))     # bit-reversed: the value 0x20000000 (type 2; see SyncRx)


@dataclass(frozen=True)
class Board:
    name: str
    parts: tuple                                  # (attribute, make(bus)) in the order they are made
    updates: tuple = ()                           # the parts with an update(), in the order they run
    riic: tuple = ()                              # RIIC channels in use
    eeprom: tuple | None = None                   # (RIIC channel, device addresses): 2-byte register addresses
    eeprom_pins: tuple | None = None              # (port, SCL bit, SDA bit): the same bus driven by hand as well
    pins_low: tuple = ()                          # (port, bit) low at rest; every other input is high (pulled up)
    power_key: tuple | None = None                # (port, bit, IRQ pin): low while pressed
    word_select: tuple | None = None              # (port, bit) that reads the SSIF0 word select
    adc: tuple | None = None                      # the A/D channels at rest (None: the model's own)
    windows: tuple = ()                           # (base, size, label) of registers outside the chip
    ram: tuple = ()                               # (base, size) of plain memory outside the chip
    dma_never: tuple = ()                         # DMA channels whose external request never comes
    flash_config: int = 0                         # the SPI flash's configuration register (command 0x35)


def _quiet_link(link, inf) -> Callable[[], int]:
    """update() of a link reads the bytes the program sent since the last one: new bytes come only from a
    write of the channel's SCFTDR (its window, the gate)."""
    return lambda: 0 if link.seen < len(link.scif.tx) else inf


# The front unit's link (asynchronous): frames FE <bytes> FD both ways; 0xFF escapes the
# next byte (+0xF0). The program's receive handler (0x20036C8C) keeps only the last byte of each
# interrupt, so bytes are paced one at a time. A received frame starting with F0 marks the front
# unit as answering (0x203902D3 bits 6 and 5, 0x20036BDC); a first byte below 0x20 is a position in
# a 32-byte status table [V: from the program]. The program sends FE F0 FD until it is answered.
# (Addresses here and in the classes below: the IC-7300's program 1.43, where each was found first.)


def front_frame(body: bytes) -> bytes:
    """FE body FD, with FD/FE/FF in the body escaped as FF, byte - 0xF0."""
    out = bytearray(b"\xfe")
    for b in body:
        out += bytes((0xFF, b - 0xF0)) if b >= 0xFD else bytes((b,))
    return bytes(out + b"\xfd")


FRONT_TABLE = 32                 # bytes in the front unit's status table (0x203DCAB6 in the program)
TOUCH_STATE, TOUCH_XY = 19, 20   # table[19] = 0 while touched; table[20:24] = X, Y (high byte first)


class FrontLink:
    """A minimal front unit [G]. The program's start-up handshake (0x20037448) sends F0 until it is
    answered, then F1, then position frames, and waits for the front unit's status table. Here F0
    and F1 are answered with themselves and every position frame (first byte < 0x20) with the whole
    status `table` (32 bytes). Of the table, only the touch panel is known (0x200640E4): byte 19 is
    0 while the panel is touched, and bytes 20-23 are X and Y (high byte first). With an all-zero
    table the program saw a touch at (0, 0) for ever and never ran its key scan (0x2002FCCC), so
    byte 19 starts at 1 (not touched); the other bytes are zeros (their meaning is not known).
    Every frame the program sends is kept in `frames`. `send(body)` queues a frame to the program."""

    def __init__(self, bus: "BoardBus", n: int):
        self.bus = bus
        self.scif = bus.scif[n]
        self.seen = len(self.scif.tx)    # bytes of scif.tx already parsed
        self.cur: bytearray | None = None
        self.frames: list[bytes] = []
        self.table = bytearray(FRONT_TABLE)
        self.table[TOUCH_STATE] = 1

    def send(self, body: bytes) -> None:
        self.scif.paced().extend(front_frame(body))

    def hello(self) -> None:
        """The program greets the front unit (F0): the last moment to fill the table in."""

    def carry_over(self, old: "FrontLink") -> None:
        self.table[:] = old.table

    def c_gates(self, q) -> list:
        base = self.scif.base
        return [(self.update, base, base + 0x800, _quiet_link(self, q.INF), "")]

    def update(self) -> None:
        tx = self.scif.tx
        while self.seen < len(tx):
            b = tx[self.seen]
            self.seen += 1
            if b == 0xFE:
                self.cur = bytearray()
            elif b == 0xFD and self.cur is not None:
                body = bytes(self.cur)
                self.frames.append(body)
                self.cur = None
                if body == b"\xf0":
                    self.hello()
                if body in (b"\xf0", b"\xf1"):
                    self.send(body)
                elif body and body[0] < 0x20:
                    self.send(bytes([0]) + bytes(self.table))
            elif self.cur is not None:
                self.cur.append(b)


VERSION_REQUEST = 0xE0000000      # + part number 0-5: the program asks a part for its version
VERSION_TYPE = 0xF               # the answer's type (top 4 bits); bits 23-0 = 3 ASCII characters


def rbit32(v: int) -> int:
    return int(f"{v & 0xFFFFFFFF:032b}"[::-1], 2)


def sync_word(value: int) -> bytes:
    """The 4 bytes on the wire for a 32-bit value: the program bit-reverses words both ways."""
    return rbit32(value).to_bytes(4, "little")


def version_value(text: str, number: int = 0) -> int:
    """The answer to a version request [V: from the formatting code 0x200B23FC]: the program writes
    byte 2, '.', byte 1, byte 0 and two digits of `number` (0-15). text: 'd.dd'."""
    a, b, c = text[0], text[2], text[3]
    return (VERSION_TYPE << 28) | ((number & 15) << 24) | (ord(a) << 16) | (ord(b) << 8) | ord(c)


class CivBus:
    """A CI-V bus on a SCIF channel: every byte the program sends comes back (the line is shared, as on
    the radio's CI-V jack [G]), and `send(frame)` puts a frame from another device on the line. Frames
    the program sends are kept in `frames` (FE ... FD, as sent)."""

    def __init__(self, bus: "BoardBus", n: int):
        self.scif = bus.scif[n]
        self.seen = len(self.scif.tx)
        self.cur = bytearray()
        self.frames: list[bytes] = []

    def send(self, frame: bytes) -> None:
        self.scif.paced().extend(frame)

    def c_gates(self, q) -> list:
        base = self.scif.base
        return [(self.update, base, base + 0x800, _quiet_link(self, q.INF), "")]

    def update(self) -> None:
        tx = self.scif.tx
        if self.seen < len(tx):
            new = bytes(tx[self.seen:])
            self.seen = len(tx)
            self.scif.paced().extend(new)                 # the echo
            for b in new:
                self.cur.append(b)
                if b == 0xFD:
                    self.frames.append(bytes(self.cur))
                    self.cur = bytearray()



# Watchdog timer (RZ/A1H manual section 12): WTCSR 0xFCFE0000 (written as 0xA5xx; bit 6 WT/IT, bit 5
# TME, bits 2-0 clock), WTCNT 0xFCFE0002 (written as 0x5Axx), WRCSR 0xFCFE0004 (0x5Axx sets RSTE =
# bit 6; 0xA500 clears WOVF = bit 7). The program resets itself by WRCSR = 0x5A5F, WTCNT = 0x5AFE,
# WTCSR = 0xA57F and waiting (0x20029A10, 0x20029A7C, 0x20029AA0, 0x2002938C, 0x20052D48); in its
# standby loop it also uses the interval mode (WT/IT = 0) for the wake-up settling time, which never
# resets. Clock ratios: 1, 1/64, 1/128, 1/256, 1/512, 1/1024, 1/4096 of P0 from the manual's table;
# 1/16384 for CKS = 7 [G: the end of the table did not come out of the text].
WDT_BASE = 0xFCFE0000

WDT_DIV = (1, 64, 128, 256, 512, 1024, 4096, 16384)


class Wdt:
    """The watchdog timer in watchdog-timer mode with internal reset. When WTCNT passes 0xFF with
    WT/IT, TME and RSTE set, WOVF is set, `reset_requested` becomes True and `on_reset()` (set by the
    CPU front end) is called; the front end resets the machine (emu_unicorn/run7300.py)."""

    def __init__(self, bus: "BoardBus"):
        self.bus = bus
        self.tcsr = 0
        self.cnt = 0
        self.stamp = 0
        self.wrcsr = 0
        self.reset_requested = False
        self.on_reset = None
        bus.on_write(WDT_BASE + 0, 2, self._tcsr)
        bus.on_write(WDT_BASE + 2, 2, self._cnt)
        bus.on_write(WDT_BASE + 4, 2, self._wrcsr)
        bus.on_read(WDT_BASE + 0, 2, lambda: self.tcsr)
        bus.on_read(WDT_BASE + 2, 2, self.count)
        bus.on_read(WDT_BASE + 4, 2, lambda: self.wrcsr)

    def carry_over(self, old: "Wdt") -> None:
        self.wrcsr = old.wrcsr                   # WOVF stays set (cleared by a power-on reset only, manual 12.3.3)

    def __getstate__(self) -> dict:
        d = dict(self.__dict__)
        d["on_reset"] = None             # set by the CPU front end; not part of a snapshot
        return d

    def count(self) -> int:
        if self.tcsr & 0x20:
            return min(0x100, self.cnt + (self.bus.ticks - self.stamp) // WDT_DIV[self.tcsr & 7])
        return self.cnt

    def _tcsr(self, v: int) -> None:
        if v >> 8 == 0xA5:
            if not self.tcsr & 0x20 and v & 0x20:       # the count starts now
                self.stamp = self.bus.ticks
            elif self.tcsr & 0x20 and not v & 0x20:     # stopped: keep the count reached
                self.cnt = min(0xFF, self.count())
            self.tcsr = v & 0xFF

    def _cnt(self, v: int) -> None:
        if v >> 8 == 0x5A:
            self.cnt, self.stamp = v & 0xFF, self.bus.ticks

    def _wrcsr(self, v: int) -> None:
        if v >> 8 == 0x5A:
            self.wrcsr = (self.wrcsr & 0x80) | (v & 0x40)
        elif v >> 8 == 0xA5 and not v & 0x80:
            self.wrcsr &= ~0x80

    def c_gates(self, q) -> list:
        def quiet():
            """update() does nothing until the count passes 0xFF (it is armed: WT/IT, TME and RSTE)."""
            if self.reset_requested or (self.tcsr & 0x60) != 0x60 or not self.wrcsr & 0x40:
                return q.INF
            return self.stamp + (0x100 - self.cnt) * WDT_DIV[self.tcsr & 7]
        return [(self.update, WDT_BASE, WDT_BASE + 6, quiet, "")]

    def update(self) -> None:
        if self.reset_requested or (self.tcsr & 0x60) != 0x60 or not self.wrcsr & 0x40:
            return
        if self.count() > 0xFF:
            self.wrcsr |= 0x80
            self.reset_requested = True
            if self.on_reset:
                self.on_reset()



class SyncRx:
    """The peer of a SCIF channel in clock-synchronous receive mode: each time the program turns
    RE on, SYNC_RX_BYTES bytes from `source` enter the receive FIFO. Every
    32-bit value delivered is kept in `log` (bytes as received)."""

    def __init__(self, bus: "BoardBus", n: int):
        self.bus = bus
        self.scif = bus.scif[n]
        self.prev = 0
        self.log: list[bytes] = []
        self.source = None                       # callable () -> bytes, or None for the default
        self.seen = len(self.scif.tx)            # transmitted bytes already decoded
        self.commands: list[int] = []            # every 32-bit word the program sent
        self.queue: list[bytes] = []             # answers waiting for the next reads
        self.versions: dict[int, str] = {}       # part number -> 'd.dd' (answers to 0xE000000N)
        # part number -> address of the program's own 'd.dd' for it, read when the request comes
        # (the expected versions are taken from the user's firmware, not kept here)
        self.version_addrs: dict[int, int] = {}
        bus.on_write(self.scif.base + 0x08, 2, self._scr)

    def carry_over(self, old: "SyncRx") -> None:
        self.versions = dict(old.versions)

    def c_attach(self, cb) -> None:
        cb._attach_syncrx(self, SYNC_RX_DEFAULT)                 # its usual receive in C (speed stage 4-3)

    def _commands(self) -> None:
        tx = self.scif.tx
        while self.seen + 4 <= len(tx):
            word = rbit32(int.from_bytes(bytes(tx[self.seen:self.seen + 4]), "little"))
            self.seen += 4
            self.commands.append(word)
            part = word - VERSION_REQUEST
            if 0 <= part < 16 and part not in self.versions and part in self.version_addrs \
                    and self.bus.mem_read:
                text = self.bus.mem_read(self.version_addrs[part], 4).decode("latin-1")
                if text[0].isdigit() and text[1] == "." and text[2:].isdigit():
                    self.versions[part] = text
            if 0 <= part < 16 and part in self.versions:
                # the program throws away two reads (0x200B2654) and then reads until a type-F value
                self.queue = [SYNC_RX_DEFAULT, SYNC_RX_DEFAULT, sync_word(version_value(self.versions[part]))]

    def _scr(self, v: int) -> None:
        sync = self.bus._get(self.scif.base + 0x00, 2) & 0x80
        if sync and v & 0x10 and not self.prev & 0x10:
            self._commands()
            if self.queue:
                data = self.queue.pop(0)
            else:
                data = self.source() if self.source else SYNC_RX_DEFAULT
            self.scif.rx.extend(data)
            self.log.append(bytes(data))
        self.prev = v


def _new_ssif16() -> "Ssif16":
    return Ssif16.__new__(Ssif16)


class Ssif16(Ssif):
    """SSIF frames in memory of 16 bytes, four 32-bit slots (the IC-7300 program's
    receive interrupt 0x20060630 takes slots 0 and 1 of each, 36 frames from a 576-byte
    transfer). The emulator puts the left and right samples in slots 0 and 1 and zeros in
    2 and 3, and keeps slots 0 and 1 of what is sent. Test only: the stream's rate is the model's."""
    FRAME_BYTES = 16

    def __reduce__(self):
        return (_new_ssif16, (), dict(sorted(self.__dict__.items())))

    def rx_bytes(self, ch: int, nbytes: int, reader: bool = False) -> bytes:
        if ch == 0 and self.__dict__.get("reader_paced") and not reader:
            return bytes(nbytes)          # a test fills SSIF0 receive at the program's read
        frames = nbytes // 16
        src = self.sources.get(ch)
        raw = getattr(src, "raw", None)
        if raw is not None:                          # 8-byte frames: slots 0 and 1, then two zero slots
            b = raw(frames)
            out = bytearray()
            for i in range(0, len(b) - 7, 8):
                out += b[i:i + 8] + bytes(8)
            return bytes(out[:nbytes]).ljust(nbytes, b"\0")
        pairs = src(frames) if src else [(0, 0)] * frames
        out = bytearray()
        for left, right in pairs:
            out += ((left & 0xFFFFFF) << 8).to_bytes(4, "little") + ((right & 0xFFFFFF) << 8).to_bytes(4, "little")
            out += bytes(8)
        return bytes(out[:nbytes]).ljust(nbytes, b"\0")

    def tx_bytes(self, ch: int, data: bytes) -> None:
        super().tx_bytes(ch, b"".join(data[i:i + 8] for i in range(0, len(data) - 15, 16)))


class BoardBus(Bus):
    """The bus of the radio described by `desc`. A radio has a small class of its own (Bus7300, Bus9700), so
    that a snapshot says which one it is."""
    desc: Board
    ssif_class = Ssif16

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if "desc" in cls.__dict__:
            cls.board = cls.desc.name
            cls.windows = tuple(PERIPHERAL_WINDOWS) + tuple(cls.desc.windows)
            cls.extra_ram = cls.desc.ram

    def __post_init__(self) -> None:
        d = self.desc
        self.gic = Gic(self)
        SpibscFlash(self)
        if d.flash_config:
            self.spibsc.config = d.flash_config
        self.ostm = [Ostm(self, 0xFCFEC000, 134), Ostm(self, 0xFCFEC400, 135)]
        self.adc = Adc(self)
        if d.adc is not None:
            self.adc.values = list(d.adc)
        self.mtu2 = Mtu2(self)
        self.ports = Ports(self)
        # Ports() sets the IC-705's levels (P5_4, P3_9, P5_5, P5_1 low)
        self.ports.inputs = [0xFFFF] * 12
        for port, bit in d.pins_low:
            self.ports.inputs[port] &= ~(1 << bit)
        self.power_release_at = None
        self.scif = []
        for n in SCIF_CHANNELS:
            sc = Scif(self, n)
            sc.RXI, sc.TXI = SCIF_RXI, SCIF_TXI       # instance tables: all 8 channels
            self.scif.append(sc)
        self.dmac = Dmac(self)
        if d.dma_never:
            self.dmac.never = d.dma_never
        self.ensure_models()

    def ensure_models(self) -> None:
        """The chip's models, then the partners (a loaded snapshot has only those of its time)."""
        d = self.desc
        if not hasattr(self, "ssif"):
            self.ssif = self.ssif_class(self)
            self.dmac.resume_streams()
        elif not isinstance(self.ssif, self.ssif_class):
            self.ssif.__class__ = self.ssif_class    # a snapshot made before the 16-byte frames
        if d.word_select and d.word_select not in self.ports.pull_downs:
            self.ports.pull_downs[d.word_select] = self.ssif.ws_level
        if not hasattr(self, "sdhi"):
            from .sdhi import Sdhi
            self.sdhi = Sdhi(self)                   # SD host ch0, no card until insert()
        else:
            self.sdhi.plain_flags()
            if self.sdhi.card is not None:
                self.sdhi.card.reopen()
        if not hasattr(self, "l2c_ops"):
            for off in (0x730, 0x77C, 0x7BC, 0x7FC):  # L2C-310 way operations end at once
                self.on_read(0x3FFFF000 + off, 4, lambda: 0)
            self.l2c_ops = True
        if not hasattr(self, "spibsc"):
            self.spibsc = self.write_hooks[SpibscFlash.BASE + 0x20][1].__self__
        if not hasattr(self, "rspi"):
            self.rspi = [Rspi(self, n) for n in range(5)]
        if not hasattr(self, "vdc5"):
            self.vdc5 = Vdc5(self)
        if not hasattr(self, "gpu"):
            self.gpu = Rgpvg(self)
        if not hasattr(self, "riic"):
            self.riic = {n: Riic(self, channel=n) for n in d.riic}
            if d.eeprom:
                ch, devs = d.eeprom
                for dev in devs:
                    self.riic[ch].targets.pointer_bytes[dev] = 2
                if d.eeprom_pins:
                    from .peers import I2cBitBangPeer
                    port, scl, sda = d.eeprom_pins
                    self.i2c1 = I2cBitBangPeer(self.ports, port=port, scl=scl, sda=sda, targets=self.riic[ch].targets)
        for attr, make in d.parts:
            if not hasattr(self, attr):
                setattr(self, attr, make(self))

    def carry_over(self, old: "BoardBus") -> None:
        """What a reset of the chip leaves as it was on the board: the EEPROM, the SD card, the levels on the pins
        (keys, lines from other boards) and what each partner keeps (its carry_over)."""
        if self.desc.eeprom:
            ch = self.desc.eeprom[0]
            mem = self.riic[ch].targets.memory
            mem.clear()
            mem.update(old.riic[ch].targets.memory)
        for i, v in enumerate(list(old.ports.inputs)):
            self.ports.inputs[i] = v              # in place: with the C version the levels live in C
        for attr, _ in self.desc.parts:
            keep = getattr(getattr(self, attr), "carry_over", None)
            if keep is not None:
                keep(getattr(old, attr))
        if old.sdhi.card is not None:
            self.sdhi.insert(old.sdhi.card)

    # --- the power key (a pin and its external interrupt) ---
    def power_key(self, hold_ticks: int = POWER_HOLD_TICKS) -> None:
        """Press the power key now and release it hold_ticks later (P0 ticks)."""
        port, bit, irq = self.desc.power_key
        self.ports.inputs[port] &= ~(1 << bit)
        self._put(IRQRR, 2, self._get(IRQRR, 2) | (1 << irq))
        self.gic.raise_irq(32 + irq)
        self.power_release_at = self.ticks + hold_ticks
        self.gate_touch(POWER_GATE)      # the C version: the key's update gate (c_plan) looks again

    def power_key_release(self) -> None:
        """Let go of the power key now (power_key with a long hold: a key held by hand)."""
        port, bit, _ = self.desc.power_key
        self.ports.inputs[port] |= 1 << bit
        self.power_release_at = None

    def _power_key_update(self) -> None:
        if self.power_release_at is not None and self.ticks >= self.power_release_at:
            self.power_key_release()

    # --- the updates between slices ---
    def _updated_parts(self):
        """(name, partner) in the order of Board.updates; a dict of partners one by one."""
        for attr in self.desc.updates:
            part = getattr(self, attr)
            if isinstance(part, dict):
                for k, p in part.items():
                    yield f"{attr}{k}", p
            else:
                yield attr, part

    def _advance_rest(self) -> None:
        self._power_key_update()
        for _, p in self._updated_parts():
            p.update()
        for r in self.riic.values():
            r.update()
        for sc in self.scif:
            sc.update()
        for r in self.rspi:
            r.update()
        self.dmac.complete_pending()
        self.dmac.update()
        self.vdc5.update()
        self.gpu.update()
        self.sdhi.update()

    def c_parts(self, cb) -> None:
        """What moves into C besides the chip's timers, interrupts, serial and SPI FIFOs, A/D and DMA registers:
        the ports, the continuous DMA streams with the SSIF frames, and what a partner offers (c_attach)."""
        cb._attach_ports(self)
        cb._attach_dma(self)
        cb._attach_panel(self)                    # (nothing without a `panel` and a `panel_hs`)
        cb._attach_hs(self)
        for attr, _ in self.desc.parts:
            attach = getattr(getattr(self, attr), "c_attach", None)
            if attach is not None:
                attach(cb)

    def link_c_gates(self, p, q) -> list:
        """The gates of a panel link (peers.PanelLink: its SCIF, and the port of its two lines) and of its
        handshake (peers.PanelHandshake: the port of the request line)."""
        ports = self.ports
        if p is self.panel:
            n, base = p.PORT_WINDOW[0], p.scif.base
            lines = tuple((r + 4 * n, r + 4 * n + 4) for r in (ports.P, ports.PSR, ports.PM, ports.PMSR))
            return [(p.update, base, base + 0x800, lambda: q.panel(p), "", lines)]
        lo = 4 * p.PORT
        return [(p.update, ports.P + lo, ports.P + lo + 4, lambda: 0 if p.low else q.INF, "",
                 ((ports.PSR + lo, ports.PSR + lo + 4),))]

    def c_plan(self, cb, gated, ungated) -> int:
        """_advance_rest in its order as gated / ungated entries of the C slice loop. A gated update() runs only
        after a CPU access (or Bus.gate_touch) of its range or once its quiet time has come; each quiet time
        says when the update() would first do something, so skipping it is the same as running it."""
        q = cb.quiet
        gated(self._power_key_update, POWER_GATE, POWER_GATE + 4,
              lambda: q.INF if self.power_release_at is None else self.power_release_at, "power")
        for name, p in self._updated_parts():
            gates = self.link_c_gates(p, q) if name in ("panel", "panel_hs") else p.c_gates(q)
            for fn, lo, hi, quiet, sub, *extra in gates:
                gated(fn, lo, hi, quiet, name + sub, *extra)
        for n, r in self.riic.items():
            gated(r.update, r.BASE, r.BASE + 0x400, q.riic(r), f"riic{n}")
        fifo_update, cc = cb.L.rza_fifo_update, cb.c
        ungated(lambda: fifo_update(cc))             # scif0..7, rspi0..4
        pg = self.dmac.PENDING_GATE
        gated(self.dmac.complete_pending, pg, pg + 4, q.dmac, "dmac.complete_pending")
        if getattr(cb, "_dma_on", False):
            # the streams in C (as the IC-705's plan): an ungated entry; the C slice loop calls rza_dma_update
            from types import SimpleNamespace
            cb.dma_checker = SimpleNamespace(frames=0)
            if cb.dma_check:
                ungated(cb._dma_run)
            else:
                dma_c = cb.L.rza_dma_update
                ungated(lambda: dma_c(cc))
        else:
            gated(self.dmac.update, 0xE8200000, 0xE8200800, q.dmac_update, "dmac.update")
        gated(self.vdc5.update, 0xFCFF7000, 0xFCFF8000, q.vdc5, "vdc5")
        gated(self.gpu.update, 0xE8100000, 0xE8200000, q.gpu, "gpu")
        gated(self.sdhi.update, self.sdhi.base, self.sdhi.base + 0x100, q.sdhi, "sdhi")
        cb._sdhi_reads(self, len(cb._gate_names) - 1)
        return cb.link_gates()
