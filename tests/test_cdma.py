"""C-2.3: the continuous DMA streams and the SSIF data in C (tools/rza1h/rzabus.py CDmac / CSsif) behave as
machine.Dmac.update and ssif.Ssif: the same RAM, DMAC registers, interrupts, `streams` and transmitted
samples (ssif.sinks, read now and then while the streams run, as service.py does), with receive sources
added and removed while the streams run, sink_limit changed, a stream with REN = 0, and the same
pickled form."""
import random
import unittest

from tools.rza1h import machine as M
from tools.rza1h import rzabus

try:
    rzabus.load()
    HAVE_DLL = True
except (OSError, FileNotFoundError):
    HAVE_DLL = False

RAM = 0x20400000
SSIF0_TDR, SSIF0_RDR, SSIF3_RDR = 0xE820B018, 0xE820B01C, 0xE820B000 + 3 * 0x800 + 0x1C


def counter_source(seed):
    """A receive source with state (like tone / samples_source): the same samples for the same calls."""
    st = {"n": 0}

    def src(frames):
        n0 = st["n"]
        st["n"] += frames
        return [(((n0 + i) * 7919 + seed) % (1 << 24) - (1 << 23), -((n0 + i) * 104729 % (1 << 23)))
                for i in range(frames)]
    return src


def machine(c):
    b = M.Bus()
    mem = bytearray(0x4000)
    b.mem_read = lambda a, n: bytes(mem[a - RAM:a - RAM + n])
    b.mem_write = lambda a, d: mem.__setitem__(slice(a - RAM, a - RAM + len(d)), d)
    if c:
        cb = rzabus.CBus([(base, size) for base, size, _ in M.PERIPHERAL_WINDOWS])
        cb.attach(b)
        cb.refresh_hooks()
    return b, mem


def stream(b, ch, src, dst0, dst1, count, cfg):
    base = 0xE8200000 + 0x40 * ch
    for off, v in ((0x00, src[0]), (0x04, dst0), (0x08, count), (0x0C, src[1]), (0x10, dst1), (0x14, count),
                   (0x2C, cfg)):
        b.write(0, base + off, 4, v)
    b.write(0, base + 0x28, 4, 1)                       # SETEN


def snapshot(b, mem):
    dmac = b.dmac
    if hasattr(dmac, "compare_state"):
        dmac.compare_state()
    streams = {n: (st["base"], st["set"], st["due"]) for n, st in (dmac.__dict__.get("streams") or {}).items()}
    regs = [b._get(a, 4) for a in range(0xE8200000, 0xE8200400, 4)]
    return bytes(mem), regs, streams, list(b.gic.trace), b.ticks


@unittest.skipUnless(HAVE_DLL, "rzabus.dll is not built")
class TestCDma(unittest.TestCase):
    def test_classes(self):
        b, _ = machine(True)
        CDmac, CSsif = rzabus.dma_classes()
        self.assertIsInstance(b.dmac, CDmac)
        self.assertIsInstance(b.ssif, CSsif)

    def run_both(self, steps, rnd_seed=23):
        rnd = random.Random(rnd_seed)
        (a, ma), (b, mb) = machine(False), machine(True)
        for m in (ma, mb):                              # transmit data in RAM
            m[0x2000:0x4000] = random.Random(5).randbytes(0x2000)
        for bus in (a, b):
            bus.ssif.sinks[0] = []
            bus.ssif.sink_limit = 500
            stream(bus, 3, (SSIF0_RDR, SSIF0_RDR), RAM + 0x0800, RAM + 0x0920, 288, 0x61122263)   # rx, DEM = 1
            stream(bus, 4, (RAM + 0x2000, RAM + 0x2120), SSIF0_TDR, SSIF0_TDR, 288, 0x60122263)     # tx, DEM = 0
            stream(bus, 8, (SSIF3_RDR, SSIF3_RDR), RAM + 0x1000, RAM + 0x1120, 288, 0x60122263)   # rx, DEM = 0
        period = a.ssif.frame_ticks(36)
        reads = []
        for i in range(steps):
            r = rnd.random()
            act = None
            if r < 0.08:
                act = ("source", rnd.choice((0, 3)), rnd.randrange(1000))
            elif r < 0.14:
                act = ("nosource", rnd.choice((0, 3)))
            elif r < 0.16:
                act = ("limit", rnd.choice((100, 300, 500, 2000)))
            elif r < 0.18:
                act = ("ram", rnd.randrange(0x2000, 0x4000, 4), rnd.getrandbits(32))
            elif r < 0.19:
                act = ("oneshot",)
            dt = rnd.choice((1, period // 3, period, 3 * period + 5))
            for bus, m in ((a, ma), (b, mb)):
                if act and act[0] == "source":
                    bus.ssif.sources[act[1]] = counter_source(act[2])
                elif act and act[0] == "nosource":
                    bus.ssif.sources.pop(act[1], None)
                elif act and act[0] == "limit":
                    bus.ssif.sink_limit = act[1]
                elif act and act[0] == "ram":
                    m[act[1] - RAM:act[1] - RAM + 4] = act[2].to_bytes(4, "little")
                elif act and act[0] == "oneshot":            # REN = 0: one set, then the stream ends
                    stream(bus, 12, (SSIF0_RDR, SSIF0_RDR), RAM + 0x1800, RAM + 0x1900, 64, 0x00122263)
                bus.advance(dt)
            self.assertEqual(snapshot(b, mb), snapshot(a, ma), (i, act))
            if rnd.random() < 0.1:                     # service.py reads the transmitted samples now and then
                sa, sb = a.ssif.sinks.get(0, []), b.ssif.sinks.get(0, [])
                self.assertEqual(sb, sa, i)
                reads.append(len(sa))
        self.assertEqual(b.ssif.sinks, a.ssif.sinks)
        return a, b, reads

    def test_streams_sources_and_sinks(self):
        a, b, reads = self.run_both(400)
        self.assertTrue(any(reads), "transmitted samples were read")
        self.assertTrue(any(l or r for l, r in a.ssif.sinks[0]))
        self.assertGreater(len(a.gic.trace), 0)

    def test_clren_drops_a_waiting_receive(self):
        """MODEL_VERSION 13: CHCTRL CLREN / SWRST stop a receive DMA from an RSPI SPDR that waits for its
        bytes (as the firmware does with ch 1 / RSPI3 right after starting it), in both versions."""
        for c in (False, True):
            b, mem = machine(c)
            base = 0xE8200040                                # DMA channel 1
            for stop in (0x62, 0x08):
                for off, v in ((0x00, 0xE800E804), (0x04, RAM + 0x100), (0x08, 524280), (0x2C, 0x01300261)):
                    b.write(0, base + off, 4, v)
                b.write(0, base + 0x28, 4, 0x01)             # SETEN: waits for 524280 bytes from RSPI3
                self.assertIn(1, b.dmac.pending, (c, stop))
                b.write(0, base + 0x28, 4, stop)             # CLREN (with CLREND, CLRTC) / SWRST
                self.assertNotIn(1, b.dmac.pending, (c, stop))
                b.advance(1000)
                self.assertEqual(bytes(mem[0x100:0x108]), bytes(8))

    def test_pickled_form(self):
        a, b, _ = self.run_both(60, 7)
        for x, y in ((a.dmac, b.dmac), (a.ssif, b.ssif)):
            ra, rb = x.__reduce__(), y.__reduce__()
            self.assertEqual(ra[0], rb[0])
            self.assertEqual(list(ra[2]), list(rb[2]))
            for k in ra[2]:
                if k in ("bus", "sources"):
                    continue
                self.assertEqual(rb[2][k], ra[2][k], k)
                self.assertIs(type(rb[2][k]), type(ra[2][k]), k)
            if "sources" in ra[2]:
                self.assertIs(type(rb[2]["sources"]), dict)
                self.assertEqual(list(rb[2]["sources"]), list(ra[2]["sources"]))


if __name__ == "__main__":
    unittest.main()
