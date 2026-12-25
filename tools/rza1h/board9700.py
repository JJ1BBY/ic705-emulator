"""The IC-9700's board: a table for tools/rza1h/board.py, and the partners only it has.

Everything here is from this project's own reading of the program 1.50 (Japanese): front CPU, SUB CPU, DV DSP, EEPROM,
clock, the FPGA on CS1, the small registers on CS2, the second flash. [G] = only a guess.

Transmit: the inputs that look like transmit or keying requests (CS2 +4 bit 1, +6 bits 0-3, byte 16 bit 0 of the
front unit's table, bits 0-1 of the SUB CPU's byte 51) stay at "no request", and there is no way here to change them.
The SUB CPU names no band to transmit in. What the program writes to the FPGA is stored and not interpreted.
"""

from __future__ import annotations

import hashlib
import re

from .board import Board, BoardBus, CivBus, FrontLink, Wdt, _standby_acks, version_value
from .ether import Ether
from .peers import NOWHERE, DvDspPeer, ExternalGps, PanelHandshake, PanelLink
from .program_form import PROGRAM, PROGRAM_SPAN, ic9700_places

CS1, CS2 = 0x04000000, 0x08000000
FRONT_CHANNEL, SUB_CHANNEL, CIV_CHANNELS, DATA_JACK = 4, 3, (0, 2), 5

# The partners answer with what the user's own program says: the versions its start-up check wants, the FPGA's name and
# the SUB CPU's three destination bytes. Where the program keeps them differs between versions, so they are found by
# their form (tools/rza1h/program_form.py; checked with the Japanese 1.50 and the export 1.50 and 1.05).
_found: dict[bytes, dict[str, int]] = {}


def address_of(bus, part: str) -> int:
    program = bytes(bus.mem_read(PROGRAM, PROGRAM_SPAN))
    key = hashlib.sha256(program[:0x00300000]).digest()  # (what lies behind the program changes as it runs)
    if key not in _found:
        _found[key] = ic9700_places(program)
    return _found[key][part]


def expected_version(bus, part: str) -> str:
    """The version text ('d.dd' or 'd.dd-xxx') the program compares `part`'s version with."""
    text = bytes(bus.mem_read(address_of(bus, part), 8 if part in ("front", "sub") else 4)).decode("latin-1")
    if not re.fullmatch(r"\d\.\d\d(-\w{3})?", text):
        raise ValueError(f"no version text for {part}: {text!r}")
    return text


def six(version: str) -> bytes:
    """'d.dd-xxx' as the six characters the partners send."""
    return (version[0] + version[2:4] + version[5:8]).encode("latin-1")


MADE_UP = six("9.99-000")                                 # for a version the program only shows or keeps


class FrontUnit(FrontLink):
    """The front CPU (SCIF4): the IC-7300's protocol; the program also wants its version in the table (a wrong
    one starts the front CPU's update). 28-31: the AF and RF/SQL knobs of MAIN and SUB."""

    def __init__(self, bus, n: int):
        super().__init__(bus, n)
        self.table[20:24] = (0x27, 0x0F, 0x27, 0x0F)
        self.table[28:32] = (0x40, 0x80, 0x40, 0x80)

    def hello(self) -> None:
        self.table[1:7] = MADE_UP                         # its other version: not compared [G]
        self.table[7:13] = six(expected_version(self.bus, "front"))


# The SUB CPU's 52-byte status: 0-2 destination, 3-8 and 9-14 versions, 15-38 zeros
# (nothing added to the frequency ranges), 45-50 three 14-bit values [G: temperatures], 51 inputs (0x73 = none).
SUB_STATUS_LEN = 52
SUB_LEVEL = 200


def fill_sub_status(link: PanelLink) -> None:
    if link.status is not None:
        return
    st = bytearray(SUB_STATUS_LEN)
    st[0:3] = link.bus.mem_read(address_of(link.bus, "destination"), 3)
    st[3:9] = six(expected_version(link.bus, "sub"))
    st[9:15] = MADE_UP                                    # its loader's version [G]; only 0.00 and 0.01 are special
    for i in (45, 47, 49):
        st[i], st[i + 1] = SUB_LEVEL >> 7, SUB_LEVEL & 0x7F
    st[51] = 0x73
    if getattr(link, "more", None):                       # (not in older snapshots)
        link.more(link.bus, st)
    link.status = bytes(st)


def sub_link(bus) -> PanelLink:
    """The SUB CPU on SCIF3 (clock-synchronous): the IC-705's panel link, with its status filled in when the program
    is there to say what it wants (Fpga.configured, before the first exchange)."""
    link = PanelLink(bus, bus.scif[SUB_CHANNEL])
    link.status = None
    link.more = None                                      # a script's own (bus, status table), before the start
    return link


class DvDsp(DvDspPeer):
    """The DV DSP on RSPI0: the IC-705's frames. It raises CS2 +0xA bit 1 while it has something to say, and
    says its version by itself once it can start: when the program hands it the second flash (CS2 +0xC bit 7),
    just before it lets the DSP go (+0 bit 5) [G]. "Transmit state" (01 1x) gets the IC-705's answer: with it the
    program sends its DV data to the end [V]; what the real DSP answers has not been seen [G]."""
    OTHER = b"9.99-000"

    def __init__(self, bus):
        super().__init__(bus)
        self.peer_of(0)

    def peer_of(self, ch: int) -> None:
        self.bus.rspi[ch].peer = self.byte

    def version_reply(self) -> bytes:
        self.VERSION = (expected_version(self.bus, "dv") + "-000").encode("latin-1")
        return super().version_reply()

    def handle(self, frame: bytes) -> None:
        if frame[:1] == b"\x02":                          # kept, not interpreted, not answered
            self.log.append((self.bus.ticks, "host", frame))
            return
        super().handle(frame)

    def byte(self, ch: int, b: int) -> int:
        r = super().byte(ch, b)
        self.bus.cpld.dsp_talks(bool(self.out))
        return r

    def released(self) -> None:
        if not self.out:
            self.out += self.version_reply()
            self.bus.cpld.dsp_talks(True)


class Cpld:
    """The small registers on CS2 (8 bits, even addresses): +0, +2, +0xC and +0xE give back what was written; +8 is the
    FPGA's configuration going on; +0xA bit 1 the DV DSP's request; +4 and +6 are
    inputs at rest (among them the SEND lines of the ACC jack, +4 bit 1, and of the USB, +6 bits 0-3: never set)."""

    def __init__(self, bus):
        self.bus = bus
        self.conf = 0                  # 0 not configured, 1 the data went in, 2 running
        self.clock = False             # +0xC bit 6 as last seen
        self.talk = False
        self.dsp_flash = False         # +0xC bit 7 as last seen
        # (+0 has no hook: the program writes it in every round of its main loop)
        for off, fn in ((2, self._w2), (8, self._inputs), (0xA, self._inputs), (0xC, self._wc),
                        (4, self._inputs), (6, self._inputs)):
            bus.on_write(CS2 + off, 1, fn)
        self._inputs()

    def _inputs(self, _v: int = 0) -> None:
        put = self.bus._put
        ready = self.bus._get(CS2 + 2, 1) & 1
        put(CS2 + 4, 1, 0x0C)          # bits 2 and 3: the RTTY decoder's lines at rest; bit 1 (SEND): none
        put(CS2 + 6, 1, 0)
        put(CS2 + 8, 1, ready << 4 | (self.conf >= 1) << 5 | (self.conf >= 2) << 3 | 0x06)
        put(CS2 + 0xA, 1, 2 if self.talk else 0)

    def dsp_talks(self, on: bool) -> None:
        if on != self.talk:
            self.talk = on
            self._inputs()

    def _w2(self, v: int) -> None:
        if not v & 1:
            self.conf = 0
        self._inputs()

    def _wc(self, v: int) -> None:
        clock = bool(v & 0x40)
        if clock and not self.clock and self.conf == 0 and self.bus._get(CS2 + 2, 1) & 1:
            self.conf = 1
        elif self.clock and not clock and self.conf == 1:
            self.conf = 2
            self.bus.fpga.configured()
        self.clock = clock
        flash = bool(v & 0x80)
        if flash and not self.dsp_flash:
            self.bus.dvdsp.released()
        self.dsp_flash = flash
        self._inputs()


class Fpga:
    """The FPGA on CS1: a store. +0x7E8 repeats the low 4 bits of the settings number written to +0x73C (the program
    takes a reading only when they agree); +0x7EC names it, +0x7F0-+0x7FC are versions (only the first is compared);
    every reading is 0."""

    def __init__(self, bus):
        self.bus = bus
        bus.on_write(CS1 + 0x73C, 4, lambda v: bus._put(CS1 + 0x7E8, 4, v & 15))

    def configured(self) -> None:
        put = self.bus._put
        fill_sub_status(self.bus.panel)
        put(CS1 + 0x7EC, 4, int.from_bytes(self.bus.mem_read(address_of(self.bus, "fpga_id"), 4), "little"))
        put(CS1 + 0x7F0, 4, version_value(expected_version(self.bus, "fpga"), 1) & 0x0FFFFFFF)
        for off in (0x7F4, 0x7F8, 0x7FC):                                                           # shown only [G]
            put(CS1 + off, 4, version_value("0.00") & 0x0FFFFFFF)


class ClockChip:
    """The clock on RIIC1 at 0x32: seconds, minutes, hours, weekday (one bit), day, month, year in BCD; once a second
    it moves on and pulls P1_4 (IRQ4: the program looks at IRQRR bit 4). Starts at 2026-01-01 00:00:00."""
    ADDRESS, SECOND = 0x32, 32_000_000

    def __init__(self, bus):
        self.bus = bus
        self.next_at = self.SECOND
        regs = bus.riic[1].targets._mem(self.ADDRESS)
        regs[0:16] = bytes((0, 0, 0, 1 << 4, 0x01, 0x01, 0x26, 1)) + bytes(8)

    def carry_over(self, old: "ClockChip") -> None:
        mem = self.bus.riic[1].targets._mem(self.ADDRESS)
        mem[:] = old.bus.riic[1].targets._mem(self.ADDRESS)

    def update(self) -> None:
        if self.bus.ticks < self.next_at:
            return
        import datetime
        from .board import IRQRR
        self.next_at += self.SECOND
        regs = self.bus.riic[1].targets._mem(self.ADDRESS)
        num = lambda b: (b >> 4) * 10 + (b & 15)
        bcd = lambda n: (n // 10) << 4 | n % 10
        try:
            t = datetime.datetime(2000 + num(regs[6]), num(regs[5]), num(regs[4]), num(regs[2]), num(regs[1]), num(regs[0]))
        except ValueError:
            return                                        # not a time (being set)
        t += datetime.timedelta(seconds=1)
        regs[0:7] = bytes((bcd(t.second), bcd(t.minute), bcd(t.hour), 1 << (t.isoweekday() % 7), bcd(t.day),
                           bcd(t.month), bcd(t.year - 2000)))
        self.bus._put(IRQRR, 2, self.bus._get(IRQRR, 2) | 1 << 4)

    def c_gates(self, q) -> list:
        return [(self.update, NOWHERE, NOWHERE + 4, lambda: self.next_at, "")]


def _quiet_registers(bus) -> bool:
    """Registers whose hardware is ready at once: the second flash's controller (SPIBSC1 CMNSR.TEND), the SDRAM
    refresh counter (moves on when read)."""
    bus._put(0x3FEFB048, 4, 1)
    bus.on_read(0x3FFFC054, 4, lambda: (bus.ticks >> 6) & 0xFF)
    return True


IC9700 = Board(
    name="ic9700",
    parts=(("cpld", Cpld), ("fpga", Fpga), ("dvdsp", DvDsp),
           ("panel", sub_link),
           # the request P5_5 (from the RZ/A1H) and the ready line P0_5 (to it)
           ("panel_hs", lambda bus: PanelHandshake(bus.ports, bus.panel, request=(5, 5), ready=(0, 5))),
           ("front", lambda bus: FrontUnit(bus, FRONT_CHANNEL)),
           ("wdt", Wdt),
           ("stb_ack", _standby_acks),
           ("quiet_regs", _quiet_registers),
           ("civ", lambda bus: {n: CivBus(bus, n) for n in CIV_CHANNELS}),
           ("clock", ClockChip),
           # a receiver at the [DATA] jack (its function is "GPS/weather" and GPS Select "external" from the factory)
           ("gps", lambda bus: ExternalGps(bus, bus.scif[DATA_JACK])),
           ("ether", Ether)),                     # the [LAN] jack: nothing in it until plug()
    updates=("wdt", "panel", "panel_hs", "front", "civ", "clock", "gps", "ether"),
    riic=(0, 1), eeprom=(0, range(0x50, 0x54)), eeprom_pins=(1, 0, 1),
    power_key=(1, 5, 5),                          # P1_5, IRQ5
    word_select=(2, 9),
    adc=(0, 0x21F, 0, 0, 0, 0, 0, 0),             # AN1 mid-scale, the meters 0 [G]
    windows=((CS1, 0x00010000, "CS1: the FPGA"), (CS2, 0x00010000, "CS2: small registers")),
    ram=((0x0C000000, 0x00800000),),              # CS3: 8 MiB of SDRAM
    dma_never=(0,),                               # DREQ0 (P1_8): the FPGA's stream is not modelled
    flash_config=0x02)                            # quad read on: the loader does not write the flash's registers


def _new_bus9700() -> "Bus9700":
    return Bus9700.__new__(Bus9700)


class Bus9700(BoardBus):
    desc = IC9700

    def carry_over(self, old: "Bus9700") -> None:
        super().carry_over(old)
        self.panel.more = getattr(old.panel, "more", None)              # the same SUB CPU after a reset

    def __reduce__(self):
        return (_new_bus9700, (), self.__getstate__())
