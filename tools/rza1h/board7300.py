"""The IC-7300's board: a table for tools/rza1h/board.py.

What is known of the IC-7300's partners, from what its firmware is seen to wait for. The addresses in the
comments are of program 1.43.
"""

from __future__ import annotations

import datetime

from .board import (POWER_GATE, POWER_HOLD_TICKS, SCIF_CHANNELS, SCIF_RXI, SCIF_TXI, STB_PAIRS,  # noqa: F401
                    SYNC_RX_BYTES, SYNC_RX_DEFAULT, TOUCH_STATE, TOUCH_XY, VERSION_REQUEST, VERSION_TYPE, WDT_BASE, WDT_DIV,
                    Board, BoardBus, CivBus, FrontLink, FRONT_TABLE, IRQRR, Ssif16, SyncRx, Wdt, _new_ssif16,
                    _standby_acks, front_frame, rbit32, sync_word, version_value)
from .peers import NOWHERE, I2cTargets

BOARD = "ic7300"

# The front unit's link: SCIF3. The CI-V-style buses: SCIF0 and SCIF1 (FE ... FD; the program checks the echo of
# each byte it sends, 0x200108B0, and its receive handler 0x20010B6C keeps only the last byte of an interrupt) [V].
FRONT_CHANNEL = 3
CIV_CHANNELS = (0, 1)

# RIIC channels the program refers to, and the EEPROM: on RIIC2 the
# program reads 0x50 at 0x3E00 and 0x3E80, 2-byte register addresses [G: an EEPROM, by its use].
RIIC_CHANNELS = (1, 2)
EEPROM_RIIC, EEPROM_ADDRS = 2, (0x50,)

# Power key [G: from the program, not from the hardware]:
# P1_7 reads low while the key is held; pressing it raises the external interrupt pin IRQ7
# (GIC 39; IRQRR 0xFCFEF804 bit 7). While the radio is "off", the program sleeps in software
# standby (0x20029914) and the IRQ7 handler (0x20029774) turns it on when P1_6 is high and
# P1_7 stays low longer than its limit (taken as 90 ms).
POWER_PORT, POWER_BIT = 1, 7
POWER_IRQ = 39                               # GIC ID of IRQ7

# A transmit request input [V: 0x200B51E8 copies PPR2 bit 15 to 0x203DEF57, and 0x20065374 turns it
# into the request 0x0800 of the transmit state machine (0x203903F4)]. High = transmit; which
# connector line it is (SEND, PTT) is not known [?]. Kept low (no request)
# always: nothing here raises it.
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

# The clock chip, on RIIC1. Not the IC-9700's: it answers at eight addresses, and each of them is one register, with
# no register number in front of the data. The program is seen to read 0x32 as seven BCD bytes (year, month, day,
# weekday, hour, minute, second), each with its lowest bit first [V]; it fits a chip of the S-35390A's kind, whose
# names are used below [G].
CLOCK_RIIC = 1
CLOCK_STATUS1, CLOCK_STATUS2, CLOCK_TIME, CLOCK_TIME_ONLY, CLOCK_INT2, CLOCK_LAST = 0x30, 0x31, 0x32, 0x33, 0x35, 0x37
CLOCK_ADDRS = range(CLOCK_STATUS1, CLOCK_LAST + 1)
CLOCK_RESET, CLOCK_24H = 0x80, 0x40          # status 1: set the time back to 2000-01-01 00:00:00; 24 hours
CLOCK_KEPT = 0x70                            # the bits of status 1 that keep what is written
CLOCK_INT2_MODE, CLOCK_INT2_PULSES = 0x0E, 0x08      # status 2: what the INT2 line does; pulses at INT2's rate
CLOCK_1HZ = 0x80                             # the INT2 register: once a second
CLOCK_IRQ = 1                                # the line it pulls: the program polls IRQRR bit 1, then reads the time [V]

CLOCK_GATE = NOWHERE + 4                     # its own: setting the time wakes it (Bus.gate_touch)


def _reversed(b: int) -> int:
    return int(f"{b:08b}"[::-1], 2)


class ClockTargets(I2cTargets):
    """RIIC1's targets with the clock at CLOCK_ADDRS: what is read and written there goes to `chip`."""
    chip = None

    def _start(self, addr_byte: int) -> bool:
        ok = super()._start(addr_byte)
        if self.addr in CLOCK_ADDRS:
            self.addr_left = 0                            # no register number: the first byte written is data
            self.chip.select(self.addr)
        return ok

    def _write(self, byte: int) -> bool:
        if self.addr not in CLOCK_ADDRS:
            return super()._write(byte)
        self.cur.append(byte)
        return True

    def _read(self) -> int:
        if self.addr not in CLOCK_ADDRS:
            return super()._read()
        self.cur.append(self.chip.byte(len(self.cur)))
        return self.cur[-1]

    def _end(self) -> None:
        if self.addr in CLOCK_ADDRS and self.rw == "W" and self.cur:
            self.chip.written(self.addr, bytes(self.cur))
        super()._end()


class Clock:
    """The clock chip: it goes on by one second every SECOND ticks and, when the program has asked for it, pulls
    its line then. It starts at 2026-01-01 00:00:00, as a clock whose battery is good. Always 24 hours; the alarms,
    the other rates of the line and the correction are only kept."""
    SECOND = 32_000_000

    def __init__(self, bus):
        self.bus = bus
        self.now = datetime.datetime(2026, 1, 1)
        self.weekday = (self.now.isoweekday() + 1) % 7    # 0-6, as the program writes them: Saturday is 0 [V]
        self.next_at = bus.ticks + self.SECOND
        self.regs = {a: bytes(1) for a in CLOCK_ADDRS}
        self.regs[CLOCK_STATUS1] = bytes((CLOCK_24H,))
        self.out = b""
        riic = bus.riic[CLOCK_RIIC]
        if riic.targets.addr in CLOCK_ADDRS:              # (an older snapshot, in the middle of a transfer)
            riic.targets.end()
        old, riic.targets = riic.targets, ClockTargets()
        riic.targets.__dict__.update(old.__dict__, chip=self)
        for addr, rw, data in old.log:                    # an older snapshot: what the program has set already
            if rw == "W" and data and addr in CLOCK_ADDRS and addr not in (CLOCK_STATUS1, CLOCK_TIME, CLOCK_TIME_ONLY):
                self.regs[addr] = data

    def carry_over(self, old: "Clock") -> None:
        self.now, self.weekday, self.regs = old.now, old.weekday, dict(old.regs)
        self.next_at = self.bus.ticks + max(0, old.next_at - old.bus.ticks)

    # --- the bus side ---
    def select(self, addr: int) -> None:
        """A transfer starts: the time is taken once, so that it does not move on while it is read."""
        if addr in (CLOCK_TIME, CLOCK_TIME_ONLY):
            t = self.now
            bcd = [(n // 10) << 4 | n % 10 for n in (t.year % 100, t.month, t.day, self.weekday, t.hour, t.minute,
                                                     t.second)]
            bcd[4] |= 0x40 if t.hour >= 12 else 0         # the afternoon's mark is there with 24 hours too [G]
            self.out = bytes(map(_reversed, bcd if addr == CLOCK_TIME else bcd[4:]))
        else:
            self.out = self.regs[addr]

    def byte(self, i: int) -> int:
        return self.out[i] if i < len(self.out) else 0xFF

    def written(self, addr: int, data: bytes) -> None:
        if addr == CLOCK_STATUS1:
            if data[0] & CLOCK_RESET:
                self.regs = {a: bytes(1) for a in CLOCK_ADDRS}
                self._set(datetime.datetime(2000, 1, 1), 0)
            self.regs[addr] = bytes((data[0] & CLOCK_KEPT,))
        elif addr == CLOCK_TIME and len(data) >= 7:
            self._take(data[:7])
        elif addr == CLOCK_TIME_ONLY and len(data) >= 3:
            self.select(CLOCK_TIME)
            self._take(self.out[:4] + data[:3])
        elif addr not in (CLOCK_TIME, CLOCK_TIME_ONLY):
            self.regs[addr] = data

    def _take(self, data: bytes) -> None:
        """Set the time; a value that cannot be becomes the lowest one of its kind [G]."""
        def num(b: int, low: int, high: int) -> int:
            n = (b >> 4) * 10 + (b & 15)
            return n if b & 15 < 10 and low <= n <= high else low
        b = [_reversed(x) for x in data]
        year, month = 2000 + num(b[0], 0, 99), num(b[1], 1, 12)
        days = ((datetime.date(year, month, 28) + datetime.timedelta(days=4)).replace(day=1)
                - datetime.timedelta(days=1)).day
        self._set(datetime.datetime(year, month, num(b[2], 1, days), num(b[4] & 0x3F, 0, 23), num(b[5], 0, 59),
                                    num(b[6], 0, 59)), num(b[3], 0, 6))

    def _set(self, now: datetime.datetime, weekday: int) -> None:
        self.now, self.weekday = now, weekday
        self.next_at = self.bus.ticks + self.SECOND       # a whole second from here
        self.bus.gate_touch(CLOCK_GATE)

    # --- the time ---
    def update(self) -> None:
        if self.bus.ticks < self.next_at:
            return
        n = 1 + (self.bus.ticks - self.next_at) // self.SECOND
        self.next_at += n * self.SECOND
        t = self.now + datetime.timedelta(seconds=n)
        self.weekday = (self.weekday + (t.date() - self.now.date()).days) % 7
        self.now = t.replace(year=2000 + t.year % 100)
        if self.regs[CLOCK_STATUS2][0] & CLOCK_INT2_MODE == CLOCK_INT2_PULSES and self.regs[CLOCK_INT2][0] & CLOCK_1HZ:
            self.bus._put(IRQRR, 2, self.bus._get(IRQRR, 2) | 1 << CLOCK_IRQ)

    def c_gates(self, q) -> list:
        return [(self.update, CLOCK_GATE, CLOCK_GATE + 4, lambda: self.next_at, "")]


# Snapshots made before board.py name these here.
Ssif7300, _new_ssif7300 = Ssif16, _new_ssif16

IC7300 = Board(
    name=BOARD,
    parts=(("sync_rx", lambda bus: SyncRx(bus, SYNC_RX_CHANNEL)),
           ("front", lambda bus: FrontLink(bus, FRONT_CHANNEL)),
           ("wdt", Wdt),
           ("stb_ack", _standby_acks),
           ("civ", lambda bus: {n: CivBus(bus, n) for n in CIV_CHANNELS}),
           ("clock", Clock)),
    updates=("wdt", "front", "civ", "clock"),
    riic=RIIC_CHANNELS, eeprom=(EEPROM_RIIC, EEPROM_ADDRS),
    pins_low=((SEND_PORT, SEND_BIT),),
    power_key=(POWER_PORT, POWER_BIT, POWER_IRQ - 32),
    ram=((0, 0x00100000),))                      # CS0: nothing is there (emu_unicorn/run7300.py)


def _new_bus7300() -> "Bus7300":
    return Bus7300.__new__(Bus7300)


class Bus7300(BoardBus):
    desc = IC7300

    def __reduce__(self):
        return (_new_bus7300, (), self.__getstate__())
