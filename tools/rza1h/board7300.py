"""The IC-7300's wiring of the RZ/A1H models.

`Bus7300` is the IC-705 `machine.Bus` with only the chip's own models: the CPU-side
peripherals (GIC, OSTM, MTU2, A/D, ports, SCIF 0-7, DMAC, RSPI, RIIC 1 and 2, VDC5, GPU,
SD host, SSIF, L2C, SPI flash). None of the IC-705's partner chips is attached (panel
chip, sub CPU, GPS, Bluetooth, DSP version, DV DSP, touch panel, EEPROM wiring, power
key, configuration handshake): the IC-7300's own partners are added here, from what its
firmware is seen to wait for.

`machine.Bus` itself is not changed: the IC-705 keeps exactly the models it had.
With the C register space (tools/rza1h/rzabus.py), Bus7300.c_parts and c_plan say which of
its models move into C (none of its partners) and in which order and when the C slice loop calls
their update().
No CPU emulator is imported here.
"""

from __future__ import annotations

from .ssif import Ssif
from .machine import (Adc, Bus, Dmac, Gic, Mtu2, Ostm, Ports, Rgpvg, Riic, Rspi, Scif,
                      SpibscFlash, Vdc5)

BOARD = "ic7300"

# SCIF channels 0-7 (0xE8007000 + 0x800 n). GIC IDs from the hardware manual
# (R01UH0403EJ0700, table 7.3): RXIn = 223 + 4 n, TXIn = 224 + 4 n.
SCIF_CHANNELS = range(8)
SCIF_RXI = {n: 223 + 4 * n for n in SCIF_CHANNELS}
SCIF_TXI = {n: 224 + 4 * n for n in SCIF_CHANNELS}

# RIIC channels the IC-7300 program refers to.
# Channel n: 0xFCFEE000 + 0x400 n; GIC IDs TEIn..NAKIn = 189 + 8 n .. (manual table 7.3:
# INTIICTEI2 = 205).
RIIC_CHANNELS = (1, 2)

# Power key [G: from the program, not from the hardware]:
# P1_7 reads low while the key is held; pressing it raises the external interrupt pin IRQ7
# (GIC 39; IRQRR 0xFCFEF804 bit 7). While the radio is "off", the program sleeps in software
# standby (0x20029914) and the IRQ7 handler (0x20029774) turns it on when P1_6 is high and
# P1_7 stays low longer than its limit (0x15F90 in its timer units, taken as 90 ms).
POWER_PORT, POWER_BIT = 1, 7
POWER_IRQ = 39
IRQRR = 0xFCFEF804
# The C version's gate of the key's update (Bus7300.c_plan) is woken only by power_key(), through
# Bus.gate_touch of this address, which no CPU access reaches (outside every peripheral window).
POWER_GATE = 0xFFFFFFF0
POWER_HOLD_TICKS = 32_000_000 * 3 // 10      # 0.3 s of P0 ticks: longer than the limit

# A transmit request input [V: 0x200B51E8 copies PPR2 bit 15 to 0x203DEF57, and 0x20065374 turns it
# into the request 0x0800 of the transmit state machine (0x203903F4)]. High = transmit; which
# connector line it is (SEND, PTT) is not known [?]. Kept low here: no request (the emulator has no
# radio part and no transmit control).
SEND_PORT, SEND_BIT = 2, 15

# SCIF5 runs in clock-synchronous mode (SMR bit 7) as a receiver: the program sets RE in SCSCR
# (0x200B0DD0) and waits (0x200B23B4) until its RXI5 handler (0x200B296C) has 4 bytes, which it
# takes as one 32-bit value, bit-reversed. Which chip answers is not known [?]. The program sorts
# the values by their top 4 bits (0x200B0DE0): 0 = nothing, 1 = a count it turns into dial steps,
# 8 = data it keeps, and 2 ends a pending read request. With only zeros, the request queue of
# this link (0x20414DA0, busy flag 0x203906ED) never empties and the program's main loop
# (0x20052E4C) waits for ever; so the default answer is a value of type 2 [G: what the real chip
# sends is not known].
SYNC_RX_CHANNEL = 5
SYNC_RX_BYTES = 4
SYNC_RX_DEFAULT = bytes((0x04, 0, 0, 0))     # bit-reversed: the value 0x20000000 (type 2)

# I2C targets with 2-byte register addresses: on RIIC2 the program reads 0x50 at 0x3E00 and
# 0x3E80 (an EEPROM, by its use) [G].
EEPROM_RIIC, EEPROM_ADDRS = 2, (0x50,)


# The front unit's link on SCIF3 (asynchronous): frames FE <bytes> FD both ways; 0xFF escapes the
# next byte (+0xF0). The program's receive handler (0x20036C8C) keeps only the last byte of each
# interrupt, so bytes are paced one at a time. A received frame starting with F0 marks the front
# unit as answering (0x203902D3 bits 6 and 5, 0x20036BDC); a first byte below 0x20 is a position in
# a 32-byte status table [V: from the program]. The program sends FE F0 FD until it is answered.
FRONT_CHANNEL = 3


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

    def __init__(self, bus: "Bus7300", n: int = FRONT_CHANNEL):
        self.bus = bus
        self.scif = bus.scif[n]
        self.seen = len(self.scif.tx)    # bytes of scif.tx already parsed
        self.cur: bytearray | None = None
        self.frames: list[bytes] = []
        self.table = bytearray(FRONT_TABLE)
        self.table[TOUCH_STATE] = 1

    def send(self, body: bytes) -> None:
        self.scif.paced().extend(front_frame(body))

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


# SCIF0 and SCIF1 carry CI-V-style buses (FE ... FD; the program checks the echo of each byte it sends,
# 0x200108B0, and its receive handler 0x20010B6C keeps only the last byte of an interrupt) [V].
CIV_CHANNELS = (0, 1)


class CivBus:
    """A CI-V bus on a SCIF channel: every byte the program sends comes back (the line is shared, as on
    the radio's CI-V jack [G]), and `send(frame)` puts a frame from another device on the line. Frames
    the program sends are kept in `frames` (FE ... FD, as sent)."""

    def __init__(self, bus: "Bus7300", n: int):
        self.scif = bus.scif[n]
        self.seen = len(self.scif.tx)
        self.cur = bytearray()
        self.frames: list[bytes] = []

    def send(self, frame: bytes) -> None:
        self.scif.paced().extend(frame)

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

# Standby request / acknowledge (RZ/A1H manual 55.2.21-55.2.24): STBREQ1 0xFCFE0030, STBREQ2 0xFCFE0034,
# STBACK1 0xFCFE0040, STBACK2 0xFCFE0044. On the way to "off" the program sets STBREQ2 bit 0 and waits
# for STBACK2 bit 0 (0x2007EC04-0x2007EC20). The modules here are always idle: each acknowledge
# reads as its request.
STB_PAIRS = ((0xFCFE0030, 0xFCFE0040), (0xFCFE0034, 0xFCFE0044))
WDT_DIV = (1, 64, 128, 256, 512, 1024, 4096, 16384)


class Wdt:
    """The watchdog timer in watchdog-timer mode with internal reset. When WTCNT passes 0xFF with
    WT/IT, TME and RSTE set, WOVF is set, `reset_requested` becomes True and `on_reset()` (set by the
    CPU front end) is called; the front end resets the machine (emu_unicorn/run7300.py)."""

    def __init__(self, bus: "Bus7300"):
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

    def __init__(self, bus: "Bus7300", n: int):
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


def _new_ssif7300() -> "Ssif7300":
    return Ssif7300.__new__(Ssif7300)


class Ssif7300(Ssif):
    """The IC-7300's SSIF0 frames in memory are 16 bytes, four 32-bit slots (the program's receive
    interrupt 0x20060630 takes slots 0 and 1 of each, 36 frames from a 576-byte transfer). The
    emulator puts the left and right samples in slots 0 and 1 and zeros in 2 and 3, and keeps slots 0
    and 1 of what is sent. The stream's rate is the model's."""
    FRAME_BYTES = 16

    def __reduce__(self):
        return (_new_ssif7300, (), dict(sorted(self.__dict__.items())))

    def rx_bytes(self, ch: int, nbytes: int, reader: bool = False) -> bytes:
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




def _new_bus7300() -> "Bus7300":
    return Bus7300.__new__(Bus7300)


class Bus7300(Bus):
    board = BOARD

    def __post_init__(self) -> None:
        self.gic = Gic(self)
        SpibscFlash(self)
        self.ostm = [Ostm(self, 0xFCFEC000, 134), Ostm(self, 0xFCFEC400, 135)]
        self.adc = Adc(self)
        self.mtu2 = Mtu2(self)
        self.ports = Ports(self)
        # Ports() sets the IC-705's levels (P5_4, P3_9, P5_5, P5_1 low); the IC-7300's pins
        # start high (pull-ups) until a board model says otherwise
        self.ports.inputs = [0xFFFF] * 12
        self.ports.inputs[SEND_PORT] &= ~(1 << SEND_BIT)
        self.power_release_at = None
        self.scif = []
        for n in SCIF_CHANNELS:
            sc = Scif(self, n)
            sc.RXI, sc.TXI = SCIF_RXI, SCIF_TXI       # instance tables: all 8 channels
            self.scif.append(sc)
        self.dmac = Dmac(self)
        self.ensure_models()

    def __reduce__(self):
        return (_new_bus7300, (), self.__getstate__())

    def ensure_models(self) -> None:
        """The chip's models (the IC-705 Bus.ensure_models also attaches its partners)."""
        if not hasattr(self, "ssif"):
            self.ssif = Ssif7300(self)
            self.dmac.resume_streams()
        elif type(self.ssif) is not Ssif7300:
            self.ssif.__class__ = Ssif7300           # a snapshot made before the 16-byte frames
        if not hasattr(self, "sdhi"):
            from .sdhi import Sdhi
            self.sdhi = Sdhi(self)                   # SD host ch0, no card until insert()
        elif self.sdhi.card is not None:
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
            self.riic = {n: Riic(self, channel=n) for n in RIIC_CHANNELS}
            for dev in EEPROM_ADDRS:
                self.riic[EEPROM_RIIC].targets.pointer_bytes[dev] = 2
        if not hasattr(self, "sync_rx"):
            self.sync_rx = SyncRx(self, SYNC_RX_CHANNEL)
        if not hasattr(self, "front"):
            self.front = FrontLink(self)
        if not hasattr(self, "wdt"):
            self.wdt = Wdt(self)
        if not hasattr(self, "stb_ack"):
            for req, ack in STB_PAIRS:
                self.on_read(ack, 1, lambda req=req: self._get(req, 1))
            self.stb_ack = True
        if not hasattr(self, "civ"):
            self.civ = {n: CivBus(self, n) for n in CIV_CHANNELS}

    def power_key(self, hold_ticks: int = POWER_HOLD_TICKS) -> None:
        """Press the power key now and release it hold_ticks later (P0 ticks)."""
        self.ports.inputs[POWER_PORT] &= ~(1 << POWER_BIT)
        self._put(IRQRR, 2, self._get(IRQRR, 2) | (1 << (POWER_IRQ - 32)))
        self.gic.raise_irq(POWER_IRQ)
        self.power_release_at = self.ticks + hold_ticks
        self.gate_touch(POWER_GATE)      # the C version: the key's update gate (c_plan) looks again

    def _power_key_update(self) -> None:
        if self.power_release_at is not None and self.ticks >= self.power_release_at:
            self.ports.inputs[POWER_PORT] |= 1 << POWER_BIT
            self.power_release_at = None

    def _advance_rest(self) -> None:
        self._power_key_update()
        self.wdt.update()
        self.front.update()
        for c in self.civ.values():
            c.update()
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
        sd = self.__dict__.get("sdhi")
        if sd is not None:
            sd.update()

    # --- the C version (tools/rza1h/rzabus.py CBus) --------------------------------------------------------
    def c_parts(self, cb) -> None:
        """The chip's models that move into C, with the same code as the IC-705's: the ports (pin state and
        register hooks; Python only for ports with Python listeners or pull-downs), the continuous DMA
        streams with the SSIF frames, and the usual receive of the SCIF5 synchronous peer, SyncRx. None of the IC-705's partners (panel, DSP version, handshake,
        its I2C peer). SCIF 0-7, RSPI, GIC, OSTM, MTU2 and the ADC / DMAC registers are in C already."""
        cb._attach_ports(self)
        cb._attach_dma(self)
        cb._attach_syncrx(self.sync_rx, SYNC_RX_DEFAULT)

    def c_plan(self, cb, gated, ungated) -> int:
        """_advance_rest in its order as gated / ungated entries of the C slice loop. A gated update() runs only
        after a CPU access (or Bus.gate_touch) of its range or once its quiet time has come; each quiet time
        says when the update() would first do something, so skipping it is the same as running it."""
        q = cb.quiet
        INF = q.INF
        w, f = self.wdt, self.front

        def quiet_power():
            return INF if self.power_release_at is None else self.power_release_at

        def quiet_wdt():
            """Wdt.update does nothing until the count passes 0xFF (it is armed: WT/IT, TME and RSTE)."""
            if w.reset_requested or (w.tcsr & 0x60) != 0x60 or not w.wrcsr & 0x40:
                return INF
            return w.stamp + (0x100 - w.cnt) * WDT_DIV[w.tcsr & 7]

        def quiet_link(link):
            """FrontLink / CivBus.update read the bytes the program sent since the last update: new bytes come
            only from a write of the channel's SCFTDR (its window, the gate)."""
            return lambda: 0 if link.seen < len(link.scif.tx) else INF

        gated(self._power_key_update, POWER_GATE, POWER_GATE + 4, quiet_power, "power")
        gated(w.update, WDT_BASE, WDT_BASE + 6, quiet_wdt, "wdt")
        gated(f.update, f.scif.base, f.scif.base + 0x800, quiet_link(f), "front")
        for n, c in self.civ.items():
            gated(c.update, c.scif.base, c.scif.base + 0x800, quiet_link(c), f"civ{n}")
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
                dma_c, cc2 = cb.L.rza_dma_update, cb.c
                ungated(lambda: dma_c(cc2))
        else:
            gated(self.dmac.update, 0xE8200000, 0xE8200800, q.dmac_update, "dmac.update")
        gated(self.vdc5.update, 0xFCFF7000, 0xFCFF8000, q.vdc5, "vdc5")
        gated(self.gpu.update, 0xE8100000, 0xE8200000, q.gpu, "gpu")
        if "sdhi" in self.__dict__:
            gated(self.sdhi.update, self.sdhi.base, self.sdhi.base + 0x100, q.sdhi, "sdhi")
            cb._sdhi_reads(self, len(cb._gate_names) - 1)
        return 0
