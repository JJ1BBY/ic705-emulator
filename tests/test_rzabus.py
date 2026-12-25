"""C-2.2-1: the C register space (tools/rza1h/c/rzabus.c) must behave exactly like
machine.Bus: the same values, the same hook calls in the same order, the same
access counts and log.

Needs tools/rza1h/c/rzabus.dll (`.venv/Scripts/python -m tools.rza1h.rzabus`);
skipped without it. No Unicorn here.
"""
from __future__ import annotations

import os
import random
import unittest

from tools.rza1h import machine as M
from tools.rza1h import rzabus

try:
    rzabus.load()
    HAVE_DLL = True
except OSError:
    HAVE_DLL = False
except FileNotFoundError:
    HAVE_DLL = False


def pair():
    """Two identical buses; the second one runs through C."""
    a, b = M.Bus(), M.Bus()
    cb = rzabus.CBus([(base, size) for base, size, _ in M.PERIPHERAL_WINDOWS])
    cb.attach(b)
    return a, b, cb


class Recorder:
    """Hooks that record their calls (shared by both buses)."""

    def __init__(self):
        self.calls = []

    def install(self, bus, tag):
        calls = self.calls
        for addr, width in ((0xE8000100, 2), (0xE8000102, 4), (0xE8000104, 1), (0xE8000107, 2),
                            (0xE8000110, 4), (0xE8000113, 1), (0xE8000114, 2)):
            def rd(a=addr, w=width):
                calls.append((tag, "rd", a))
                return (a * 2654435761 + len(calls)) & ((1 << (8 * w)) - 1)

            def wr(v, a=addr):
                calls.append((tag, "wr", a, v))
            bus.on_read(addr, width, rd)
            bus.on_write(addr, width, wr)
        bus.on_read_sized(0xE8000120, lambda size: (calls.append((tag, "srd", size)) or 0x5A5A5A5A))
        bus.on_write_sized(0xE8000120, lambda v, size: calls.append((tag, "swr", v, size)))


@unittest.skipUnless(HAVE_DLL, "rzabus.dll is not built")
class TestCBus(unittest.TestCase):
    def test_hook_overlaps(self):
        """Every access of 1, 2, 4 bytes around a set of overlapping hooks."""
        a, b, cb = pair()
        ra, rb = Recorder(), Recorder()
        ra.install(a, "x")
        rb.install(b, "x")
        cb.refresh_hooks()
        for size in (1, 2, 4):
            for addr in range(0xE80000F8, 0xE8000128):
                va = a.read(0, addr, size)
                vb = b.read(0, addr, size)
                self.assertEqual(va, vb, f"read {addr:#x}/{size}")
                a.write(0, addr, size, 0x11223344 & ((1 << (8 * size)) - 1))
                b.write(0, addr, size, 0x11223344 & ((1 << (8 * size)) - 1))
        self.assertEqual(ra.calls, rb.calls)
        self.assertGreater(len(ra.calls), 100)
        for addr in range(0xE80000F0, 0xE8000130):
            self.assertEqual(a._get(addr, 1), b._get(addr, 1), hex(addr))

    def test_random_accesses_on_the_real_models(self):
        """Random reads and writes at the registers the models hook (and next to them)."""
        a, b, cb = pair()
        cb.refresh_hooks()
        rng = random.Random(7)
        addrs = sorted(set(a.read_hooks) | set(a.write_hooks))
        for _ in range(4000):
            base = rng.choice(addrs)
            addr = base + rng.choice((-3, -2, -1, 0, 0, 0, 1, 2, 3))
            size = rng.choice((1, 2, 4))
            if rng.random() < 0.5:
                v = rng.getrandbits(8 * size)
                ea = eb = None
                try:
                    a.write(0, addr, size, v)
                except Exception as e:      # noqa: BLE001
                    ea = type(e)
                try:
                    b.write(0, addr, size, v)
                except Exception as e:      # noqa: BLE001
                    eb = type(e)
                self.assertEqual(ea, eb)
            else:
                ea = eb = va = vb = None
                try:
                    va = a.read(0, addr, size)
                except Exception as e:      # noqa: BLE001
                    ea = type(e)
                try:
                    vb = b.read(0, addr, size)
                except Exception as e:      # noqa: BLE001
                    eb = type(e)
                self.assertEqual((ea, va), (eb, vb), f"read {addr:#x}/{size}")
        cb.sync_logs()
        self.assertEqual(dict(a.seen), dict(b.seen))
        self.assertEqual([(x.pc, x.kind, x.addr, x.size, x.value) for x in a.log],
                         [(x.pc, x.kind, x.addr, x.size, x.value) for x in b.log])
        self.assertEqual(a.gic.pending, b.gic.pending)
        self.assertEqual(a.gic.enabled, b.gic.enabled)
        self.assertEqual({k: v for k, v in a.regs.items() if v}, cb.export_regs())

    def test_gic_random_sequences(self):
        """The GIC in C against Gic in Python: raise, enable/disable, SGIs, priorities, PMR,
        acknowledge, end of interrupt, the line, the state and the trace."""
        a, b, cb = pair()
        cb.refresh_hooks()
        D, C = 0xE8201000, 0xE8202000
        rng = random.Random(11)
        ids = [0, 1, 5, 31, 32, 41, 78, 134, 139, 154, 200, 231, 270, 280, 400, 586]
        prios = [rng.choice((0x10, 0x20, 0x20, 0x80, 0xA0, 0xFF)) for _ in ids]
        for bus in (a, b):
            bus.write(0, D, 4, 1)
            bus.write(0, C, 4, 1)
            for i, pr in zip(ids, prios):
                bus.write(0, D + 0x400 + i, 1, pr)
        rng = random.Random(5)
        for step in range(6000):
            op = rng.randrange(9)
            irq = rng.choice(ids)
            val = rng.getrandbits(32)
            if op == 0:
                for bus in (a, b):
                    bus.ticks += 3
                    bus.gic.raise_irq(irq)
            elif op == 1:
                wv = 1 << (irq & 31) | (val if rng.getrandbits(1) else 0)
                for bus in (a, b):
                    bus.write(0, D + 0x100 + 4 * (irq >> 5), 4, wv)
            elif op == 2:
                for bus in (a, b):
                    bus.write(0, D + 0x180 + 4 * (irq >> 5), 4, 1 << (irq & 31))
            elif op == 3:
                pm = rng.choice((0x80, 0xF0, 0xFF))
                for bus in (a, b):
                    bus.write(0, C + 4, 4, pm)
            elif op == 4:
                self.assertEqual(a.read(0, C + 0x0C, 4), b.read(0, C + 0x0C, 4), f"ack at step {step}")
            elif op == 5:
                self.assertEqual(a.read(0, C + 0x18, 4), b.read(0, C + 0x18, 4))
                self.assertEqual(a.read(0, C + 0x14, 4), b.read(0, C + 0x14, 4))
            elif op == 6:
                e = rng.choice(ids + [1023])
                for bus in (a, b):
                    bus.write(0, C + 0x10, 4, e)
            elif op == 7:
                w = rng.randrange(19)
                for off in (0x100, 0x200, 0x300):
                    self.assertEqual(a.read(0, D + off + 4 * w, 4), b.read(0, D + off + 4 * w, 4), f"off {off:#x} w {w} step {step}")
                sg = rng.choice((0x02010000, 0x00010001, 0x02000000, 0x03010002))
                for bus in (a, b):
                    bus.write(0, D + 0xF00, 4, sg)
            else:
                self.assertEqual(a.irq_line(), b.irq_line())
                self.assertEqual(a.gic.is_active(irq), b.gic.is_active(irq))
                self.assertEqual(a.gic.is_enabled(irq), b.gic.is_enabled(irq))
        self.assertEqual(a.gic.pending, b.gic.pending)
        self.assertEqual(a.gic.enabled, b.gic.enabled)
        self.assertEqual(a.gic.active, b.gic.active)
        self.assertEqual(+a.gic.acks, +b.gic.acks)
        self.assertEqual(a.gic.trace, b.gic.trace)
        self.assertGreater(len(a.gic.trace), 200)
        self.assertGreater(sum(a.gic.acks.values()), 30)

    def test_timers_random_sequences(self):
        """OSTM0/1 and MTU2 (channels 0, 3, 4) in C against Ostm / Mtu2 in Python: start and stop,
        compare values, prescalers, clear-on-A, enables, counter reads, advance, next_event, the
        interrupts they raise, and the registers they write."""
        a, b, cb = pair()
        cb.refresh_hooks()
        D, C = 0xE8201000, 0xE8202000
        for bus in (a, b):
            bus.write(0, D, 4, 1)
            bus.write(0, C, 4, 1)
            bus.write(0, C + 4, 4, 0xFF)
            for i in list(range(134, 136)) + list(range(139, 146)) + list(range(154, 158)) + list(range(159, 163)):
                bus.write(0, D + 0x100 + 4 * (i >> 5), 4, 1 << (i & 31))
                bus.write(0, D + 0x400 + i, 1, 0x20)
        rng = random.Random(3)
        ostm = (0xFCFEC000, 0xFCFEC400)
        chs = {0: (0xFCFF0300, 0xFCFF0304, 0xFCFF0305, 0xFCFF0306, (0xFCFF0308, 0xFCFF030A, 0xFCFF030C, 0xFCFF030E), 0),
               3: (0xFCFF0200, 0xFCFF0208, 0xFCFF022C, 0xFCFF0210, (0xFCFF0218, 0xFCFF021A, 0xFCFF0224, 0xFCFF0226), 6),
               4: (0xFCFF0201, 0xFCFF0209, 0xFCFF022D, 0xFCFF0212, (0xFCFF021C, 0xFCFF021E, 0xFCFF0228, 0xFCFF022A), 7)}
        tstr = 0
        for step in range(5000):
            op = rng.randrange(12)
            ch = rng.choice(list(chs))
            tcr, tier, tsr, tcnt, tgrs, bit = chs[ch]
            ops = None
            if op == 0:
                o = rng.randrange(2)
                v = rng.choice((0, 1, 2, 3, 10, 300, 5000, 0x100000))
                ops = [(ostm[o], 4, v), (ostm[o] + 0x20, 1, rng.choice((0, 1, 2, 3)))]
            elif op == 1:
                o = rng.randrange(2)
                ops = [(ostm[o] + rng.choice((0x14, 0x18)), 1, 1)]
            elif op == 2:
                ops = [(tcr, 1, rng.choice((0x00, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x45, 0x01)))]
            elif op == 3:
                ops = [(rng.choice(tgrs), 2, rng.choice((0, 5, 50, 700, 1000, 65535, 4000)))]
            elif op == 4:
                ops = [(tier, 1, rng.getrandbits(4) | 0)]
            elif op == 5:
                tstr ^= 1 << bit
                ops = [(0xFCFF0280, 1, tstr)]
            elif op == 6:
                ops = [(tsr, 1, rng.choice((0xC0, 0x00, 0xF0)))]
            elif op == 7:
                ops = [(0xFCFF0324, 1, rng.getrandbits(2)), (0xFCFF0325, 1, 0xC0)]
            elif op == 8:
                ops = [(0xFCFF0320, 2, rng.choice((7, 90, 65535))), (0xFCFF0322, 2, rng.choice((7, 400)))]
            elif op == 9:
                n = rng.choice((1, 7, 100, 616, 3000, 70000))
                for bus in (a, b):
                    bus.advance(n)
                self.assertEqual(a.ticks, b.ticks)
                self.assertEqual(a.irq_line(), b.irq_line(), f"line, step {step}")
            elif op == 10:
                for rr in (tcnt, ostm[0] + 4, ostm[1] + 4, ostm[0] + 0x10, tsr, 0xFCFF0325):
                    sz = 2 if rr == tcnt else (4 if rr in (ostm[0] + 4, ostm[1] + 4) else 1)
                    self.assertEqual(a.read(0, rr, sz), b.read(0, rr, sz), f"read {rr:#x} step {step}")
                self.assertEqual(a.ticks, b.ticks)
            else:
                self.assertEqual(a.next_event(), b.next_event(), f"next_event, step {step}")
            if ops:
                for addr, size, v in ops:
                    a.write(0, addr, size, v)
                    b.write(0, addr, size, v)
            if op == 9 and rng.random() < 0.5:
                # take the interrupts like the CPU would
                for bus in (a, b):
                    while bus.read(0, C + 0x0C, 4) != 1023:
                        bus.write(0, C + 0x10, 4, bus.gic.active[-1])
        cb.sync_logs()
        self.assertEqual(a.gic.trace, b.gic.trace)
        self.assertGreater(len(a.gic.trace), 20)
        self.assertEqual(a.gic.pending, b.gic.pending)
        self.assertEqual(a.mtu2.running, b.mtu2.running)
        self.assertEqual(a.mtu2.tcnt, b.mtu2.tcnt)
        self.assertEqual(a.mtu2.stamp, b.mtu2.stamp)
        for i in range(2):
            self.assertEqual((a.ostm[i].running, a.ostm[i].start, a.ostm[i].periods_signalled),
                             (b.ostm[i].running, b.ostm[i].start, b.ostm[i].periods_signalled))
        self.assertEqual({k: v for k, v in a.regs.items() if v}, cb.export_regs())

    def test_fifos_random_sequences(self):
        """SCIF 0..4 and RSPI 0..4 in C against Scif / Rspi in Python: register accesses of all
        widths, FIFOs filled from outside (rx +=, the paced FIFO), the RSPI peer and select_end,
        advance (update of all ten), the interrupts, the FIFO contents and times."""
        a, b, cb = pair()
        self._fifos_random(a, b, cb, 5, [231, 232, 235, 236, 239, 240], seed=5)

    def test_fifos_random_sequences_8_scif(self):
        """3-2: the IC-7300's shape: SCIF 0..7, each with its own RXI / TXI (223 + 4 n, 224 + 4 n, instance
        tables as tools/rza1h/board7300.Bus7300 sets them) and SCIF5's clock-synchronous receive peer
        (board7300.SyncRx, a Python hook on SCSCR that fills rx), in C against Python."""
        from tools.rza1h import board7300 as B
        a, b = M.Bus(), M.Bus()
        for bus in (a, b):
            for n in range(5, 8):
                bus.scif.append(M.Scif(bus, n))
            for sc in bus.scif:
                sc.RXI, sc.TXI = B.SCIF_RXI, B.SCIF_TXI
            bus.sync = B.SyncRx(bus, 5)
            bus.sync.source = (lambda k=iter(range(1, 1 << 20)): k.__next__().to_bytes(4, "little"))
        cb = rzabus.CBus([(base, size) for base, size, _ in M.PERIPHERAL_WINDOWS])
        cb.attach(b)
        irqs = sorted(set(B.SCIF_RXI.values()) | set(B.SCIF_TXI.values()))
        self._fifos_random(a, b, cb, 8, irqs, seed=73)
        self.assertEqual(a.sync.log, b.sync.log)
        self.assertGreater(len(a.sync.log), 20)
        self.assertEqual(a.sync.commands, b.sync.commands)

    def test_fifos_random_sequences_8_scif_c_sync(self):
        """4-3: the same with SCIF5's synchronous receive peer in C (CBus._attach_syncrx: rzabus.c sync_write does
        the usual receive, Python answers version requests and a source): the peer's source switched on and off,
        version requests among the words the program sends (answered from mem_read), against Python; and the
        peer pickles as the Python one."""
        import pickle
        from tools.rza1h import board7300 as B
        a, b = M.Bus(), M.Bus()
        for bus in (a, b):
            for n in range(5, 8):
                bus.scif.append(M.Scif(bus, n))
            for sc in bus.scif:
                sc.RXI, sc.TXI = B.SCIF_RXI, B.SCIF_TXI
            bus.sync = B.SyncRx(bus, 5)
            bus.sync.version_addrs = {0: 0x100, 2: 0x200}
            bus.mem_read = lambda addr, n: (b"7.65" if addr == 0x100 else b"4.32")[:n]
        cb = rzabus.CBus([(base, size) for base, size, _ in M.PERIPHERAL_WINDOWS])
        cb.attach(b)
        cb._attach_syncrx(b.sync, B.SYNC_RX_DEFAULT)
        self.assertEqual(type(b.sync).__name__, "CSyncRx")

        def extra(rng):
            k = rng.randrange(8)
            if k < 7:                                    # the source on or off (mostly off: the C path)
                on = rng.random() < 0.3
                for bus in (a, b):
                    bus.sync.source = (lambda c=[0]: (c.__setitem__(0, c[0] + 1), c[0].to_bytes(4, "little"))[1]) \
                        if on else None
            else:                                        # a version request word (part 0, 1 or 2) sent on SCIF5
                w = B.sync_word(B.VERSION_REQUEST + rng.randrange(3))
                for bus in (a, b):
                    for x in w:
                        bus.write(0, bus.scif[5].base + 0x0C, 1, x)
        irqs = sorted(set(B.SCIF_RXI.values()) | set(B.SCIF_TXI.values()))
        self._fifos_random(a, b, cb, 8, irqs, seed=91, extra=extra)
        b.sync._drain()                                  # what C did, into the object (reading log does it too)
        a_sy = {k: v for k, v in a.sync.__dict__.items() if k not in ("source", "bus", "scif")}
        b_sy = {k: v for k, v in b.sync.__dict__.items() if k not in ("source", "bus", "scif", "_cb")}
        self.assertEqual(a.sync.log, b.sync.log)
        self.assertEqual(a.sync.commands, b.sync.commands)
        self.assertEqual(a_sy, b_sy)
        self.assertGreater(len(a.sync.log), 20)
        self.assertTrue(a.sync.versions)
        a_n, c_n = cb.sy_arr[rzabus.SY_PYCALLS], cb.sy_arr[rzabus.SY_CCALLS]
        self.assertGreater(c_n, 20)                      # both ways were used
        self.assertGreater(a_n, 5)
        for bus in (a, b):
            bus.sync.source = None
        self.assertEqual(pickle.dumps(a.sync.__reduce_ex__(4)[2] | {"bus": None, "scif": None}),
                         pickle.dumps(b.sync.__reduce_ex__(4)[2] | {"bus": None, "scif": None}))
        self.assertIs(b.sync.__reduce_ex__(4)[1][0], B.SyncRx)

    def _fifos_random(self, a, b, cb, nscif, scif_irqs, seed, extra=None):
        cb.refresh_hooks()
        D, C = 0xE8201000, 0xE8202000
        ends = {"a": [], "b": []}
        for bus, tag in ((a, "a"), (b, "b")):
            bus.write(0, D, 4, 1)
            bus.write(0, C, 4, 1)
            bus.write(0, C + 4, 4, 0xFF)
            for i in list(scif_irqs) + list(range(271, 286)):
                bus.write(0, D + 0x100 + 4 * (i >> 5), 4, 1 << (i & 31))
                bus.write(0, D + 0x400 + i, 1, 0x20)
            for j in range(5):
                bus.rspi[j].peer = (lambda ch, x: (x * 7 + ch + 3) & 0xFF) if j != 2 else None
                bus.rspi[j].select_end = (lambda ch, t=tag: ends[t].append(ch))
            bus.rspi[0].idle_poll_ticks = 16_000
        rng = random.Random(seed)
        for step in range(6000):
            if extra is not None and rng.random() < 0.03:
                extra(rng)
            op = rng.randrange(16)
            i = rng.randrange(5)
            sb, rb = 0xE8007000 + 0x800 * i, 0xE800C800 + 0x800 * i
            if nscif > 5 and op in (0, 1, 2, 3, 4, 11):     # the SCIF ops: any of the bus's channels
                i = rng.randrange(nscif)
                sb = 0xE8007000 + 0x800 * i
            ops = None
            if op == 0:
                ops = [(sb + 0x08, 2, rng.choice((0, 0x40, 0x80, 0xC0, 0xF0, 0x10)))]
                if nscif > 5 and rng.random() < 0.3:          # SCSMR: clock-synchronous mode or not
                    ops.insert(0, (sb + 0x00, 2, rng.choice((0x00, 0x80))))
                if nscif > 5 and i == 5 and rng.random() < 0.5:   # a synchronous receive (SyncRx)
                    ops = [(sb + 0x00, 2, 0x80), (sb + 0x08, 2, 0x00), (sb + 0x08, 2, rng.choice((0x10, 0x50)))]
            elif op == 1:
                ops = [(sb + 0x0C, 1, rng.getrandbits(8))]
            elif op == 2:
                for off, sz in ((0x10, 2), (0x14, 1), (0x1C, 2)):
                    self.assertEqual(a.read(0, sb + off, sz), b.read(0, sb + off, sz), f"scif{i} {off:#x} step {step}")
            elif op == 3:
                data = bytes(rng.getrandbits(8) for _ in range(rng.randrange(1, 6)))
                a.scif[i].rx += data
                b.scif[i].rx += data
            elif op == 4:
                data = bytes(rng.getrandbits(8) for _ in range(rng.randrange(1, 5)))
                a.scif[i].paced().extend(data)
                b.scif[i].paced().extend(data)
            elif op == 5:
                ops = [(rb + 0x00, 1, rng.choice((0x00, 0x40, 0xE0, 0xC0, 0x60, 0x20, 0x80)))]
            elif op == 6:
                ops = [(rb + 0x20, 1, rng.choice((0x00, 0x40, 0x01, 0x02, 0x03, 0x41)))]
            elif op == 7:
                sz = rng.choice((1, 2, 4))
                ops = [(rb + 0x04, sz, rng.getrandbits(8 * sz) if rng.random() < 0.7 else (1 << (8 * sz)) - 1)]
            elif op == 8:
                sz = rng.choice((1, 2, 4))
                self.assertEqual(a.read(0, rb + 4, sz), b.read(0, rb + 4, sz), f"spdr{i} step {step}")
                for off, sz2 in ((0x03, 1), (0x22, 2)):
                    self.assertEqual(a.read(0, rb + off, sz2), b.read(0, rb + off, sz2), f"rspi{i} {off:#x}")
            elif op in (14, 15):                     # the bit rate registers (T-2)
                ops = [(rb + 0x0A, 1, rng.choice((0, 1, 3, 7, 255))),
                       (rb + 0x10, 2, rng.choice((0x0380, 0xE70C, 0xE78C, 0x0000, 0x0008, 0x0004)))]
            elif op in (9, 10):
                n = rng.choice((1, 7, 100, 616, 3000, 70000))
                for bus in (a, b):
                    bus.advance(n)
                self.assertEqual(a.irq_line(), b.irq_line(), f"line, step {step}")
                if rng.random() < 0.6:
                    for bus in (a, b):
                        while bus.read(0, C + 0x0C, 4) != 1023:
                            bus.write(0, C + 0x10, 4, bus.gic.active[-1])
            elif op == 11:
                got_a = (a.scif[i].rx.pop(0) if a.scif[i].rx else None)
                got_b = (b.scif[i].rx.pop(0) if b.scif[i].rx else None)
                self.assertEqual(got_a, got_b)
            elif op == 12:
                st = rng.randrange(4)
                for ch in (3, 4):
                    self.assertEqual(a.scif[ch].tx.find(0xFE, st), b.scif[ch].tx.find(0xFE, st))
                    self.assertEqual(bytes(a.scif[ch].tx[st:st + 5]), bytes(b.scif[ch].tx[st:st + 5]))
            else:
                self.assertEqual(bytes(a.rspi[i].rx[:3]), bytes(b.rspi[i].rx[:3]))
                del a.rspi[i].rx[:2]
                del b.rspi[i].rx[:2]
            if ops:
                for addr, size, v in ops:
                    a.write(0, addr, size, v)
                    b.write(0, addr, size, v)
                    if op == 7:
                        self.assertEqual(a.rspi[i].ready_at, b.rspi[i].ready_at, f"ready_at rspi{i} step {step}")
        cb.sync_logs()
        self.assertEqual(a.gic.trace, b.gic.trace)
        self.assertGreater(len(a.gic.trace), 50)
        self.assertEqual(ends["a"], ends["b"])
        for i in range(nscif):
            for name in ("tx", "rx"):
                self.assertEqual(bytes(getattr(a.scif[i], name)), bytes(getattr(b.scif[i], name)))
            sa = {k: (bytes(v) if isinstance(v, bytearray) else v) for k, v in a.scif[i].__reduce__()[2].items() if k != "bus"}
            sb = {k: (bytes(v) if isinstance(v, bytearray) else v) for k, v in b.scif[i].__reduce__()[2].items() if k != "bus"}
            self.assertEqual(sa, sb)
            self.assertEqual(list(a.scif[i].__reduce__()[2]), list(b.scif[i].__reduce__()[2]))
        for i in range(5):
            for name in ("tx", "rx"):
                self.assertEqual(bytes(getattr(a.rspi[i], name)), bytes(getattr(b.rspi[i], name)))
            self.assertEqual(a.rspi[i].ready_at, b.rspi[i].ready_at)
            ra = {k: v for k, v in a.rspi[i].__reduce__()[2].items() if k not in ("bus", "peer", "select_end")}
            rb = {k: v for k, v in b.rspi[i].__reduce__()[2].items() if k not in ("bus", "peer", "select_end")}
            self.assertEqual({k: bytes(v) if isinstance(v, bytearray) else v for k, v in ra.items()},
                             {k: bytes(v) if isinstance(v, bytearray) else v for k, v in rb.items()})
            self.assertEqual(list(a.rspi[i].__reduce__()[2]), list(b.rspi[i].__reduce__()[2]))
        self.assertEqual({k: v for k, v in a.regs.items() if v}, cb.export_regs())

    def test_panel_random_sequences(self):
        """C-2.9 stage 4: PanelLink in C against Python: frames sent on SCIF3 (FC / FB ... FE), the receive
        window (P5_3) and RE, time, keys from Python, the receive FIFO taken by the CPU, the P5_4 level, and
        the pickled state (same keys in the same order, same values)."""
        a, b, cb = pair()
        cb.refresh_hooks()
        self.assertEqual(type(b.panel).__name__, "CPanel")
        P, sb = 0xFCFE3000, 0xE8007000 + 0x800 * 3
        rng = random.Random(7)
        for step in range(5000):
            op = rng.randrange(9)
            ops = None
            if op == 0:
                frame = bytes([rng.choice((0xFC, 0xFB))] + [rng.randrange(0xFB) for _ in range(rng.randrange(3))])
                ops = [(sb + 0x0C, 1, x) for x in frame + (b"\xfe" if rng.random() < 0.8 else b"")]
            elif op == 1:
                ops = [(P + 4 * 5, 2, rng.choice((0x0000, 0x0008, 0xFFFF, 0x0010)))]          # P5: P5_3
            elif op == 2:
                ops = [(P + 0x300 + 4 * 5, 2, rng.choice((0x0000, 0x0008, 0xFFF7)))]          # PM5
            elif op == 3:
                ops = [(sb + 0x08, 2, rng.choice((0x0000, 0x0010, 0x0030)))]                  # SCSCR RE
            elif op in (4, 5):
                n = rng.choice((1, 100, 3200, 40000, 700000))
                for bus in (a, b):
                    bus.advance(n)
            elif op == 6:
                r, bit, press = rng.randrange(2), rng.randrange(8), rng.random() < 0.5
                for bus in (a, b):
                    if press:
                        bus.panel.press_key(r, bit)
                    else:
                        bus.panel.release_keys()
            elif op == 7:
                k = rng.randrange(1, 20)                                  # the CPU reads SCFRDR (the gate sees it)
                for _ in range(k):
                    self.assertEqual(a.read(0, sb + 0x14, 1), b.read(0, sb + 0x14, 1))
            else:
                self.assertEqual(a.read(0, P + 0x200 + 4 * 5, 2), b.read(0, P + 0x200 + 4 * 5, 2), f"P5 step {step}")
            if ops:
                for addr, size, v in ops:
                    a.write(0, addr, size, v)
                    b.write(0, addr, size, v)
            self.assertEqual(bytes(a.scif[3].rx), bytes(b.scif[3].rx), f"rx step {step}")
        self.assertGreater(a.panel.replies, 20)
        self.assertGreater(len(a.panel.frames_in), 100)
        self.assertEqual(list(a.panel.frames_in), list(b.panel.frames_in))
        ra, rb = a.panel.__reduce_ex__(2), b.panel.__reduce_ex__(2)
        self.assertIs(ra[0], rb[0])
        self.assertEqual(ra[1], rb[1])
        self.assertEqual(list(ra[2]), list(rb[2]))
        skip = ("bus", "scif")
        self.assertEqual({k: v for k, v in ra[2].items() if k not in skip}, {k: v for k, v in rb[2].items() if k not in skip})

    def test_dsp_random_sequences(self):
        """C-2.13 stage 1: DspVersionPeer (RSPI3, P7_6) in C against Python: words sent on SPDR (version
        queries, the end of the DSP load, polls, reads with FF), the received bytes, time, the P7_6 level,
        its interrupt (TINT 521) enabled or not, the GIC trace, and the pickled state. The reference is the
        C bus with the Python DspVersionPeer behind the same gate (IC705_C_DSP=0): a pure Python bus runs
        update() on every advance, the gate only after an RSPI3 access or while a reply waits."""
        old_env = os.environ.get("IC705_C_DSP")
        os.environ["IC705_C_DSP"] = "0"
        try:
            _, a, ca = pair()
            ca.refresh_hooks()
        finally:
            if old_env is None:
                os.environ.pop("IC705_C_DSP")
            else:
                os.environ["IC705_C_DSP"] = old_env
        self.assertEqual(type(a.dspver).__name__, "DspVersionPeer")
        _, b, cb = pair()
        cb.refresh_hooks()
        if os.environ.get("IC705_C_DSP", "1") != "0":
            self.assertEqual(type(b.dspver).__name__, "CDsp")
        P, D, SPDR = 0xFCFE3000, 0xE8201000, 0xE800E004
        for bus in (a, b):
            bus.versions_are({"sub": "9.87-X00", "dsp": "7.65", "dv": "6.54", "fpga": "5.43"})
        rng = random.Random(11)
        words = [0xE0000000 | k for k in range(8)] + [0x020000A0, 0x80000000, 0xFFFFFFFF, 0x12345678]
        C = 0xE8202000
        for bus in (a, b):
            bus.write(0, D, 4, 1)
            bus.write(0, C, 4, 1)
            bus.write(0, C + 4, 4, 0xFF)
            bus.write(0, D + 0x400 + 521, 1, 0x20)
        for step in range(4000):
            op = rng.randrange(8)
            if op == 7:                                                       # the CPU takes it: IAR, EOI
                ia = a.read(0, C + 0x0C, 4)
                self.assertEqual(ia, b.read(0, C + 0x0C, 4))
                for bus in (a, b):
                    bus.write(0, C + 0x10, 4, ia)
                continue
            if op in (0, 1):
                w = rng.choice(words)
                size = rng.choice((1, 1, 2, 4))
                for k in range(0, 4, size):
                    v = (w >> (8 * (4 - k - size))) & ((1 << (8 * size)) - 1)
                    a.write(0, SPDR, size, v)
                    b.write(0, SPDR, size, v)
                    self.assertEqual(a.read(0, SPDR, size), b.read(0, SPDR, size), f"SPDR step {step}")
            elif op == 2:
                n = rng.choice((1, 200, 999, 1000, 5000, 64000))
                for bus in (a, b):
                    bus.advance(n)
            elif op == 3:
                en = rng.random() < 0.6
                for bus in (a, b):
                    bus.write(0, D + (0x100 if en else 0x180) + 4 * (521 >> 5), 4, 1 << (521 & 31))
            elif op == 4:
                self.assertEqual(a.read(0, P + 0x200 + 4 * 7, 2), b.read(0, P + 0x200 + 4 * 7, 2), f"P7 step {step}")
            elif op == 5:
                v = rng.choice((0x0000, 0x0040, 0xFFFF))
                for bus in (a, b):
                    bus.write(0, P + 0x300 + 4 * 7, 2, v)                        # PM7 (P7_6 an input or not)
            else:
                for bus in (a, b):
                    bus.advance(1)
            self.assertEqual(a.dspver.pending, b.dspver.pending, f"pending step {step}")
            self.assertEqual(a.dspver.booting, b.dspver.booting)
        self.assertFalse(a.dspver.booting)
        self.assertGreater(len(a.dspver.log), 1000)
        self.assertEqual(a.dspver.log, b.dspver.log)
        ta = [e for e in a.gic.trace if e[2] == 521]
        self.assertGreater(len(ta), 10)
        self.assertEqual(ta, [e for e in b.gic.trace if e[2] == 521])
        ra, rb = a.dspver.__reduce_ex__(2), b.dspver.__reduce_ex__(2)
        self.assertIs(ra[0], rb[0])
        self.assertEqual(ra[1], rb[1])
        self.assertEqual(list(ra[2]), list(rb[2]))
        self.assertEqual({k: v for k, v in ra[2].items() if k != "bus"}, {k: v for k, v in rb[2].items() if k != "bus"})

    def test_hs_random_sequences(self):
        """C-2.13 stage 2: PanelHandshake (P7_11 request, P7_9 acknowledge) in C against the Python one behind
        the same gate (IC705_C_HS=0; the panel is in C in both): P7 / PSR7 / PM7 writes, frames sent to the
        panel on SCIF3, time, the P7_9 level, and the pickled state."""
        old_env = os.environ.get("IC705_C_HS")
        os.environ["IC705_C_HS"] = "0"
        try:
            _, a, ca = pair()
            ca.refresh_hooks()
        finally:
            if old_env is None:
                os.environ.pop("IC705_C_HS")
            else:
                os.environ["IC705_C_HS"] = old_env
        self.assertEqual(type(a.panel_hs).__name__, "PanelHandshake")
        _, b, cb = pair()
        cb.refresh_hooks()
        if os.environ.get("IC705_C_HS", "1") != "0":
            self.assertEqual(type(b.panel_hs).__name__, "CHs")
        P, sb = 0xFCFE3000, 0xE8007000 + 0x800 * 3
        rng = random.Random(13)
        lows = 0
        for step in range(4000):
            op = rng.randrange(7)
            ops = None
            if op == 0:
                ops = [(P + 4 * 7, 2, rng.choice((0x0000, 0x0800, 0xFFFF, 0xF7FF)))]          # P7: P7_11
            elif op == 1:
                m = rng.choice((0x0800, 0x0200, 0x0A00))
                ops = [(P + 0x100 + 4 * 7, 4, (m << 16) | rng.choice((0, 0x0800, 0xFFFF)))]   # PSR7
            elif op == 2:
                ops = [(P + 0x300 + 4 * 7, 2, rng.choice((0x0000, 0x0200, 0xFFFF)))]          # PM7
            elif op == 3:
                frame = bytes([0xFC, rng.randrange(0xFB), 0xFE])
                ops = [(sb + 0x0C, 1, x) for x in frame]
            elif op == 4:
                n = rng.choice((1, 100, 3200, 40000))
                for bus in (a, b):
                    bus.advance(n)
            else:
                self.assertEqual(a.read(0, P + 0x200 + 4 * 7, 2), b.read(0, P + 0x200 + 4 * 7, 2), f"P7 step {step}")
            if ops:
                for addr, size, v in ops:
                    a.write(0, addr, size, v)
                    b.write(0, addr, size, v)
            self.assertEqual((a.panel_hs.low, a.panel_hs.frames_at), (b.panel_hs.low, b.panel_hs.frames_at), f"step {step}")
            lows += a.panel_hs.low
        self.assertGreater(lows, 100)
        ra, rb = a.panel_hs.__reduce_ex__(2), b.panel_hs.__reduce_ex__(2)
        self.assertIs(ra[0], rb[0])
        self.assertEqual(ra[1], rb[1])
        self.assertEqual(list(ra[2]), list(rb[2]))
        self.assertEqual({k: v for k, v in ra[2].items() if k != "panel"}, {k: v for k, v in rb[2].items() if k != "panel"})

    def test_gic_waiting(self):
        """T-3: Gic.waiting() (an enabled pending interrupt below PMR, whatever the running
        priority) in Python and C: while a handler runs, after its EOI, with PMR in the way."""
        a, b, cb = pair()
        cb.refresh_hooks()
        D, C = 0xE8201000, 0xE8202000
        for bus in (a, b):
            bus.write(0, D, 4, 1)
            bus.write(0, C, 4, 1)
            bus.write(0, C + 4, 4, 0xFF)
            for i, pr in ((283, 0x18), (0, 0xF0), (50, 0x80)):
                bus.write(0, D + 0x100 + 4 * (i >> 5), 4, 1 << (i & 31))
                bus.write(0, D + 0x400 + i, 1, pr)

        def both(fn):
            fn(a), fn(b)
            self.assertEqual(a.gic.waiting(), b.gic.waiting())
            self.assertEqual(a.gic.irq_line(), b.gic.irq_line())
            return a.gic.waiting(), a.gic.irq_line()
        self.assertEqual(both(lambda x: None), (False, False))
        self.assertEqual(both(lambda x: x.gic.raise_irq(283)), (True, True))
        self.assertEqual(both(lambda x: x.gic.raise_irq(0)), (True, True))
        self.assertEqual(both(lambda x: x.read(0, C + 0x0C, 4)), (True, False))        # 283 taken: SGI 0 waits
        self.assertEqual(both(lambda x: x.write(0, C + 0x10, 4, 283)), (True, True))   # EOI: now it is taken
        self.assertEqual(both(lambda x: x.read(0, C + 0x0C, 4)), (False, False))
        self.assertEqual(both(lambda x: x.write(0, C + 0x10, 4, 0)), (False, False))
        self.assertEqual(both(lambda x: (x.gic.raise_irq(50), x.write(0, C + 4, 4, 0x80))), (False, False))   # PMR in the way
        self.assertEqual(both(lambda x: x.write(0, C + 4, 4, 0xFF)), (True, True))

    def test_log_limit(self):
        a, b, cb = pair()
        a.log_limit = b.log_limit = 10
        a.log.clear()
        b.log.clear()
        cb.attach(b)
        for i in range(25):
            a.write(0, 0xE8000200 + i, 1, i)
            b.write(0, 0xE8000200 + i, 1, i)
        cb.sync_logs()
        self.assertEqual(len(a.log), 10)
        self.assertEqual(len(b.log), 10)
        self.assertEqual(dict(a.seen), dict(b.seen))

    def test_access_outside_the_windows_uses_the_dict(self):
        a, b, cb = pair()
        for bus in (a, b):
            bus._put(0x10000000, 4, 0xCAFEBABE)
        self.assertEqual(b._get(0x10000000, 4), 0xCAFEBABE)
        self.assertEqual(a._get(0x10000000, 4), b._get(0x10000000, 4))
        self.assertEqual(b.read(0, 0x10000000, 4), a.read(0, 0x10000000, 4))

    def test_pickle_state_is_the_python_state(self):
        a, b, cb = pair()
        for i in range(50):
            for bus in (a, b):
                bus.write(0, 0xE8000300 + 4 * i, 4, 0x01010101 * (i & 0xFF))
                bus.read(0, 0xE8000300 + 4 * i, 4)
        sa, sb = a.__reduce__()[2], b.__reduce__()[2]
        self.assertEqual(set(sa), set(sb))
        self.assertEqual({k: v for k, v in sa["regs"].items() if v}, sb["regs"])
        self.assertEqual(dict(sa["seen"]), dict(sb["seen"]))


if __name__ == "__main__":
    unittest.main()
