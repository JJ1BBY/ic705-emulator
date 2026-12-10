"""The main CPU's end of the sub-CPU link, driven against the sub-CPU model.

Pins and order follow notes/sub-cpu-link.md (both firmwares read; the pairing of the
lines is inferred from the two orders matching):

    sub PC13 <- main P7_11  request: low while the main wants to send
    sub PB7  -> main P7_9   acknowledge: low when the sub is ready to receive
    sub PB4  -> main P5_4   attention: low when the sub has something to report (MISO when sending)
    sub PB5  <- main P5_3   window: low while the main listens (MOSI when the main sends)

Bytes go one at a time through Spi.exchange(); between bytes the sub-CPU runs for
BYTE_CYCLES (8 bits at about 2.08 MHz is 3.85 us; 62 cycles at 16 MHz).
"""

from __future__ import annotations

from typing import Callable

BYTE_CYCLES = 64
WINDOW_DELAY = 800          # the main turns its receiver on about 50 us after lowering P5_3 [G]


def escape(data: bytes) -> bytes:
    out = bytearray()
    for b in data:
        out += bytes([0xFF, b & 0x0F]) if b >= 0xFB else bytes([b])
    return bytes(out)


def unescape(body: bytes) -> bytes:
    out, esc = bytearray(), False
    for b in body:
        if esc:
            out.append(b + 0xF0)
            esc = False
        elif b == 0xFF:
            esc = True
        else:
            out.append(b)
    return bytes(out)


def command(a: int) -> bytes:
    """`FB Ax Ax FE` (a = 0xA1..0xA4)."""
    return bytes([0xFB, a, a, 0xFE])


def write(offset: int, data: bytes) -> bytes:
    """`FC <offset> <data> FE`: a write into the sub-CPU's 22-byte control image."""
    return bytes([0xFC, offset]) + escape(data) + bytes([0xFE])


class LinkError(Exception):
    pass


class Master:
    def __init__(self, bus, run: Callable[[int], None]):
        self.bus, self.run = bus, run
        g = bus.gpio
        self.req, self.ack, self.attn, self.win = (g["C"], 13), (g["B"], 7), (g["B"], 4), (g["B"], 5)
        self._set(self.req, 1)
        self._set(self.win, 1)
        self.log: list[tuple[str, bytes]] = []

    @staticmethod
    def _set(pin, level):
        port, n = pin
        port.set_input(n, level)

    @staticmethod
    def _get(pin) -> int:
        port, n = pin
        return port.level(n)

    def _wait(self, pin, level: int, cycles: int, what: str) -> None:
        step, left = 200, cycles
        while self._get(pin) != level:
            if left <= 0:
                raise LinkError(f"timeout waiting for {what}")
            self.run(step)
            left -= step

    def attention(self) -> bool:
        return self._get(self.attn) == 0

    def send(self, frame: bytes, timeout: int = 160_000) -> None:
        """Send one frame (the main's 0x2012087C)."""
        self._wait(self.ack, 1, timeout, "acknowledge idle (high)")
        self._set(self.req, 0)
        try:
            self._wait(self.ack, 0, timeout, "acknowledge (low)")
            for b in frame:
                self.bus.spi1.exchange(b)
                self.run(BYTE_CYCLES)
        finally:
            self._set(self.req, 1)
        self._wait(self.ack, 1, timeout, "acknowledge released")
        self.log.append(("->", frame))

    def receive(self, timeout: int = 160_000, max_bytes: int = 0x60) -> bytes:
        """Wait for attention, open a window and read one frame `FC ... FE` (unescaped body
        after FC: offset, data). Returns the raw frame bytes."""
        self._wait(self.attn, 0, timeout, "attention (PB4 low)")
        self._set(self.win, 0)
        self.run(WINDOW_DELAY)
        got = bytearray()
        try:
            for _ in range(max_bytes):
                b = self.bus.spi1.exchange(0xFF)
                self.run(BYTE_CYCLES)
                if not got and b != 0xFC:
                    continue
                got.append(b)
                if b == 0xFE:
                    break
        finally:
            self._set(self.win, 1)
        self.run(WINDOW_DELAY)
        if not got or got[-1] != 0xFE:
            raise LinkError(f"no complete frame (got {bytes(got).hex()})")
        self.log.append(("<-", bytes(got)))
        return bytes(got)


def status_update(table: bytearray, frame: bytes) -> None:
    """Copy a sub-CPU frame `FC off data FE` into the 54-byte status table (as 0x20120BC8)."""
    body = unescape(frame[1:-1])
    off, data = body[0], body[1:]
    if off + len(data) > len(table):
        raise LinkError(f"status frame past the table: offset {off}, {len(data)} bytes")
    table[off:off + len(data)] = data
