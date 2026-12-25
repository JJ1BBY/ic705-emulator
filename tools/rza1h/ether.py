"""The RZ/A1H's Ethernet controller (ETHER, chapter 26 of R01UH0403EJ0700) and the PHY on its MII, as the IC-9700 has
them (the PHY at address 0).

The cable is out until plug(net). `net` is an object of this process (tools/rza1h/fakenet.py): there is no way from
here to a network of the PC. It has
    frame(now, data)   a frame the radio sent (no CRC)
    poll(now)          the frames for the radio that are due, a list of bytes
    next_at()          the tick of the next one, or None
    gone()             the cable was pulled out
    port               set to the Ether it hangs on: port.bus.gate_touch(port.GATE) when next_at() changes by itself

The program reads the PHY by hand over PIR about 50 times a second, 8 writes a bit: that part is in C (rzabus.c
phy_write, the same as Phy._write here). The rest runs only when frames come and go.
"""

from __future__ import annotations

from .peers import NOWHERE

BASE = 0xE8203000
TDLAR, TDFAR, TDFXR, TDFFR = BASE + 0x10, BASE + 0x14, BASE + 0x18, BASE + 0x1C
RDLAR, RDFAR, RDFXR, RDFFR = BASE + 0x30, BASE + 0x34, BASE + 0x38, BASE + 0x3C
EDMR, EDTRR, EDRRR, EESR, EESIPR = BASE + 0x400, BASE + 0x408, BASE + 0x410, BASE + 0x428, BASE + 0x430
ECMR, ECSR, ECSIPR, PIR = BASE + 0x500, BASE + 0x510, BASE + 0x518, BASE + 0x520
MAHR, MALR = BASE + 0x5C0, BASE + 0x5C8
ETHERI = 359

ACT, DLE, FP, FE = 1 << 31, 1 << 30, 3 << 28, 1 << 27          # descriptor word 0: valid, last of the list, position, error
TWBI = 1 << 26
EE_TWB, EE_TC, EE_TDE = 3 << 30, 1 << 29 | 1 << 21, 1 << 20
EE_FR, EE_RDE, EE_RFOF = 1 << 18, 1 << 17, 1 << 16
EC_PRM, EC_TE, EC_RE = 1, 1 << 5, 1 << 6
FIFO = 4096                                                    # the receive FIFO, bytes

# Phy.st (rzabus.c PH_*): in C or not, MDC as last written, ones in a row before a start (up to 32), bits of the
# transfer so far (0: none), those that count, MDI as the PHY drives it, the cable, the PHY's address, the register
# (+32: a write); then the registers.
PH_ON, PH_MDC, PH_ONES, PH_N, PH_SHIFT, PH_MDI, PH_LINK, PH_ADDR, PH_RN = range(9)
PH_REG, PH_LEN = 16, 48


class Phy:
    """The PHY behind PIR (MDC bit 0, MMD bit 1: the program drives the line, MDO bit 2, MDI bit 3): IEEE 802.3 clause
    22 transfers. With the cable in, the link is up at once at 100 Mbps full duplex, unless powered down."""

    RESET = {0: 0x3000, 1: 0x7809, 2: 0x0007, 3: 0xC0F1, 4: 0x01E1}      # 2, 3: the LAN8710A's number
    PARTNER = 0x45E1                                                    # register 5: what the other end offers

    def __init__(self, bus, addr: int = 0):
        self.bus, self._cb = bus, None
        self.st = [0] * PH_LEN
        self.st[PH_MDI], self.st[PH_ADDR] = 1, addr
        self._reset()
        bus.on_write(PIR, 4, self._write)
        bus.on_read(PIR, 4, self._read)

    def _reset(self) -> None:
        for n in range(32):
            self.st[PH_REG + n] = self.RESET.get(n, 0)

    # --- the state is in C while a C register space is attached (CBus._attach_phy) ---
    def state(self) -> list[int]:
        return list(self._cb.ph_arr) if self._cb is not None else list(self.st)

    def c_attach(self, cb) -> None:
        cb._attach_phy(self)

    def compare_state(self) -> dict:
        return {"st": [0, *self.state()[1:]], "_cb": None}

    def __getstate__(self) -> dict:
        return {**self.__dict__, **self.compare_state()}

    def cable(self, there: bool) -> None:
        (self.st if self._cb is None else self._cb.ph_arr)[PH_LINK] = int(there)

    # --- the same as rzabus.c phy_* ---
    def _value(self, n: int) -> int:
        s = self.st
        link = s[PH_LINK] and not s[PH_REG] & 0x0800           # (powered down: no link)
        if n == 1:
            return s[PH_REG + 1] | (0x24 if link else 0)       # negotiated, link up
        if n == 5:
            return self.PARTNER if link else 0
        return s[PH_REG + n]

    def _store(self, n: int, v: int) -> None:
        if n == 0 and v & 0x8000:
            self._reset()
        elif n == 0:
            self.st[PH_REG] = v & ~0x0200                      # "negotiate again" is done at once
        elif n not in (1, 2, 3, 5, 6):
            self.st[PH_REG + n] = v

    def _clock(self, bit: int) -> None:
        s = self.st
        if not s[PH_N]:                                        # 32 ones, then the start 01
            if bit:
                s[PH_ONES] = min(s[PH_ONES] + 1, 32)
            else:
                s[PH_N], s[PH_ONES], s[PH_SHIFT] = int(s[PH_ONES] == 32), 0, 0
            return
        s[PH_N] = n = s[PH_N] + 1
        if n <= 14:
            s[PH_SHIFT] = v = s[PH_SHIFT] << 1 | bit
            if n == 14:                                        # start, read 10 or write 01, the PHY, the register
                op = v >> 10 & 3
                if v >> 12 != 1 or op not in (1, 2) or v >> 5 & 31 != s[PH_ADDR]:
                    s[PH_N] = 0
                    return
                s[PH_RN] = v & 31 | (op == 1) << 5
                s[PH_SHIFT] = 0 if op == 1 else self._value(v & 31)
        elif s[PH_RN] < 32:                                    # a read: 0, then bit 15 first
            s[PH_MDI] = 0 if n == 15 else 1 if n == 32 else s[PH_SHIFT] >> (31 - n) & 1
        elif n > 16:
            s[PH_SHIFT] = s[PH_SHIFT] << 1 | bit
            if n == 32:
                self._store(s[PH_RN] & 31, s[PH_SHIFT])
        if n == 32:
            s[PH_N] = 0

    def _write(self, v: int) -> None:
        mdc = v & 1
        if mdc and not self.st[PH_MDC]:
            self._clock(v >> 2 & 1 if v & 2 else 1)
        self.st[PH_MDC] = mdc
        self.bus._put(PIR, 4, v & 7)

    def _read(self) -> int:
        return self.bus._get(PIR, 4) & 7 | self.st[PH_MDI] << 3


class Ether:
    """The controller: transmit and receive descriptors of 16, 32 or 64 bytes, one frame in one or more buffers, the
    status register and its interrupt. A frame leaves when EDTRR is written; one comes in when the net has it due, as
    long as a receive descriptor is free (else it waits in the FIFO, 4 KB; what does not fit is lost, RFOF)."""

    GATE = NOWHERE + 12                                        # its own: plug() and the net wake it (Bus.gate_touch)
    MIN_FRAME = 60

    def __init__(self, bus):
        self.bus, self.net = bus, None
        self.fifo: list[bytes] = []
        self.sent = self.received = self.lost = 0
        self.status = self.mac_status = 0                      # EESR, ECSR (a write reaches the register before its hook)
        self.phy = Phy(bus)
        bus._put(EESR, 4, 0)                                   # (a snapshot from before this model)
        for reg, fn in ((EDMR, self._edmr), (EDTRR, self._edtrr), (EDRRR, self._edrrr), (EESR, self._eesr),
                        (EESIPR, self._eesipr), (ECSR, self._ecsr)):
            bus.on_write(reg, 4, fn)

    # --- the cable ---
    def plug(self, net) -> None:
        """The other end of the cable goes in (None: it is pulled out)."""
        if self.net is not None and self.net is not net:
            self.net.gone()
            self.net.port = None
        self.net = net
        if net is not None:
            net.port = self
        self.phy.cable(net is not None)
        self.bus.gate_touch(self.GATE)

    def carry_over(self, old: "Ether") -> None:
        """The radio was reset; the PHY's power and the cable stayed."""
        self.plug(old.net)

    def c_attach(self, cb) -> None:
        self.phy.c_attach(cb)

    def compare_state(self) -> dict:
        return {"phy_st": self.phy.compare_state()["st"]}      # (emu_unicorn/compare.py leaves partners' partners out)

    # --- registers ---
    def _signal(self, bits: int = 0) -> None:
        """Status bits set; the interrupt is a level (asked for again while one stands)."""
        bus = self.bus
        self.status |= bits
        bus._put(EESR, 4, self.status)
        if self.status & bus._get(EESIPR, 4):
            bus.gic.raise_irq(ETHERI)

    def _eesr(self, v: int) -> None:
        self.status &= ~v                                      # (a 1 clears)
        self._signal()

    def _ecsr(self, v: int) -> None:
        self.mac_status &= ~v
        self.bus._put(ECSR, 4, self.mac_status)

    def _eesipr(self, v: int) -> None:
        self.bus._put(EESIPR, 4, v)
        self._signal()

    def _edmr(self, v: int) -> None:
        self.bus._put(EDMR, 4, v & ~3)
        if v & 3:                                              # both parts reset; the bits clear themselves
            self.fifo.clear()
            self.status = self.mac_status = 0
            for reg in (EDTRR, EDRRR, EESR, EESIPR, ECMR, ECSR, ECSIPR):
                self.bus._put(reg, 4, 0)

    def _edrrr(self, v: int) -> None:
        self.bus._put(EDRRR, 4, v & 1)
        self.bus.gate_touch(self.GATE)                         # what waits in the FIFO

    def _word(self, addr: int) -> int:
        return int.from_bytes(self.bus.mem_read(addr, 4), "little")

    def _next(self, first: int, at: int, last: bool) -> int:
        return self.bus._get(first, 4) if last else at + (16 << (self.bus._get(EDMR, 4) >> 4 & 3))

    def _edtrr(self, v: int) -> None:
        """Every valid descriptor from TDFAR on is sent now."""
        bus = self.bus
        if v & 3 != 3 or not bus._get(ECMR, 4) & EC_TE:
            bus._put(EDTRR, 4, v & 3)
            return
        at, frame, bits = bus._get(TDFAR, 4), b"", 0
        while True:
            d = self._word(at)
            if not d & ACT:
                break
            n, data = self._word(at + 4) >> 16, self._word(at + 8)
            frame += bytes(bus.mem_read(data, n))
            bus.mem_write(at, (d & (DLE | FP)).to_bytes(4, "little"))
            bus._put(TDFXR, 4, at)
            bus._put(TDFFR, 4, int(bool(d & DLE)))
            at = self._next(TDLAR, at, bool(d & DLE))
            bus._put(TDFAR, 4, at)
            if d & 1 << 28:                                    # the end of a frame
                self.sent += 1
                bits |= EE_TC | (EE_TWB if d & TWBI else 0)
                if self.net is not None:
                    self.net.frame(bus.ticks, frame.ljust(self.MIN_FRAME, b"\0"))
                frame = b""
        bus._put(EDTRR, 4, 0)
        self._signal(bits | (EE_TDE if frame else 0))
        bus.gate_touch(self.GATE)                              # the net may have an answer now

    def _wanted(self, frame: bytes) -> bool:
        bus = self.bus
        own = bus._get(MAHR, 4) << 16 | bus._get(MALR, 4)
        return bool(bus._get(ECMR, 4) & EC_PRM or frame[0] & 1 or int.from_bytes(frame[:6], "big") == own)

    def _deliver(self, frame: bytes) -> bool:
        """One frame into the next descriptors; False when there is none free (reception stops, RDE)."""
        bus = self.bus
        at, n, used = bus._get(RDFAR, 4), 0, []
        while n < len(frame):
            d = self._word(at)
            if not d & ACT or len(used) >= 64:
                bus._put(EDRRR, 4, 0)
                self._signal(EE_RDE)
                return False
            size = self._word(at + 4) >> 16
            if not size:
                raise ValueError(f"a receive descriptor at {at:#x} without a buffer")
            used.append((at, d, size))
            n += size
            at = self._next(RDLAR, at, bool(d & DLE))
        n = 0
        for k, (a, d, size) in enumerate(used):
            part = frame[n:n + size]
            bus.mem_write(self._word(a + 8), part)
            n += len(part)
            last = k == len(used) - 1
            bus.mem_write(a + 4, (size << 16 | (len(frame) if last else 0)).to_bytes(4, "little"))
            bus.mem_write(a, (d & DLE | (k == 0) << 29 | last << 28).to_bytes(4, "little"))
        bus._put(RDFXR, 4, used[-1][0])
        bus._put(RDFFR, 4, int(bool(used[-1][1] & DLE)))
        bus._put(RDFAR, 4, at)
        self.received += 1
        return True

    def update(self) -> None:
        if self.net is None:
            return
        on = self.bus._get(ECMR, 4) & EC_RE
        bits = self._drain()                                   # what waited for a descriptor
        for frame in self.net.poll(self.bus.ticks):
            frame = frame.ljust(self.MIN_FRAME, b"\0")
            if not on or not self._wanted(frame):
                continue
            if sum(map(len, self.fifo)) + len(frame) > FIFO:
                self.lost += 1
                bits |= EE_RFOF
                continue
            self.fifo.append(frame)
            bits |= self._drain()
        if bits:
            self._signal(bits)

    def _drain(self) -> int:
        bits = 0
        while self.fifo and self.bus._get(EDRRR, 4) & 1 and self._deliver(self.fifo[0]):
            self.fifo.pop(0)
            bits = EE_FR
        return bits

    def c_gates(self, q) -> list:
        def quiet():
            at = self.net.next_at() if self.net is not None else None
            return q.INF if at is None else at
        return [(self.update, self.GATE, self.GATE + 4, quiet, "")]
