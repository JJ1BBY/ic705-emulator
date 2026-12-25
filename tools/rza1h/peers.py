"""Models of chips on the IC-705 board that talk to the RZ/A1H.

Everything here is inferred from the firmware's behaviour;
none of it comes from hardware documentation of the IC-705. No CPU emulator
is imported.
"""

from __future__ import annotations


class I2cTargets:
    """Byte-level I2C targets behind a controller model (used by machine.Riic).
    Every address answers (ACK) unless listed in `absent`. Each target is a
    register file with an auto-incrementing pointer set by the first
    `pointer_bytes` bytes written; unknown contents read as `fill`.
    Transactions are logged as (address, 'R'/'W', bytes).

    `before`: called before a controller in Python uses the targets, when a peer in C may still hold data
    bytes of the same bus (tools/rza1h/rzabus.py); it hands them on with write_lump / read_lump."""

    before = None

    def __init__(self, fill: int = 0xFF):
        self.fill = fill
        self.absent: set[int] = set()
        self.pointer_bytes: dict[int, int] = {}
        self.memory: dict[int, bytearray] = {}
        self.pointer: dict[int, int] = {}
        self.log: list[tuple[int, str, bytes]] = []
        self.addr = None
        self.rw = "W"
        self.cur = bytearray()
        self.addr_left = 0

    def _size(self, a: int) -> int:
        return 1 << (8 * self.pointer_bytes.get(a, 1))

    def _mem(self, a: int) -> bytearray:
        return self.memory.setdefault(a, bytearray([self.fill]) * self._size(a))

    def __getstate__(self) -> dict:
        if self.before is not None:
            self.before()
        return {k: v for k, v in self.__dict__.items() if k != "before"}

    def peek(self, n: int) -> bytes:
        """The next bytes read() would give (up to n; the end of the memory ends them); nothing moves."""
        if self.addr is None:
            return b""
        p = self.pointer.get(self.addr, 0)
        return bytes(self._mem(self.addr)[p:p + n])

    def read_lump(self, n: int) -> None:
        """n read()s whose bytes peek() gave."""
        p = self.pointer.get(self.addr, 0)
        self.cur += self._mem(self.addr)[p:p + n]
        self.pointer[self.addr] = (p + n) % self._size(self.addr)

    def write_lump(self, data: bytes) -> None:
        for b in data:
            self._write(b)

    def start(self, addr_byte: int) -> bool:
        if self.before is not None:
            self.before()
        return self._start(addr_byte)

    def write(self, byte: int) -> bool:
        if self.before is not None:
            self.before()
        return self._write(byte)

    def read(self) -> int:
        if self.before is not None:
            self.before()
        return self._read()

    def end(self) -> None:
        if self.before is not None:
            self.before()
        self._end()

    def _start(self, addr_byte: int) -> bool:
        self._end()
        self.addr, self.rw = addr_byte >> 1, "R" if addr_byte & 1 else "W"
        self.addr_left = self.pointer_bytes.get(self.addr, 1) if self.rw == "W" else 0
        if self.addr in self.absent:
            self.log.append((self.addr, self.rw + "?", b""))
            self.addr = None
            return False
        return True

    def _write(self, byte: int) -> bool:
        if self.addr is None:
            return False
        self.cur.append(byte)
        if self.addr_left:
            if self.addr_left == self.pointer_bytes.get(self.addr, 1):
                self.pointer[self.addr] = 0
            self.pointer[self.addr] = (self.pointer[self.addr] << 8) | byte
            self.addr_left -= 1
        else:
            p = self.pointer.get(self.addr, 0)
            self._mem(self.addr)[p] = byte
            self.pointer[self.addr] = (p + 1) % self._size(self.addr)
        return True

    def _read(self) -> int:
        if self.addr is None:
            return 0xFF
        p = self.pointer.get(self.addr, 0)
        b = self._mem(self.addr)[p]
        self.pointer[self.addr] = (p + 1) % self._size(self.addr)
        self.cur.append(b)
        return b

    def _end(self) -> None:
        if self.addr is not None:
            self.log.append((self.addr, self.rw, bytes(self.cur)))
        self.addr, self.cur = None, bytearray()


def _new_i2cbb() -> "I2cBitBangPeer":
    return I2cBitBangPeer.__new__(I2cBitBangPeer)


class I2cBitBangPeer:
    """Slave side of a bit-banged I2C bus on two port pins (experimental).

    The firmware drives SCL push-pull and SDA open-drain (direction register),
    so the levels come from Ports.driven(); this model can pull SDA low for
    ACK and for read data. Bytes go to an I2cTargets, which may be shared with
    a RIIC controller model on the same pins.

    Seen on the IC-705 (P1_0 / P1_1, which are also RIIC0SCL / RIIC0SDA):
    address 0x53 with 2-byte addresses and 16-byte reads, like a 64 KiB
    serial EEPROM; a single read probe of 0x7F."""

    def __init__(self, ports, port: int, scl: int, sda: int, targets: I2cTargets | None = None):
        self.ports = ports
        self.port, self.scl_bit, self.sda_bit = port, scl, sda
        self.targets = targets if targets is not None else I2cTargets()
        self.drive = 1                      # our SDA output (0 pulls low)
        self.scl = 1
        self.sda = 1
        self.phase = "idle"                 # idle, addr, write, read, ack_out, ack_in, ...
        self.bits = 0
        self.nbits = 0
        self.out_byte = 0
        self.next_phase = "idle"
        ports.pull_downs[(port, sda)] = lambda: self.drive
        ports.listeners.append(self._changed)

    @property
    def memory(self) -> dict[int, bytearray]:
        return self.targets.memory

    def listen_ports(self) -> set:
        """The ports whose changes this listener looks at (C-2.2-15)."""
        return {self.port}

    def __reduce__(self):
        """Sorted state, as the C version (rzabus CI2c, C-2.2-15) pickles it."""
        return (_new_i2cbb, (), dict(sorted(self.__dict__.items())))

    @property
    def log(self) -> list[tuple[int, str, bytes]]:
        return self.targets.log

    def _changed(self, n: int) -> None:
        if n != self.port:
            return
        scl = self.ports.driven(self.port, self.scl_bit)
        sda = self.ports.driven(self.port, self.sda_bit) & self.drive
        if scl and self.scl and self.sda and not sda:           # START / repeated START
            self.targets.end()
            self.phase, self.bits, self.nbits, self.drive = "addr", 0, 0, 1
        elif scl and self.scl and not self.sda and sda:         # STOP
            self.targets.end()
            self.phase, self.drive = "idle", 1
        elif scl and not self.scl:                              # SCL rising: sample
            self._rising(sda)
        elif not scl and self.scl:                              # SCL falling: drive
            self._falling()
        self.scl = scl
        self.sda = self.ports.driven(self.port, self.sda_bit) & self.drive

    def _rising(self, sda: int) -> None:
        if self.phase in ("addr", "write"):
            self.bits = (self.bits << 1) | sda
            self.nbits += 1
        elif self.phase == "ack_in":                            # master ACK after a read byte
            self.phase = "read_next" if sda == 0 else "idle_read"

    def _falling(self) -> None:
        if self.phase in ("addr", "write") and self.nbits == 8:
            byte, self.nbits, self.bits = self.bits, 0, 0
            if self.phase == "addr":
                ok = self.targets.start(byte)
                self.next_phase = "read" if byte & 1 else "write"
            else:
                ok = self.targets.write(byte)
                self.next_phase = "write"
            self.drive = 0 if ok else 1
            self.phase = "ack_out" if ok else "idle"
        elif self.phase == "ack_out":
            self.drive = 1
            self.phase = self.next_phase
            if self.phase == "read":
                self._load_read_byte()
                self._drive_bit()
        elif self.phase == "read":
            if self.nbits < 8:
                self._drive_bit()
            else:
                self.drive, self.phase = 1, "ack_in"
        elif self.phase == "read_next":
            self.phase = "read"
            self._load_read_byte()
            self._drive_bit()
        elif self.phase == "idle_read":
            self.drive, self.phase = 1, "idle"

    def _load_read_byte(self) -> None:
        self.out_byte = self.targets.read()
        self.nbits = 0

    def _drive_bit(self) -> None:
        self.drive = (self.out_byte >> (7 - self.nbits)) & 1
        self.nbits += 1


class PanelLink:
    """The sub-CPU on SCIF3 (the model is inferred from the firmware).

    Main -> sub-CPU (send 0x2012087C, frame builder 0x20120790):
      `FB A1 A1 FE`, `FB A2 A2 FE`, `FB A3 A3 FE`, `FB A4 A4 FE`: bare
      commands (types 0, 1, 2, 4; A3 precedes power-off).
      `FC <off> <data...> FE`: write `data` into the sub-CPU's 22-byte control
      image at `off` (the main keeps its copy at RAM 0x2049953D and sends only
      the bytes that changed; `FC 00 FE` is an empty write). No direct reply.
    Sub-CPU -> main: `FC <off> <data...> FE` into the 54-byte status table at
    RAM 0x20499553 (+off); 0xFF escapes the next byte (value + 0xF0).

    Lines: P5_4 (sub-CPU -> main, active low) = "a status frame is ready";
    P5_3 (main -> sub-CPU, active low) = "receive window open" (0x20120B3C
    lowers it, link state 0x2049953C = 2, and TGI4C turns the receiver on
    0x640 MTU2 counts later; the receive ISR raises it at FE, state 0).
    The main opens a window only after it has seen P5_4 low: right after a
    command that expects an answer (0x2012100C, 0x201210D0, 0x20121414,
    0x201218D0 poll P5_4 for a while), or from its periodic poll 0x201214D0
    when it has nothing to send. State 2 has no timeout, so the sub-CPU must
    answer every window with exactly one frame.

    This model asserts P5_4 after every `FC` frame it receives, every
    `period` ticks, and on send_status()/press_key()/release_keys(); it sends
    one full status frame per window, `delay` ticks after the receiver is on,
    and releases P5_4 when it does."""

    STATUS_LEN = 53
    PORT_ATTN = (5, 4)          # sub-CPU -> main, low = report ready
    PORT_WINDOW = (5, 3)        # main -> sub-CPU, low = receive window open

    # class defaults: snapshots made with the older model lack these
    attn = False
    period = 640_000            # 20 ms at 32 MHz (a guess: the real rate is unknown)
    next_report_at = 0
    window_served = False
    attn_installed = False
    reports_requested = 0

    def __init__(self, bus, scif, fill: int = 0x00, delay: int = 3200):
        self.bus = bus
        self.scif = scif
        self.fill = fill
        self.delay = delay                    # 3200 ticks = 100 us at 32 MHz
        self.owed = 0                         # kept for older scripts; unused
        self.ready_at = None
        self.seen = 0
        self.frames_in: list[bytes] = []
        self.replies = 0
        self.status = self.default_status()
        self._install()

    def _install(self) -> None:
        ports = self.bus.ports
        ports.inputs[self.PORT_ATTN[0]] |= 1 << self.PORT_ATTN[1]   # no fixed low any more
        ports.pull_downs[self.PORT_ATTN] = self.attn_level
        self.attn_installed = True

    def attn_level(self) -> int:
        return 0 if self.attn else 1

    def request_report(self) -> None:
        if not self.attn:
            self.reports_requested += 1
        self.attn = True

    def update(self) -> None:
        if not self.attn_installed and getattr(self.bus, "ports", None) is not None:
            self._install()
        tx = self.scif.tx
        while True:
            end = tx.find(0xFE, self.seen)
            if end < 0:
                break
            frame = bytes(tx[self.seen:end + 1])
            self.frames_in.append(frame)
            self.seen = end + 1
            if frame[:1] == b"\xfc":
                self.request_report()          # answer a control write with a status
        if self.period and self.bus.ticks >= self.next_report_at:
            self.next_report_at = self.bus.ticks + self.period
            self.request_report()
        ports = self.bus.ports
        window = not ports.driven(*self.PORT_WINDOW)
        if not window:
            self.window_served = False
        receiving = self.bus._get(self.scif.base + 0x08, 2) & 0x10     # RE
        if not (window and receiving) or self.window_served:
            self.ready_at = None
            return
        if self.ready_at is None:
            self.ready_at = self.bus.ticks + self.delay    # answer after RE is on
        if not self.scif.rx and self.bus.ticks >= self.ready_at:
            self.scif.rx += self.status_frame()
            self.replies += 1
            self.window_served = True
            self.attn = False                              # P5_4 back high
            self.ready_at = None
    status: bytes | None = None   # class default: older snapshots lack it

    # Bytes 0-2 are the set's own band settings (the SUB CPU keeps them; the main program makes its receive list from
    # them, 0x20098B50). What each bit of byte 0 does was found by trying them one at a time in the emulator:
    BAND_30_74 = 0x01           # receives 30-74.8 MHz too (with the 50 MHz band)
    BAND_VHF_146 = 0x20         # the VHF range ends at 146 MHz (without it: 199.999999)
    BAND_UHF_430_440 = 0x40     # the UHF range is 430-440 MHz (without it: 400-470)
    # Together: 0.03-146 and 430-440 MHz, what the Japanese manual gives as the receiver's range (20-1). A real set's
    # bytes have not been seen; the other bits stay 0.
    BANDS = bytes([BAND_30_74 | BAND_VHF_146 | BAND_UHF_430_440, 0, 0])

    @staticmethod
    def default_status(monitor: int = 0, temperature: int = 512, supply: int = 0x300) -> bytes:
        """A plausible status table, still without the sub-CPU's version (version_is()): the ten 14-bit monitor values
        (bytes 31-50, `hi << 7 | lo`) at `monitor`, except bytes 43-44, the
        temperature, accepted in 7..982 (0x200608CC, else the program
        reports its sensor as broken). The other monitor values stay 0: a non-zero one (read by
        0x200B55DC / 0x2000CA84, value >> 2 > 20) changes the start-up path,
        and with all of them at 512 the radio kept starting and shutting
        down (seen once).
        `supply` goes to bytes 47-48, which the firmware stores at 0x203E1DD2
        and reads as the supply voltage (0x2000D414: value >> 2 below 0x79 =
        low, the "low battery" state that inhibits transmit; 0x84 and up = OK).
        0x300 boots to the normal state with the 10 W scale. Its scale in volts
        is not known."""
        st = bytearray(PanelLink.STATUS_LEN)
        st[0:3] = PanelLink.BANDS
        for i in range(31, 51, 2):
            st[i], st[i + 1] = monitor >> 7, monitor & 0x7F
        st[43], st[44] = temperature >> 7, temperature & 0x7F
        st[47], st[48] = supply >> 7, supply & 0x7F
        return bytes(st)

    def version_is(self, version: str) -> None:
        """The sub-CPU's version 'd.dd-xxx' in both version slots (bytes 3-8 and 9-14, "b3.b4b5-b6b7b8"), unless the
        status has one: the program compares it (0x20079A70 in 1.40)."""
        if self.status is not None and not any(self.status[3:15]):
            six = (version[0] + version[2:4] + version[5:8]).encode("ascii")
            self.status = self.status[:3] + 2 * six + self.status[15:]

    # Key matrix rows 0 and 1 are status bytes 51 and 52 (0x201214D0 decodes
    # them; the key scanner 0x2007F010 turns row*8+bit into the program's key codes).
    # Row 1 bit 2 closes a dialog (EXIT, a guess).
    KEY_ROWS = (51, 52)

    def send_status(self) -> None:
        """Ask the main CPU to read the status now (P5_4 low)."""
        self.request_report()

    def press_key(self, row: int, bit: int) -> None:
        st = bytearray(self.status if self.status is not None else bytes([self.fill]) * self.STATUS_LEN)
        st[self.KEY_ROWS[row]] |= 1 << bit
        self.status = bytes(st)
        self.send_status()

    def release_keys(self) -> None:
        st = bytearray(self.status if self.status is not None else bytes([self.fill]) * self.STATUS_LEN)
        for i in self.KEY_ROWS:
            st[i] = 0
        self.status = bytes(st)
        self.send_status()

    def status_frame(self) -> bytes:
        """`status` (53 bytes) if set, else all `fill`. Bytes 3-8 and 9-14 are
        turned into version strings "b3.b4b5-b6b7b8" by 0x201212F4."""
        data = self.status if self.status is not None else bytes([self.fill]) * self.STATUS_LEN
        body = bytearray([0x00])                      # offset 0
        for b in data[:self.STATUS_LEN]:
            if b >= 0xFB:
                body += bytes([0xFF, b - 0xF0])
            else:
                body.append(b)
        return bytes([0xFC]) + bytes(body) + bytes([0xFE])


class PanelHandshake:
    """P7_11 (request, from the RZ/A1H) and P7_9 (acknowledge, to it) of the
    panel link (experimental guess).

    The send routine 0x2012087C (1) waits for P7_9 high, (2) writes P7_11 low,
    (3) waits for P7_9 low, (4) sends the frame by DMA. After a frame that
    has no reply, the TGI4C handler raises P7_11 again; after a frame with a
    reply it does not, so the next send writes P7_11 low while it is already
    low. A plain copy of P7_11 therefore fails. This model pulls P7_9 low on
    every write that requests P7_11 low, and releases it when the peer has
    received a complete frame or when P7_11 goes high."""

    PORT, REQ, ACK = 7, 11, 9

    def __init__(self, ports, panel, request: tuple | None = None, ready: tuple | None = None):
        """request, ready: other pins, (port, bit) each (the IC-9700's SUB CPU: P5_5 and P0_5)."""
        self.panel = panel
        self.low = False
        self.frames_at = 0
        if request:
            self.PORT, self.REQ = request
        ports.pull_downs[ready or (self.PORT, self.ACK)] = lambda: 0 if self.low else 1
        ports.out_writes.append(self._write)

    def listen_ports(self) -> set:
        """The ports whose writes this out_writes entry looks at (C-2.2-15)."""
        return {self.PORT}

    def _write(self, port: int, mask: int, value: int) -> None:
        if port != self.PORT or not mask >> self.REQ & 1:
            return
        if value >> self.REQ & 1:
            self.low = False
        else:
            self.low = True
            self.frames_at = len(self.panel.frames_in)

    def update(self) -> None:
        if self.low and len(self.panel.frames_in) > self.frames_at:
            self.low = False


def eeprom_physical(addr: int) -> tuple[int, int]:
    """Logical EEPROM address used by the firmware -> (I2C address, 16-bit
    address). Derived from 0x2005C41C: physical = (bit6 << 17) +
    ((addr >> 7) << 6) + (addr & 63), so each 128-byte logical block is split
    into two 64-byte pages that land 128 KiB apart; bits 17:16 of the physical
    address go into the low bits of the I2C address 0x50-0x53 (checked with
    the version-string read: logical 0x3FCC0 -> 0x53 / 0xFE40)."""
    phys = (((addr >> 6) & 1) << 17) + ((addr >> 7) << 6) + (addr & 63)
    return 0x50 | (phys >> 16) & 3, phys & 0xFFFF


def eeprom_write_logical(targets: I2cTargets, addr: int, data: bytes) -> None:
    """Store `data` at logical EEPROM address `addr` (see eeprom_physical)."""
    for i, b in enumerate(data):
        dev, a = eeprom_physical(addr + i)
        targets.pointer_bytes[dev] = 2
        targets._mem(dev)[a] = b


EEPROM_BANDS = 0x3FC81          # the program's own copy of the SUB CPU's bytes 0-2 and a zero (0x20098424)


def eeprom_match_bands(targets: I2cTargets) -> bool:
    """An IC-705 settings memory made while PanelLink said 0 0 0 gets its BANDS. Otherwise the program finds that the
    SUB CPU says something else than its copy and sets the memory channels back, once. True: it was changed. Any
    other value (a real set's, or a blank memory) stays."""
    places = [eeprom_physical(EEPROM_BANDS + i) for i in range(4)]
    if any(targets._mem(dev)[a] for dev, a in places):
        return False
    eeprom_write_logical(targets, EEPROM_BANDS, PanelLink.BANDS)
    return True


class SpiFlashPeer:
    """Serial flash on an RSPI channel that answers READ (0x03 + 24-bit
    address) from `image`; other commands read as 0xFF. A transfer ends when
    the RSPI turns SPE off (Rspi.select_end). On the IC-705, RSPI channel 4
    holds the 2 MiB part_a image; the image comes from
    the user's DAT at run time."""

    def __init__(self, image: bytes):
        self.image = image
        self.cmd: list[int] = []
        self.addr = None
        self.log: list[tuple[int, int]] = []        # (command, address)

    def byte(self, ch: int, b: int) -> int:
        if self.addr is not None:
            out = self.image[self.addr % len(self.image)]
            self.addr += 1
            return out
        self.cmd.append(b)
        if len(self.cmd) == 4 and self.cmd[0] == 0x03:
            self.addr = (self.cmd[1] << 16) | (self.cmd[2] << 8) | self.cmd[3]
            self.log.append((0x03, self.addr))
        return 0xFF

    def end(self, ch: int) -> None:
        if self.cmd and self.addr is None:
            self.log.append((self.cmd[0], -1))
        self.cmd, self.addr = [], None


class SubCpuLink:
    """Peer on SCIF4 (experimental; taken to be the sub CPU).

    The main CPU sends frames `FE F1 <command> [data] FD`; the receive side
    (0x20015B68) accepts `FE F1 <command> <data...> FD` and dispatches on the
    command (0x20015994). `replies` maps a command to the data bytes to send
    back (e.g. 0x0F: 16 bytes, copied to RAM 0x20387BD4); commands without an
    entry get no reply, as before. `delay` ticks after a frame the reply is
    put into the SCIF receive FIFO."""

    def __init__(self, bus, scif, delay: int = 3200):
        self.bus, self.scif, self.delay = bus, scif, delay
        self.replies: dict[int, bytes] = {}
        self.frames: list[bytes] = []
        self.seen = 0
        self.pending: list[tuple[int, bytes]] = []

    def update(self) -> None:
        tx = self.scif.tx
        while True:
            end = tx.find(0xFD, self.seen)
            if end < 0:
                break
            frame = bytes(tx[self.seen:end + 1])
            self.seen = end + 1
            self.frames.append(frame)
            if len(frame) >= 4 and frame[0] == 0xFE and frame[2] in self.replies:
                reply = b"\xfe" + frame[1:3] + self.replies[frame[2]] + b"\xfd"
                self.pending.append((self.bus.ticks + self.delay, reply))
        while self.pending and self.bus.ticks >= self.pending[0][0]:
            self.scif.rx += self.pending.pop(0)[1]


def nmea(body: str) -> bytes:
    """`$body*CS\r\n` with the NMEA 0183 checksum (XOR of the body)."""
    cs = 0
    for ch in body.encode("ascii"):
        cs ^= ch
    return f"${body}*{cs:02X}\r\n".encode("ascii")


CRLF = bytes([13, 10])


class GpsReceiver:
    """What a GPS receiver says once a second: RMC, GGA, GSA and GSV of a position, a course and a clock that the
    user of the emulator sets (GpsPeer, ExternalGps)."""

    # position (degrees, + = N/E) and the date of second 0 (day, month, two-digit year);
    # class defaults so older snapshots get them too
    lat = 0.0
    lon = 0.0
    fix = True                     # False: RMC status V, GGA quality 0, GSA mode 1 (no position)
    speed_kn = 0.0                 # RMC speed over ground (knots) and course (degrees true): the
    course = 0.0                   # radio's heading-up compass
    date = (1, 1, 26)
    start_seconds = 0              # seconds of day at second 0
    seconds = 0                    # since the receiver started

    @staticmethod
    def _dm(value: float, deg_digits: int) -> tuple[str, str]:
        hemi = 0 if value >= 0 else 1
        v = abs(value)
        d = int(v)
        m = (v - d) * 60
        return f"{d:0{deg_digits}d}{m:07.4f}", hemi

    def sentences(self) -> bytes:
        s = self.seconds + self.start_seconds
        day_add, s = divmod(s, 86400)
        hh, mm, ss = s // 3600, (s // 60) % 60, s % 60
        t = f"{hh:02d}{mm:02d}{ss:02d}.00"
        la, lh = self._dm(self.lat, 2)
        lo, oh = self._dm(self.lon, 3)
        ns, ew = "NS"[lh], "EW"[oh]
        d, mo, y = self.date
        d += day_add                                   # (no month roll-over; tests stay within a day)
        st, q, mode = ("A", 1, 3) if self.fix else ("V", 0, 1)
        rmc = nmea(f"GPRMC,{t},{st},{la},{ns},{lo},{ew},{self.speed_kn:.1f},{self.course % 360:.1f},"
                   f"{d:02d}{mo:02d}{y:02d},,,{'A' if self.fix else 'N'}")
        gga = nmea(f"GPGGA,{t},{la},{ns},{lo},{ew},{q},08,1.0,40.0,M,0.0,M,,")
        # fix mode and satellites (some receivers' users need them for a valid position)
        gsa = nmea(f"GPGSA,A,{mode},01,03,06,09,12,17,19,22,,,,,1.8,1.0,1.5")
        sats = [(1, 45, 30, 42), (3, 60, 90, 45), (6, 30, 150, 40), (9, 20, 210, 38),
                (12, 70, 270, 47), (17, 15, 320, 35), (19, 50, 10, 44), (22, 25, 120, 39)]
        gsv = b""
        for i in range(2):
            part = ",".join(f"{n:02d},{e:02d},{a:03d},{c:02d}" for n, e, a, c in sats[4 * i:4 * i + 4])
            gsv += nmea(f"GPGSV,2,{i + 1},08,{part}")
        return rmc + gga + gsa + gsv


class GpsPeer(GpsReceiver):
    """GPS receiver on SCIF2 (experimental; from the
    firmware's driver at 0x20122xxx-0x20124xxx).

    The firmware sends commands `@NAME args<CR><LF>` (GSTP, GVI, GSOP, GSBA, BSSL,
    ABPT, ABUP, AEPS, GTIM, PSPM, GNS, GSP/GCD, BUP) and waits up to 5 s for
    `[NAME] Done<CR><LF>` (for `@GVI` a version line comes first). After GSP or
    GCD the receiver is running and the model sends RMC (status A) and GGA
    (quality 1) once a second for a neutral, made-up fix (latitude and
    longitude 0, a clock counting up from 2026-01-01 00:00:00); GSTP or BUP
    stops it. Bytes go through Scif.rx_paced (one per interrupt)."""

    VERSION = b"EMU01,0"

    def __init__(self, bus, scif, period: int = 32_000_000):
        self.bus, self.scif, self.period = bus, scif, period
        self.next_at = period
        self.seconds = 0
        self.sent = 0
        self.seen = 0
        self.running = False
        self.commands: list[str] = []

    def _out(self, data: bytes) -> None:
        self.scif.paced().extend(data)

    def update(self) -> None:
        tx = self.scif.tx
        while True:
            end = tx.find(CRLF, self.seen)
            if end < 0:
                break
            line = bytes(tx[self.seen:end]).decode("ascii", "replace")
            self.seen = end + 2
            if not line.startswith("@"):
                continue
            name = line[1:].split(" ")[0]
            self.commands.append(line)
            if name == "GVI":
                self._out(self.VERSION + CRLF)
            self._out(f"[{name}] Done".encode() + CRLF)
            if name in ("GSP", "GCD"):
                self.running = True
            elif name in ("GSTP", "BUP"):
                self.running = False
        if self.bus.ticks < self.next_at:
            return
        self.next_at = self.bus.ticks + self.period
        self.seconds += 1
        if self.running and self.bus._get(self.scif.base + 0x08, 2) & 0x10:   # SCSCR RE
            self._out(self.sentences())
            self.sent += 1


NOWHERE = 0xFFFFFFE0             # an address no access reaches: a gate that only time opens


class ExternalGps(GpsReceiver):
    """A receiver on a cable at the radio's data jack (the IC-9700's [DATA], SCIF5): it takes no commands and talks
    once a second while it is plugged in. It is not, until plug(). The bytes come at Scif.RX_BYTE_TICKS, faster than
    the 9600 baud of the radio's setting."""

    plugged = False
    GATE = NOWHERE + 8              # its own: plug() wakes it (Bus.gate_touch)

    def __init__(self, bus, scif, period: int = 32_000_000):
        self.bus, self.scif, self.period = bus, scif, period
        self.next_at = 0
        self.sent = 0

    def plug(self, there: bool = True) -> None:
        if there and not self.plugged:
            self.next_at = self.bus.ticks + self.period
        self.plugged = bool(there)
        self.bus.gate_touch(self.GATE)       # the C version asks again when it has something to do

    def carry_over(self, old: "ExternalGps") -> None:
        """The radio was reset, the receiver was not."""
        for name, value in vars(old).items():
            if name not in ("bus", "scif", "next_at"):
                setattr(self, name, value)
        self.next_at = self.bus.ticks + self.period

    def update(self) -> None:
        if not self.plugged or self.bus.ticks < self.next_at:
            return
        self.next_at += self.period
        self.seconds += 1
        if self.bus._get(self.scif.base + 0x08, 2) & 0x10:                    # SCSCR RE
            self.scif.paced().extend(self.sentences())
            self.sent += 1

    def c_gates(self, q) -> list:
        return [(self.update, self.GATE, self.GATE + 4, lambda: self.next_at if self.plugged else q.INF, "")]


class DspVersionPeer:
    """The DSP/FPGA side of RSPI channel 3 and its P7_6 line (
    protocol decoded from the 1.40 program).

    Every frame is one 32-bit word, MSB first. The host writes a command only
    while P7_6 is low; to read it sends 80 00 00 00 (when P7_6 is low) and
    waits for P7_6 high (TINT105 = GIC 521) or a timeout, then clocks
    FF FF FF FF and takes the word shifted in; the reply's top nibble is its
    type (0xF = version). `E0 00 00 0X` (X = component << 1 | half) asks for
    a version: component 0 DSP(P), 1 FPGA, 2 DSP(D); the program compares half 0 of
    each (0x20079A70 in 1.40) with what it keeps itself (versions_are()). During the DSP load (RSPI4) P7_6 high
    means "keep sending"; the model holds it high until the host's
    end-of-load command 02 00 00 A0. Polls (80 00 00 00) get no answer.
    Guesses: that switch point, the reply delay, and half 1 of each version."""

    TINT = 521                 # TINT105 = P7_6 (RZ/A1H manual)
    VERSIONS: dict | None = None        # {(component, half): b"d.dd"}
    DIGITS = 1                 # the two digits after the version (a guess)
    REPLY_DELAY = 1000         # P0 ticks from a query to P7_6 high (a guess)
    # Experiments: a function () -> 32-bit word (or None) answering polls
    # (80 00 00 00) with status words; reply types are decoded by 0x20118EC0.
    # None = polls get no answer, as before.
    poll_reply = None

    def versions_are(self, dsp: str, fpga: str) -> None:
        """What the program wants of DSP(P), and of the FPGA and DSP(D) (tools/rza1h/program_form.py)."""
        half_1 = b"0.00"                                 # shown only
        self.VERSIONS = {(0, 0): dsp.encode("ascii"), (0, 1): half_1, (1, 0): fpga.encode("ascii"), (1, 1): half_1,
                         (2, 0): fpga.encode("ascii"), (2, 1): half_1}

    def __init__(self, bus=None):
        self.bus = bus
        self.frame: list[int] = []
        self.out: list[int] = []
        self.pending: list[bytes] = []
        self.ready_at = 0
        self.booting = True
        self.log: list[bytes] = []

    def level(self) -> int:
        """P7_6 as driven by the DSP side."""
        if self.booting:
            return 1
        return 1 if self.pending and self.bus.ticks >= self.ready_at else 0

    def byte(self, ch: int, b: int) -> int:
        if not self.frame:
            ready = self.bus is None or self.bus.ticks >= self.ready_at
            self.out = list(self.pending.pop(0)) if (b == 0xFF and self.pending and not self.booting and ready) else []
        self.frame.append(b)
        r = self.out.pop(0) if self.out else 0xFF
        if len(self.frame) == 4:
            frame, self.frame = bytes(self.frame), []
            self.log.append(frame)
            self._command(frame)
        return r

    def _command(self, f: bytes) -> None:
        w = int.from_bytes(f, "big")
        if w == 0x020000A0:
            self.booting = False
        if w == 0x80000000 and self.poll_reply is not None and not self.booting and not self.pending:
            word = self.poll_reply()
            if word is not None:
                self.pending.append((word & 0xFFFFFFFF).to_bytes(4, "big"))
                self.ready_at = (self.bus.ticks if self.bus else 0) + self.REPLY_DELAY
        if f[0] == 0xE0:
            if self.VERSIONS is None:
                self.bus.learn_versions()
            v = self.VERSIONS.get(((w >> 1) & 3, w & 1))
            if v:
                self.pending.append(bytes([0xF0 | self.DIGITS, v[0], v[2], v[3]]))
                self.ready_at = (self.bus.ticks if self.bus else 0) + self.REPLY_DELAY

    def update(self) -> None:
        g = self.bus.gic
        if g.is_enabled(self.TINT) and self.level():
            g.raise_irq(self.TINT)                     # level-sensitive pin interrupt


class DvDspPeer:
    """DV DSP on RSPI channel 0 (decoded from the driver at
    0x201FF90C-0x202027EC).
    
    Protocol as read from the 1.40 driver at 0x201FF90C-0x20202800:
      * one frame = <length L> <command> <L-2 data bytes> <0xFF>, L = bytes after
        the length byte (L <= 0x2D);
      * the host sends a frame with a TX DMA (0x20200160) and polls the DSP by
        clocking single 0xFF bytes (0x201FF944, SPRI0 handler 0x201FF960); the DSP
        answers 0xFF when it has nothing, or the length byte of its frame, after
        which the host clocks L more bytes with DMA (RX ch5 -> 0x205DA160) and the
        DMA-end handler 0x201FFE24 checks the length per command (0x201FFD28) and
        the 0xFF end byte, then dispatches on the command (0x201FFB28);
      * host command 0x00 (`03 00 00 FF`) is answered here with reply command 0x00,
        20 data bytes, which the driver copies to 0x205D9F4A; 0x20202044 then
        copies data[8:16] to the version struct +0x37 (the DV DSP version, whose
        first four characters 0x20079A70 compares) and data[0:8] to +0x3F.
    
    The contents of data[0:8] and data[16:20] are guesses."""

    VERSION: bytes | None = None    # b"d.dd-000"; the program says which (Bus.learn_versions)
    OTHER = b"9.99-000"             # data[0:8] -> struct +0x3F (meaning unknown; made up)

    def __init__(self, bus):
        self.bus = bus
        self.need = 0               # bytes still to come of a host frame
        self.frame = bytearray()
        self.out = bytearray()      # bytes the DSP shifts out on 0xFF polls
        self.log: list[tuple[int, str, bytes]] = []

    def version_reply(self) -> bytes:
        if self.VERSION is None:
            self.bus.learn_versions()
        data = self.OTHER + self.VERSION + b"\x00\x00\x00\x00"
        body = bytes([0x00]) + data + b"\xff"
        return bytes([len(body)]) + body

    def byte(self, ch: int, b: int) -> int:
        if self.need:
            self.frame.append(b)
            self.need -= 1
            if not self.need:
                self.handle(bytes(self.frame))
            return 0xFF
        if b != 0xFF and 1 <= b <= 0x2D:
            self.need, self.frame = b, bytearray()
            return 0xFF
        if b == 0xFF and self.out:
            return self.out.pop(0)
        return 0xFF

    def handle(self, frame: bytes) -> None:
        self.log.append((self.bus.ticks if self.bus else 0, "host", frame))
        if frame and frame[0] == 0x00:
            r = self.version_reply()
            self.out += r
            self.log.append((self.bus.ticks if self.bus else 0, "reply", r))
        elif frame and frame[0] == 0x01 and len(frame) >= 2:
            # the transmit state (from the firmware's code): the host's 01 1x (12 start, 11 sending, 10 end) is answered with
            # reply 0x02 whose first byte's bit0 is the command's bit0 [V: the firmware then builds and
            # sends its slow-data blocks (0x07) and ends; G: what the bits mean]
            r = bytes([4, 0x02, frame[1] & 1, 0x00, 0xFF])
            self.out += r
            self.log.append((self.bus.ticks if self.bus else 0, "reply", r))

    def update(self) -> None:
        pass


# ---- touch panel A/D converter (port 3, bit-banged) ----------------------
#
# Model of the IC-705's resistive-touch A/D converter (ADS7843 / TSC2046 style, guess)
# bit-banged on port 3 by the firmware (driver 0x2008E5BC, task 0x2008F65C).
#
# Pins (from the firmware's code and command tables):
#   P3_10  CS      output, low during a conversion (0x04100400 = CS high at the end)
#   P3_4   DCLK    output, DIN is latched on the rising edge, DOUT changes on the falling edge
#   P3_5   DIN     output, command bits (only the DMA table 0x202E54DC drives it)
#   P3_11  BUSY    input, high for one clock after the 8th command bit
#   P3_6   DOUT    input, 12 data bits MSB first after BUSY falls
#   P3_12  PENIRQ  input, low while the panel is touched
#
# Command byte: S A2 A1 A0 MODE SER/DFR PD1 PD0. The firmware sends 0xD0 (A = 101) for the
# value it stores as raw X and 0x90 (A = 001) for raw Y, 12-bit, differential, PD = 00.
#
# The peer holds no reference to the Unicorn object (snapshots pickle the Bus with dill).

# calibration as in RAM 0x20380474..0x20380483 (also the firmware's defaults, 0x2008D218)
DEFAULT_CAL = (3702, 3705, 413, 418, 3337, 3351, 651, 655)


def _interp(v: int, xs, ys, clamp_lo: bool, clamp_hi: bool) -> int:
    """Python copy of 0x20126DDC (piecewise-linear interpolation, unsigned 16-bit result)."""
    n = len(xs)
    i = 0
    while i < n and not xs[i] > v:
        i += 1
    if i == n and clamp_hi:
        return ys[n - 1]
    if i == 0 and clamp_lo:
        return ys[0]
    if i == 0:
        i = 1
    if i == n:
        i = n - 1
    x0, dx = xs[i - 1], (xs[i] - xs[i - 1]) & 0xFFFF
    y0, dy = ys[i - 1], ys[i] - ys[i - 1]
    while v < x0:
        x0 -= dx
        y0 -= dy
    d = (v - x0) & 0xFFFF
    r = y0 + (dy * d) // dx if dy >= 0 else y0 - ((-dy) * d) // dx
    return max(0, min(0xFFFF, r))


def raw_to_screen(rx: int, ry: int, cal=DEFAULT_CAL) -> tuple[int, int]:
    """Python copy of 0x2008D590 (x) and 0x2008D648 (y)."""
    c474, c476, c478, c47a, c47c, c47e, c480, c482 = cal
    a = _interp(ry, (c482, c47e), (c474, c476), True, True)
    b = _interp(ry, (c480, c47c), (c478, c47a), True, True)
    f = min(_interp(rx, (b, a), (25, 454), False, False), 479)
    a = _interp(rx, (c47a, c476), (c47c, c47e), True, True)
    b = _interp(rx, (c478, c474), (c480, c482), True, True)
    g = min(_interp(ry, (b, a), (25, 246), False, False), 271)
    return 479 - f, 271 - g


def screen_to_raw(x: int, y: int, cal=DEFAULT_CAL) -> tuple[int, int]:
    """Inverse of raw_to_screen: a linear first guess from the calibration, then the raw
    pair within +-64 counts whose firmware result is (x, y) and is nearest the guess."""
    c474, c476, c478, c47a, c47c, c47e, c480, c482 = cal
    xl, xr = (c474 + c476) / 2, (c478 + c47a) / 2       # raw X at screen x = 25 / 454
    yt, yb = (c47c + c47e) / 2, (c480 + c482) / 2       # raw Y at screen y = 25 / 246
    gx = round(xr + ((479 - x) - 25) * (xl - xr) / (454 - 25))
    gy = round(yb + ((271 - y) - 25) * (yt - yb) / (246 - 25))
    best = None
    for cx in range(max(0, gx - 64), min(4095, gx + 64) + 1):
        for cy in range(max(0, gy - 64), min(4095, gy + 64) + 1):
            sx, sy = raw_to_screen(cx, cy, cal)
            score = (abs(sx - x) + abs(sy - y), abs(cx - gx) + abs(cy - gy))
            if best is None or score < best[0]:
                best = (score, cx, cy)
    return best[1], best[2]


class TouchAdcPeer:
    """Chip side of the bit-banged touch A/D converter on port 3."""

    PORT = 3
    CS, DCLK, DIN, DOUT, BUSY, PENIRQ = 10, 4, 5, 6, 11, 12

    def __init__(self, ports, cal=DEFAULT_CAL):
        self.ports = ports
        self.cal = tuple(cal)
        self.pressed = False
        self.raw = {5: 2048, 1: 2048}       # channel (A2..A0) -> 12-bit value
        self.dout, self.busy = 0, 0
        self.cs, self.clk = 1, 0
        self.cmd, self.nbits = 0, 0         # command shift register, bits since start bit
        self.phase = "idle"                 # idle, cmd, busy, data
        self.shift, self.nout = 0, 0
        self.log: list[tuple[int, int]] = []  # (command byte, value sent)
        ports.pull_downs[(self.PORT, self.DOUT)] = lambda: self.dout
        ports.pull_downs[(self.PORT, self.BUSY)] = lambda: self.busy
        ports.pull_downs[(self.PORT, self.PENIRQ)] = lambda: 0 if self.pressed else 1
        ports.listeners.append(self._changed)

    # --- user side -------------------------------------------------------------
    def touch(self, x: int, y: int) -> tuple[int, int]:
        """Press the panel at screen (x, y); returns the raw (X, Y) the chip will report."""
        rx, ry = screen_to_raw(x, y, self.cal)
        self.touch_raw(rx, ry)
        return rx, ry

    def touch_raw(self, rx: int, ry: int) -> None:
        self.raw[5], self.raw[1] = rx & 0xFFF, ry & 0xFFF
        self.pressed = True

    def release(self) -> None:
        self.pressed = False

    # --- pin side --------------------------------------------------------------
    def listen_ports(self) -> set:
        """The ports whose changes this listener looks at (C-2.2-15)."""
        return {self.PORT}

    def _changed(self, n: int) -> None:
        if n != self.PORT:
            return
        p = self.ports
        cs = p.driven(self.PORT, self.CS)
        clk = p.driven(self.PORT, self.DCLK)
        if cs and not self.cs:                    # CS high: deselect, DOUT/BUSY tri-state
            self.phase, self.dout, self.busy = "idle", 0, 0
        elif not cs and self.cs:                  # CS low: wait for a start bit
            self.phase, self.nbits, self.cmd = "cmd", 0, 0
        if not cs:
            if clk and not self.clk:
                self._rising(p.driven(self.PORT, self.DIN))
            elif not clk and self.clk:
                self._falling()
        self.cs, self.clk = cs, clk

    def _rising(self, din: int) -> None:
        if self.phase in ("cmd", "data_cmd"):
            if self.nbits == 0 and not din:       # still waiting for the start bit
                return
            self.cmd = ((self.cmd << 1) | din) & 0xFF
            self.nbits += 1
            if self.nbits == 8:
                self.phase = "conv"

    def _falling(self) -> None:
        if self.phase == "conv":                  # falling edge of the 8th clock: BUSY high
            self.busy, self.phase = 1, "busy"
        elif self.phase == "busy":                # next falling edge: BUSY low, MSB out
            ch = (self.cmd >> 4) & 7
            v = self.raw.get(ch, 0) if self.pressed else 0
            if (self.cmd >> 3) & 1:               # 8-bit mode
                self.shift, self.nout = (v >> 4) & 0xFF, 8
            else:
                self.shift, self.nout = v & 0xFFF, 12
            self.log.append((self.cmd, v))
            self.busy, self.phase = 0, "data"
            self._next_bit()
        elif self.phase == "data":
            self._next_bit()

    def _next_bit(self) -> None:
        if self.nout > 0:
            self.nout -= 1
            self.dout = (self.shift >> self.nout) & 1
        else:
            self.dout = 0
            self.phase, self.nbits, self.cmd = "cmd", 0, 0   # another command may follow


class ConfigHandshake:
    """P2_2 (output of the RZ/A1H) and P2_3 (input to it): an answer pin that follows the
    request (T-2). A guess from the firmware, not from the hardware.

    The routine at 0x2011D0F0 (state machine, time limit 30 x 100 ms in RAM 0x20380BCE)
    (0) waits for P2_3 high, then drives P2_2 low (PSR2 0x40000); (1) waits for P2_3 to go
    low; (2) drives P2_2 high again, waits for P2_3 high; (3) waits for P2_7 high. That
    is the shape of a "reset the chip, it answers, release it, it answers" handshake with
    a DSP or an FPGA that is being configured (which one is not known). Without a peer
    P2_3 stayed high, state 1 never ended and the 3.0 s time limit ran out (measured). Here the chip answers at once: P2_3 is high when P2_2 is
    high (or released) and low while P2_2 is driven low. P2_7 stays high (pulled up)."""

    PORT, REQ, ACK = 2, 2, 3

    def __init__(self, ports):
        self.ports = ports

    def level(self) -> int:
        return self.ports.driven(self.PORT, self.REQ)
