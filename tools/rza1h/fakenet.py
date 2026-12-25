"""A small network inside this process, for the other end of the radio's LAN cable (tools/rza1h/ether.py).

It answers ARP and ping, gives an address by DHCP, looks names up (DNS over UDP) and has TCP servers. Names,
addresses and servers are the ones a test puts in; anything else gets no answer, or the refusal a real network would
give. Nothing here opens a socket of the PC: a frame goes from the radio's model to these functions and back
(tests/test_ether.py checks that no module for that is imported). And it only answers: it never opens a connection
to the radio, whose remote control (a way in for transmit requests) has no partner here.

    net = FakeNet(names={"rotate.aprs2.net": "203.0.113.7"})
    net.serve("203.0.113.7", 14580, lambda: Greeting([(0, b"# hello\\r\\n")]))
    bus.ether.plug(net)

Times are P0 ticks (32,000,000 a second).
"""

from __future__ import annotations

import collections
import struct

SECOND = 32_000_000
DELAY = SECOND // 1000                      # from a frame to its answer
SEGMENT = 1460
FIN, SYN, RST, PSH, ACK = 1, 2, 4, 8, 16
MASK = 0xFFFFFFFF


def address(text: str) -> bytes:
    parts = [int(x) for x in text.split(".")]
    if len(parts) != 4:
        raise ValueError(f"not an IPv4 address: {text!r}")
    return bytes(parts)


def dotted(raw: bytes) -> str:
    return ".".join(map(str, raw))


def checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    n = sum(struct.unpack(f">{len(data) // 2}H", data))
    while n >> 16:
        n = (n & 0xFFFF) + (n >> 16)
    return ~n & 0xFFFF


class Server:
    """One TCP connection's far end; a test overrides what it needs. `conn` is its Connection."""
    conn: "Connection"

    def opened(self) -> None: ...
    def received(self, data: bytes) -> None: ...
    def closed(self) -> None: ...                         # the radio closed or reset the connection


class Greeting(Server):
    """Says each (seconds after the opening, bytes) and keeps all it receives; `then_close`: closes after the last."""

    def __init__(self, says=(), then_close: bool = False):
        self.says, self.then_close, self.got = list(says), then_close, b""

    def opened(self) -> None:
        for after, data in self.says:
            self.conn.send(data, after)
        if self.then_close:
            self.conn.close(max((after for after, _ in self.says), default=0))

    def received(self, data: bytes) -> None:
        self.got += data


class EchoTicks(Greeting):
    """What tools/nettest/server.py does: one line comes back as it came, then "TICK n" once a second, then the end."""

    def __init__(self, ticks: int = 20):
        super().__init__()
        self.ticks, self.answered = ticks, False

    def received(self, data: bytes) -> None:
        super().received(data)
        if not self.answered and (self.got.endswith(b"\n") or len(self.got) >= 512):
            self.answered = True
            self.conn.send(self.got)
            for k in range(1, self.ticks + 1):
                self.conn.send(f"TICK {k}\r\n".encode(), k)
            self.conn.close(self.ticks)


class Connection:
    """The far end of one TCP connection. Data is sent again after a second without an acknowledgement."""

    def __init__(self, net: "FakeNet", server: Server, near: tuple, far: tuple, seq: int, window: int):
        self.net, self.server, self.near, self.far = net, server, near, far      # (address, port): the radio's, ours
        server.conn = self
        self.expect = seq + 1 & MASK                      # the next byte we want
        self.una = self.next = 0x10000                    # our first byte not acknowledged, the next to send
        self.window = window
        self.out = b""                                    # from una on
        self.later: list[tuple] = []                      # (tick, bytes, or None: close)
        self.fin_at: int | None = None                    # our FIN's number once it is decided
        self.open = self.dead = self.peer_done = False
        self.again_at: int | None = None

    # --- for the server ---
    def send(self, data: bytes, after: float = 0) -> None:
        self._plan(after, bytes(data))

    def close(self, after: float = 0) -> None:
        self._plan(after, None)

    def reset(self) -> None:
        self.net.awake()
        self._segment(RST | ACK)
        self.net.drop(self)

    def _plan(self, after, what) -> None:
        self.net.awake()
        self.later.append((self.net.now + int(after * SECOND), what))
        self.later.sort(key=lambda x: x[0])

    # --- segments ---
    def _segment(self, flags: int, data: bytes = b"", seq: int | None = None) -> None:
        seq = self.next if seq is None else seq
        options = struct.pack(">BBH", 2, 4, SEGMENT) if flags & SYN else b""
        head = struct.pack(">HHIIBBHHH", self.far[1], self.near[1], seq, self.expect if flags & ACK else 0,
                           (20 + len(options)) // 4 << 4, flags, 65535, 0, 0) + options
        self.net.send_ip(6, self.far[0], self.near[0], head + data, sum_at=16)

    def start(self) -> None:
        self._segment(SYN | ACK, seq=self.next)
        self.next = self.next + 1 & MASK
        self.again_at = self.net.now + SECOND

    def _pump(self) -> None:
        """What the window lets out."""
        while True:
            sent = self.next - self.una & MASK
            part = self.out[sent:sent + min(SEGMENT, max(0, self.window - sent))]
            if not part:
                break
            self._segment(ACK | PSH, part)
            self.next = self.next + len(part) & MASK
        if self.fin_at is not None and self.next == self.fin_at:
            self._segment(FIN | ACK)
            self.next = self.next + 1 & MASK
        if self.next != self.una and self.again_at is None:
            self.again_at = self.net.now + SECOND

    def due(self) -> int | None:
        times = [t for t in (self.again_at, self.later[0][0] if self.later and self.open else None) if t is not None]
        return min(times) if times else None

    def tick(self) -> None:
        now = self.net.now
        while self.open and self.later and self.later[0][0] <= now:
            data = self.later.pop(0)[1]
            if data is None:
                if self.fin_at is None:
                    self.fin_at = self.una + len(self.out) & MASK
            elif self.fin_at is None:
                self.out += data
        if self.again_at is not None and now >= self.again_at:
            self.again_at = None
            if not self.open:
                self._segment(SYN | ACK, seq=self.una)
                self.again_at = now + SECOND
            else:
                self.net.repeated += 1
                self.next = self.una
        if self.open:
            self._pump()

    def segment(self, seq: int, ack: int, flags: int, window: int, data: bytes) -> None:
        if flags & RST:
            self.net.drop(self)
            return
        if flags & SYN:                                   # it did not hear our answer
            self._segment(SYN | ACK, seq=self.una)
            return
        self.window = window
        if flags & ACK:
            n = ack - self.una & MASK
            if 0 < n <= (self.next - self.una & MASK):
                if not self.open:
                    self.open = True
                    self.una, n = self.una + 1 & MASK, n - 1
                    self.server.opened()
                self.out = self.out[n:]
                self.una = ack
                self.again_at = None if self.una == self.next else self.net.now + SECOND
        fresh = data[self.expect - seq & MASK:] if (self.expect - seq & MASK) <= len(data) else b""
        if fresh:
            self.expect = self.expect + len(fresh) & MASK
        end = flags & FIN and seq + len(data) & MASK == self.expect and not self.peer_done
        if end:
            self.expect = self.expect + 1 & MASK
            self.peer_done = True
        if fresh:
            self.server.received(fresh)
        if end:
            self.server.closed()
            self.later = []
            if self.fin_at is None:
                self.fin_at = self.una + len(self.out) & MASK
        if data or flags & FIN:
            self._segment(ACK)
        if self.peer_done and self.fin_at is not None and self.una == self.fin_at + 1 & MASK:
            self.net.drop(self)
        else:
            self.tick()


class FakeNet:
    MAC = bytes((2, 0, 0, 0, 0, 1))                       # everything at the other end answers with it

    def __init__(self, names: dict | None = None, lease: str = "192.168.50.130", mask: str = "255.255.255.0",
                 gateway: str = "192.168.50.1", dns: tuple = ("192.168.50.1",), dhcp: bool = True):
        self.names = {k.lower().rstrip("."): address(v) for k, v in (names or {}).items()}
        self.lease, self.mask, self.gateway = address(lease), address(mask), address(gateway)
        self.dns = tuple(address(x) for x in dns)
        self.dhcp, self.dns_answers = dhcp, True          # False: that server is silent
        self.silent: set[bytes] = set()                   # addresses that never answer (a time-out at the radio)
        self.servers: dict[tuple, object] = {}            # (address, port) -> a function making a Server
        self.connections: dict[tuple, Connection] = {}
        self.all: list[Connection] = []                   # every connection so far
        self.radio: bytes | None = None                   # the radio's MAC address, once heard
        self.now, self.serial = 0, 0
        self.port = None                                  # the ether.Ether this cable is in
        self.queue: list[tuple] = []                      # (tick, frame) for the radio
        self.asked: list[str] = []                        # the names looked up
        self.leases = self.repeated = 0
        self.errors: list[str] = []                       # frames of the radio that are wrong (a check sum)
        self.frames = collections.deque(maxlen=400)       # (tick, "radio" or "net", frame)

    def serve(self, ip: str, port: int, make) -> None:
        self.servers[address(ip), port] = make

    # --- the cable's side (tools/rza1h/ether.py) ---
    def frame(self, now: int, data: bytes) -> None:
        self.now = max(self.now, now)
        self.frames.append((now, "radio", data))
        self.radio = data[6:12]
        kind = int.from_bytes(data[12:14], "big")
        if kind == 0x0806:
            self._arp(data[14:42])
        elif kind == 0x0800 and data[:6] in (self.MAC, b"\xff" * 6):
            self._ip(data[14:])

    def poll(self, now: int) -> list[bytes]:
        self.now = max(self.now, now)
        for c in list(self.connections.values()):
            if (at := c.due()) is not None and at <= now:
                c.tick()
        out = [f for t, f in self.queue if t <= now]
        self.queue = [x for x in self.queue if x[0] > now]
        self.frames.extend((now, "net", f) for f in out)
        return out

    def next_at(self) -> int | None:
        times = [t for t, _ in self.queue] + [t for c in self.connections.values() if (t := c.due()) is not None]
        return min(times) if times else None

    def awake(self) -> None:
        """A server says something, perhaps from outside the net's own work: take the time of now, and have poll()
        called (the C version sleeps until the tick next_at() gave)."""
        if self.port is not None:
            self.now = max(self.now, self.port.bus.ticks)
            self.port.bus.gate_touch(self.port.GATE)

    def gone(self) -> None:
        self.queue, self.connections = [], {}

    # --- frames ---
    def _send(self, kind: int, data: bytes, to: bytes | None = None) -> None:
        self.queue.append((self.now + DELAY, (to or self.radio) + self.MAC + kind.to_bytes(2, "big") + data))

    def drop(self, c: Connection) -> None:
        c.dead = True
        if self.connections.get((c.near, c.far)) is c:
            del self.connections[c.near, c.far]

    def _here(self, ip: bytes) -> bool:
        """Whose ARP we answer: the gateway, the name servers and the servers in the radio's own network."""
        near = lambda x: all(a & m == b & m for a, b, m in zip(x, self.gateway, self.mask))        # noqa: E731
        return ip not in self.silent and (ip in (self.gateway, *self.dns)
                                          or near(ip) and ip in {a for a, _ in self.servers} | set(self.names.values()))

    def _arp(self, p: bytes) -> None:
        if p[:8] == bytes((0, 1, 8, 0, 6, 4, 0, 1)) and self._here(p[24:28]):
            self._send(0x0806, p[:6] + b"\0\2" + self.MAC + p[24:28] + p[8:14] + p[14:18])

    def send_ip(self, proto: int, src: bytes, dst: bytes, body: bytes, sum_at: int | None) -> None:
        if sum_at is not None:
            pseudo = src + dst + struct.pack(">BBH", 0, proto, len(body))
            n = checksum(pseudo + body) or 0xFFFF
            body = body[:sum_at] + n.to_bytes(2, "big") + body[sum_at + 2:]
        self.serial = self.serial + 1 & 0xFFFF
        head = struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(body), self.serial, 0, 64, proto, 0) + src + dst
        head = head[:10] + checksum(head).to_bytes(2, "big") + head[12:]
        self._send(0x0800, head + body, b"\xff" * 6 if dst == b"\xff" * 4 else None)

    def _ip(self, p: bytes) -> None:
        size, total = (p[0] & 15) * 4, int.from_bytes(p[2:4], "big")
        head, body, src, dst, proto = p[:size], p[size:total], p[12:16], p[16:20], p[9]
        if p[0] >> 4 != 4 or checksum(head):
            self.errors.append(f"IP header {head.hex()}")
            return
        if int.from_bytes(p[6:8], "big") & 0x3FFF:
            self.errors.append("a fragment: not handled")
            return
        pseudo = src + dst + struct.pack(">BBH", 0, proto, len(body))
        if proto == 6 and checksum(pseudo + body) or proto == 17 and body[6:8] != b"\0\0" and checksum(pseudo + body):
            self.errors.append(f"protocol {proto} check sum {body[:20].hex()}")
            return
        if dst in self.silent:
            return
        if proto == 1 and body[:1] == b"\x08" and self._known(dst):
            answer = b"\0\0\0\0" + body[4:]
            self.send_ip(1, dst, src, answer[:2] + checksum(answer).to_bytes(2, "big") + answer[4:], None)
        elif proto == 17:
            port, to = struct.unpack(">HH", body[:4])
            if to == 67 and self.dhcp:
                self._dhcp(body[8:])
            elif to == 53 and dst in self.dns and self.dns_answers:
                self._dns(src, dst, port, body[8:])
        elif proto == 6:
            self._tcp(src, dst, body)

    def _known(self, ip: bytes) -> bool:
        return ip in (self.gateway, *self.dns, *self.names.values()) or ip in {a for a, _ in self.servers}

    def _dhcp(self, p: bytes) -> None:
        options, i, o = {}, 240, p
        while i < len(o) and o[i] != 255:
            if o[i] == 0:
                i += 1
                continue
            options[o[i]] = o[i + 2:i + 2 + o[i + 1]]
            i += 2 + o[i + 1]
        kind = options.get(53, b"\0")[0]
        if kind not in (1, 3):                            # discover, request
            return
        wanted = options.get(50) or p[12:16]
        answer = 2 if kind == 1 else 5 if wanted == self.lease else 6
        self.leases += answer == 5
        reply = (b"\2\1\6\0" + p[4:8] + bytes(8) + (self.lease if answer != 6 else bytes(4)) + self.gateway + bytes(4)
                 + p[28:44] + bytes(192) + p[236:240] + bytes((53, 1, answer, 54, 4)) + self.gateway)
        if answer != 6:
            reply += (b"\x33\4" + (86400).to_bytes(4, "big") + b"\1\4" + self.mask + b"\3\4" + self.gateway
                      + bytes((6, 4 * len(self.dns))) + b"".join(self.dns))
        reply += b"\xff"
        self.send_ip(17, self.gateway, b"\xff" * 4, struct.pack(">HHHH", 67, 68, 8 + len(reply), 0) + reply, sum_at=6)

    def _dns(self, src: bytes, dst: bytes, port: int, q: bytes) -> None:
        labels, i = [], 12
        while q[i]:
            labels.append(q[i + 1:i + 1 + q[i]].decode("latin-1"))
            i += 1 + q[i]
        name, kind = ".".join(labels), int.from_bytes(q[i + 1:i + 3], "big")
        self.asked.append(name)
        ip = self.names.get(name.lower())
        found = ip is not None and kind == 1
        answer = (q[:2] + (0x8180 if ip is not None else 0x8183).to_bytes(2, "big") + struct.pack(">4H", 1, found, 0, 0)
                  + q[12:i + 5])
        if found:
            answer += b"\xc0\x0c\0\1\0\1" + (300).to_bytes(4, "big") + b"\0\4" + ip
        self.send_ip(17, dst, src, struct.pack(">HHHH", 53, port, 8 + len(answer), 0) + answer, sum_at=6)

    def _tcp(self, src: bytes, dst: bytes, p: bytes) -> None:
        port, to, seq, ack, offset, flags, window = struct.unpack(">HHIIBBH", p[:16])
        data, key = p[(offset >> 4) * 4:], ((src, port), (dst, to))
        c = self.connections.get(key)
        if c is not None and not (flags & SYN and c.open):
            c.segment(seq, ack, flags, window, data)
        elif flags & SYN and (dst, to) in self.servers:
            c = self.connections[key] = Connection(self, self.servers[dst, to](), *key, seq, window)
            self.all.append(c)
            c.start()
        elif not flags & RST and self._known(dst):        # nobody there: refused
            head = struct.pack(">HHIIBBHHH", to, port, ack if flags & ACK else 0,
                               seq + len(data) + bool(flags & (SYN | FIN)) & MASK, 5 << 4, RST | ACK, 0, 0, 0)
            self.send_ip(6, dst, src, head, sum_at=16)
