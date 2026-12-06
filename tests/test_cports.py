"""C-2.2-15: the ports and the bit-banged I2C peer in C (tools/rza1h/rzabus.py CPorts / CI2c) behave as
machine.Ports and peers.I2cBitBangPeer: random accesses to the port registers give the same pin
levels, the same I2C transfers and the same state; ports.inputs works as a list (inputs[3] |= 1 << 9);
the pickled state has the same form."""
import random
import unittest

from tools.rza1h import machine as M
from tools.rza1h import rzabus

try:
    rzabus.load()
    HAVE_DLL = True
except (OSError, FileNotFoundError):
    HAVE_DLL = False

P, PSR, PPR, PM, PMSR = 0xFCFE3000, 0xFCFE3100, 0xFCFE3200, 0xFCFE3300, 0xFCFE3800


def pair():
    a, b = M.Bus(), M.Bus()
    cb = rzabus.CBus([(base, size) for base, size, _ in M.PERIPHERAL_WINDOWS])
    cb.attach(b)
    cb.refresh_hooks()
    return a, b, cb


def state(bus):
    p, i = bus.ports, bus.i2c1
    ps = p.compare_state() if hasattr(p, "compare_state") else {k: list(getattr(p, k)) for k in ("inputs", "out", "pm")}
    fields = ("drive", "scl", "sda", "phase", "bits", "nbits", "out_byte", "next_phase")
    return ps, {k: getattr(i, k) for k in fields}, list(i.targets.log)


@unittest.skipUnless(HAVE_DLL, "rzabus.dll is not built")
class TestCPorts(unittest.TestCase):
    def test_classes_and_list_view(self):
        a, b, cb = pair()
        CPorts, CI2c = rzabus.port_classes()
        self.assertIsInstance(b.ports, CPorts)
        self.assertIsInstance(b.i2c1, CI2c)
        for bus in (a, b):
            bus.ports.inputs[3] |= 1 << 9
            bus.ports.inputs[3] &= ~(1 << 2)
        self.assertEqual(list(b.ports.inputs), a.ports.inputs)
        self.assertEqual(b.ports.inputs, a.ports.inputs)
        self.assertEqual(b.ports.inputs[3] >> 9 & 1, 1)
        self.assertEqual(b.ports.inputs[-1], a.ports.inputs[-1])
        self.assertEqual(b.ports.inputs[2:5], a.ports.inputs[2:5])
        self.assertEqual(len(b.ports.inputs), 12)

    def test_random_port_accesses_and_i2c(self):
        rnd = random.Random(15)
        a, b, cb = pair()
        for bus in (a, b):            # an EEPROM page to read back
            bus.i2c_bus0._mem(0x50)[0:16] = bytes(range(16))
        # an I2C read of 0x50 at address 0 bit-banged on P1_0 (SCL, push-pull) / P1_1 (SDA, open drain)
        seq = []

        def scl(v):
            seq.append((PSR + 4, 4, 0x10000 | v))

        def sda(v):                   # open drain: 1 = release (PM bit 1 = input), 0 = drive low
            seq.append((PMSR + 4, 4, 0x20000 | (v << 1)))

        def byte_out(x):
            for k in range(7, -1, -1):
                sda(x >> k & 1); scl(1); scl(0)
            sda(1); scl(1); seq.append(("R", PPR + 4)); scl(0)
        seq.append((P + 4, 2, 0x0001))          # SCL high, SDA output value 0
        seq.append((PMSR + 4, 4, 0x10000))      # P1_0 (SCL) an output
        sda(1)
        sda(0); scl(0)                          # START
        byte_out(0xA0); byte_out(0x00); byte_out(0x00)
        scl(1); sda(1); sda(0); scl(0)          # repeated START
        byte_out(0xA1)
        for _ in range(3):
            for k in range(8):
                scl(1); seq.append(("R", PPR + 4)); scl(0)
            sda(0); scl(1); scl(0); sda(1)       # ACK
        scl(1); sda(0); sda(1)                  # STOP
        for _ in range(300):                    # and random noise on ports 1, 2, 5, 7
            n = rnd.choice((1, 1, 1, 2, 5, 7))
            r = rnd.random()
            if r < 0.3:
                seq.append((PSR + 4 * n, 4, rnd.getrandbits(32)))
            elif r < 0.5:
                seq.append((PMSR + 4 * n, 4, rnd.getrandbits(32)))
            elif r < 0.6:
                seq.append((P + 4 * n, 2, rnd.getrandbits(16)))
            elif r < 0.7:
                seq.append((PM + 4 * n, 2, rnd.getrandbits(16)))
            else:
                seq.append(("R", PPR + 4 * n))
        for op in seq:
            if op[0] == "R":
                self.assertEqual(b.read(0, op[1], 2), a.read(0, op[1], 2), hex(op[1]))
            else:
                addr, size, v = op
                a.write(0, addr, size, v)
                b.write(0, addr, size, v)
            self.assertEqual(state(b), state(a), op)
        self.assertEqual(a.i2c1.targets.log[:2], [(0x50, "W", bytes([0, 0])), (0x50, "R", bytes([0, 1, 2, 3]))])

    def test_pickled_form(self):
        a, b, cb = pair()
        ra, rb = a.ports.__reduce__(), b.ports.__reduce__()
        self.assertEqual(ra[0], rb[0])
        self.assertEqual(list(ra[2]), list(rb[2]))
        for k in ("inputs", "out", "pm", "wires", "ptt_idle_set"):
            self.assertEqual(rb[2][k], ra[2][k], k)
            self.assertIs(type(rb[2][k]), type(ra[2][k]), k)
        for k in ("pull_downs", "listeners", "out_writes"):
            self.assertIs(type(rb[2][k]), type(ra[2][k]), k)
        ia, ib = a.i2c1.__reduce__(), b.i2c1.__reduce__()
        self.assertEqual(ia[0], ib[0])
        self.assertEqual(list(ia[2]), list(ib[2]))
        for k in ("drive", "scl", "sda", "phase", "bits", "nbits", "out_byte", "next_phase"):
            self.assertEqual(ib[2][k], ia[2][k], k)


if __name__ == "__main__":
    unittest.main()
