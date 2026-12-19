"""C-2.3: IC705_C_DMA_CHECK=1. The continuous DMA streams (machine.Dmac.update, the SSIF audio) of the
C version are checked against the Python code: before each update that has a frame due, Dmac.update
runs on a shadow copy (the DMAC registers and `streams` copied; RAM read but not written; RAM writes,
SSIF transfers and interrupts only recorded), then the real update runs and records the same items,
and both records, the DMAC registers and `streams` afterwards are compared. Receive sources keep state
(a tone, recorded samples), so the shadow does not call them: it records how many bytes it asked for
on which channel (and, for a channel without a source, the bytes, which are zeros).

The record is a list of ("rx", ch, nbytes), ("mem_write", addr, data or length),
("tx", ch, data), ("irq", id)."""
from __future__ import annotations

import copy

from .machine import Dmac
from .ssif import Ssif

DMAC_LO, DMAC_HI = 0xE8200000, 0xE8200800


class _ShadowSsif:
    def __init__(self, real, ops):
        self.real, self.ops = real, ops

    def frame_ticks(self, frames):
        return self.real.frame_ticks(frames)

    def frames_in(self, nbytes):
        return self.real.frames_in(nbytes)

    def rx_bytes(self, ch, nbytes):
        self.ops.append(("rx", ch, nbytes))
        if self.real.sources.get(ch) is None:
            return Ssif.rx_bytes(self.real, ch, nbytes)      # no source: zeros, no state
        frames = nbytes // 8
        return _Placeholder(min(nbytes, frames * 8))

    def tx_bytes(self, ch, data):
        self.ops.append(("tx", ch, bytes(data)))


class _Placeholder(bytes):
    """The bytes of a receive source (not called in the shadow): only the length is compared."""
    def __new__(cls, n):
        o = super().__new__(cls, n)
        o.placeholder = True
        return o


class _ShadowGic:
    def __init__(self, ops):
        self.ops = ops

    def raise_irq(self, irq):
        self.ops.append(("irq", irq))


class _ShadowBus:
    def __init__(self, bus, ops):
        self.real, self.ops, self.w = bus, ops, {}
        self.ticks = bus.ticks
        self.ssif = _ShadowSsif(bus.ssif, ops)
        self.gic = _ShadowGic(ops)
        self.mem_read = bus.mem_read

    def mem_write(self, addr, data):
        self.ops.append(mem_write_op(addr, data))

    def _get(self, addr, size):
        assert size == 4
        return self.w[addr] if addr in self.w else self.real._get(addr, 4)

    def _put(self, addr, size, v):
        assert size == 4
        self.w[addr] = v & 0xFFFFFFFF


def mem_write_op(addr, data):
    if getattr(data, "placeholder", False):
        return ("mem_write", addr, len(data))
    return ("mem_write", addr, bytes(data))


def due_now(dmac) -> bool:
    streams = dmac.__dict__.get("streams")
    t = dmac.bus.ticks
    return bool(streams) and any(t >= st["due"] for st in streams.values())


def shadow(dmac, streams=None):
    """Run Dmac.update on a shadow copy: (record, register writes {addr: value}, streams afterwards)."""
    ops: list = []
    sb = _ShadowBus(dmac.bus, ops)
    sh = Dmac.__new__(Dmac)
    st = copy.deepcopy(dmac.__dict__.get("streams") if streams is None else streams)
    sh.__dict__.update(bus=sb, streams=st)
    Dmac.update(sh)
    return ops, sb.w, st


def streams_view(streams) -> dict:
    return {n: (st["base"], st["set"], st["due"]) for n, st in (streams or {}).items()}


def compare(bus, ops_ref, w_ref, streams_ref, ops_real, streams_real) -> list:
    """Differences between the shadow and the real update."""
    diffs = []
    real = [o if o[0] != "mem_write" or not isinstance(o[2], bytes) or not _placeholder_at(ops_ref, i)
            else ("mem_write", o[1], len(o[2])) for i, o in enumerate(ops_real)]
    if real != ops_ref:
        k = next((i for i, (a, b) in enumerate(zip(real, ops_ref)) if a != b), min(len(real), len(ops_ref)))
        diffs.append(("ops", k, _short(real[k:k + 2]), _short(ops_ref[k:k + 2]), len(real), len(ops_ref)))
    for a, v in w_ref.items():
        r = bus._get(a, 4)
        if r != v:
            diffs.append(("reg", hex(a), hex(r), hex(v)))
    if streams_view(streams_real) != streams_view(streams_ref):
        diffs.append(("streams", streams_view(streams_real), streams_view(streams_ref)))
    return diffs


def _placeholder_at(ops, i):
    return i < len(ops) and ops[i][0] == "mem_write" and isinstance(ops[i][2], int)


def _short(ops):
    return [(o[0], o[1], o[2] if not isinstance(o[2], (bytes, bytearray)) else (len(o[2]), bytes(o[2][:8]).hex()))
            if len(o) > 2 else o for o in ops]


class RecordingDmacUpdate:
    """C-2.3 step 1: the "real" update is the Python one, recorded through wrappers (the check of the
    check). Step 2 replaces it with the record the C stream keeps."""

    def __init__(self, bus, log):
        self.bus, self.log, self.frames = bus, log, 0

    def update(self) -> None:
        bus = self.bus
        dmac = bus.dmac
        if not due_now(dmac):
            dmac.update()
            return
        ops_ref, w_ref, streams_ref = shadow(dmac)
        ops: list = []
        ssif, gic = bus.ssif, bus.gic
        mw = bus.__dict__.get("mem_write", None)
        real_mw = bus.mem_write
        real_rx, real_tx, real_irq = ssif.rx_bytes, ssif.tx_bytes, gic.raise_irq

        def rx(ch, n):
            ops.append(("rx", ch, n))
            return real_rx(ch, n)

        def tx(ch, data):
            ops.append(("tx", ch, bytes(data)))
            return real_tx(ch, data)

        def wr(addr, data):
            ops.append(mem_write_op(addr, data))
            return real_mw(addr, data)

        def irq(i):
            ops.append(("irq", i))
            return real_irq(i)
        ssif.rx_bytes, ssif.tx_bytes, gic.raise_irq, bus.mem_write = rx, tx, irq, wr
        try:
            dmac.update()
        finally:
            for o, k in ((ssif, "rx_bytes"), (ssif, "tx_bytes"), (gic, "raise_irq")):
                o.__dict__.pop(k, None)
            if mw is None:
                bus.__dict__.pop("mem_write", None)
            else:
                bus.mem_write = mw
        self.frames += sum(1 for o in ops_ref if o[0] in ("rx", "tx"))
        d = compare(bus, ops_ref, w_ref, streams_ref, ops, dmac.__dict__.get("streams"))
        if d:
            self.log.append((bus.ticks, d))
