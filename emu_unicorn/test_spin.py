# SPDX-License-Identifier: GPL-2.0-only
"""emu_unicorn/cfast/spin.c against Unicorn: skipping a loop that waits on RAM must leave the machine exactly as
Unicorn does. Random instructions (the kinds spin.c handles, with random registers, flags and operands) and whole
loops are run both ways from the same state; registers, flags, the RAM and the number of instructions are
compared. And the standby sleep (cslice.c at_wfi). No firmware is needed.

    .venv/Scripts/python -m unittest emu_unicorn.test_spin
"""
from __future__ import annotations

import random
import struct
import unittest

from unicorn import UcError, arm_const as A

from emu_unicorn.cfast import cslice
from emu_unicorn.run import UnicornMachine
from tools.rza1h import machine as M

CODE, DATA = 0x20100000, 0x20200000
CORE = [getattr(A, f"UC_ARM_REG_R{i}") for i in range(13)] + [A.UC_ARM_REG_SP, A.UC_ARM_REG_LR, A.UC_ARM_REG_PC,
                                                              A.UC_ARM_REG_CPSR]
VFP = [getattr(A, f"UC_ARM_REG_D{i}") for i in range(16)]
OK, WHY = cslice.available()


def interesting(rng) -> int:
    return rng.choice((0, 1, 2, 31, 32, 255, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, rng.getrandbits(32), rng.getrandbits(32),
                       rng.getrandbits(8), DATA + 4 * rng.randrange(256)))


def data_processing(rng, cond) -> int:
    op, s = rng.randrange(16), rng.randrange(2)
    if 8 <= op <= 11:
        s = 1
    rn, rd, rm, rs = (rng.randrange(13) for _ in range(4))
    if rng.randrange(20):                                # (now and then left in: not a valid instruction)
        rd, rn = 0 if 8 <= op <= 11 else rd, 0 if op in (13, 15) else rn
    base = cond << 28 | op << 21 | s << 20 | rn << 16 | rd << 12
    kind = rng.randrange(3)
    if kind == 0:
        return base | 1 << 25 | rng.getrandbits(12)
    if kind == 1:
        return base | rng.randrange(32) << 7 | rng.randrange(4) << 5 | rm
    return base | rs << 8 | rng.randrange(4) << 5 | 1 << 4 | rm


def load(rng, cond) -> int:
    """LDR, LDRB, LDRH from the data area round r12."""
    base = cond << 28 | rng.randrange(2) << 23 | 12 << 16 | rng.randrange(12) << 12
    off = rng.randrange(256)
    return base | rng.choice((0x05100000 | off, 0x05500000 | off, 0x015000B0 | (off >> 4) << 8 | off & 15))


def other(rng, cond) -> int:
    return rng.choice((data_processing(rng, cond), load(rng, cond), cond << 28 | 0x0320F000, 0xF57FF04F, 0xF57FF05F))


def vfp(rng, cond) -> int:
    """The double precision instructions spin.c does."""
    base, d, n, m = cond << 28, rng.randrange(16), rng.randrange(16), rng.randrange(16)
    return base | rng.choice((
        0x0E000A10 | rng.randrange(2) << 20 | n << 16 | rng.randrange(13) << 12 | rng.randrange(2) << 7,    # vmov s, r
        0x0D9F0B00 | d << 12 | rng.randrange(16, 40),                                                       # vldr d, [pc]
        0x0EB80B40 | d << 12 | rng.randrange(2) << 5 | m,                                                   # vcvt.f64.u32
        0x0EBC0BC0 | rng.randrange(2) << 22 | d << 12 | m,                                                  # vcvt.u32.f64
        0x0E200B00 | n << 16 | d << 12 | m, 0x0E800B00 | n << 16 | d << 12 | m))                            # vmul, vdiv


@unittest.skipUnless(OK, f"the C version is not usable here ({WHY})")
class SpinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = UnicornMachine(bytes([0xFF]) * M.FLASH_SIZE, c=True)
        cls.uc, cls.L, cls.cs = cls.m.uc, cslice.lib(), cls.m._cs.cs

    def put(self, st) -> None:
        core, dregs, fpscr, data = st
        self.uc.mem_write(DATA, data)
        self.uc.reg_write(A.UC_ARM_REG_CPSR, core[16])
        for r, v in zip(CORE[:16], core):
            self.uc.reg_write(r, v)
        for r, v in zip(VFP, dregs):
            self.uc.reg_write(r, v)
        self.uc.reg_write(A.UC_ARM_REG_FPSCR, fpscr)

    def get(self):
        return ([self.uc.reg_read(r) for r in CORE], [self.uc.reg_read(r) for r in VFP],
                self.uc.reg_read(A.UC_ARM_REG_FPSCR), bytes(self.uc.mem_read(DATA, 0x1000)))

    def state(self, rng, code: list[int]):
        self.uc.mem_write(CODE, b"".join(struct.pack("<I", w) for w in code))
        self.uc.ctl_flush_tb()
        core = [interesting(rng) for _ in range(12)] + [DATA + 0x800, DATA + 0xC00, CODE, CODE,
                                                         0x1D3 | rng.getrandbits(4) << 28]
        dregs = [struct.unpack("<Q", struct.pack("<d", rng.choice((0.0, 1.0, 32.0, 0.1, 3.0e9, -7.25, rng.uniform(-1e9, 1e9),
                                                                   float(rng.getrandbits(32))))))[0] for _ in range(16)]
        return core, dregs, rng.choice((0, 0x10)), rng.randbytes(0x1000)

    def both(self, rng, code: list[int], n: int, what: str) -> int:
        st = self.state(rng, code)
        self.put(st)
        k = self.L.cs_interp(self.cs, n)
        mine = self.get()
        self.assertLessEqual(k, n)
        if k:
            self.put(st)
            try:
                self.uc.emu_start(CODE, 0xFFFFFFFF, count=k)
            except UcError as e:
                self.fail(f"{what}: Unicorn does not run what was run here: {e}\n"
                          + "\n".join(f"{w:08x}" for w in code[:k]))
            theirs = self.get()
            for a, b, part in zip(mine, theirs, ("registers", "d registers", "FPSCR", "RAM")):
                if a != b:
                    ins = "\n".join(self.m.disasm(CODE + 4 * i, 1) for i in range(min(k, len(code))))
                    self.fail(f"{what}: {part} differ after {k} instructions\n{ins}\n spin    "
                              f"{[hex(x) for x in a] if isinstance(a, list) else a}\n unicorn "
                              f"{[hex(x) for x in b] if isinstance(b, list) else b}")
        else:
            self.assertEqual(mine, (list(st[0]), *st[1:]), f"{what}: nothing run, but the state changed")
        return k

    def kinds(self, make, seed: int, least: float) -> None:
        rng, ran, asked = random.Random(seed), 0, 0
        for i in range(4000):
            n = rng.randrange(1, 5)
            code = [make(rng, rng.choice((14, 14, 14, rng.randrange(14)))) for _ in range(n)]
            ran += self.both(rng, code + [0xE7F000F0], n, f"case {i}")
            asked += n
        self.assertGreater(ran / asked, least, "the interpreter hands back too much to be tested by this")

    def test_data_processing(self):
        self.kinds(data_processing, 1, 0.5)

    def test_loads_and_the_rest(self):
        self.kinds(other, 2, 0.7)

    def test_double_precision(self):
        self.kinds(vfp, 3, 0.4)

    def test_ram_loop_rounds_are_skipped_exactly(self):
        # 1: ldrb r1,[r12,#19]; cmp r1,#0x146... the byte never changes: the loop stays
        code = [0xE5DC1013, 0xE3510C01, 0x3AFFFFFC, 0xE7F000F0]
        for n in (*range(1, 14), 999, 1000, 1001, 400_000):
            self.assertEqual(self.both(random.Random(n), code, n, f"ram loop, {n}"), n)

    def test_a_counting_loop_is_not_skipped(self):
        # 1: add r1,r1,#1; b 1b: never the same registers twice
        code = [0xE2811001, 0xEAFFFFFD]
        k = self.both(random.Random(1), code, 100_000, "counting loop")
        self.assertLess(k, 1000)

    def test_stores_peripherals_and_thumb_are_left_to_unicorn(self):
        rng = random.Random(6)
        for code, r1 in (([0xE58C1000], 0), ([0xE5910000], 0xFCFEC404), ([0xE12FFF11], CODE + 1)):
            st = self.state(rng, code)
            st[0][1] = r1
            self.put(st)
            self.assertEqual(self.L.cs_interp(self.cs, 1), 0)


@unittest.skipUnless(OK, f"the C version is not usable here ({WHY})")
class TimerLoopTests(unittest.TestCase):
    """Loops that wait for the count of a timer, run by the machine with the skipping on and off."""
    CNT, PORT = 0xFCFEC404, 0xFCFE3204
    # r8 = CNT, r9 = the port, r4 = the start, r5 = how long, r6 = the end, r7 = a million (as in `wait`)
    HEAD = [0xE5984000, 0xE0846005]                                             # ldr r4,[r8]; add r6,r4,r5
    TAIL = [0xE3A0A001, 0xEAFFFFFE]                                             # mov r10,#1; b .
    LOOPS = {
        "cmp count, end; blo": [0xE5980000, 0xE1500006, 0x3AFFFFFC],
        "cmp count, end; bls": [0xE5980000, 0xE1500006, 0x9AFFFFFC],
        "cmp end, count; bhi": [0xE5980000, 0xE1560000, 0x8AFFFFFC],
        "cmp end, count; bcs": [0xE5980000, 0xE1560000, 0x2AFFFFFC],
        "sub, cmp; blo": [0xE5980000, 0xE0400004, 0xE1500005, 0x3AFFFFFB],
        "sub, cmp; bne (left to Unicorn)": [0xE5980000, 0xE0400004, 0xE1500005, 0x1AFFFFFB],
        "conditional move": [0xE5980000, 0xE1500006, 0x33A01000, 0x23A01001, 0xE3510000, 0x0AFFFFF9],
        "two reads": [0xE5980000, 0xE5981000, 0xE1510006, 0x3AFFFFFB],
        "a port too": [0xE1D920B0, 0xE5980000, 0xE1500006, 0x3AFFFFFB],
        "the count before": [0xE1A01000, 0xE5980000, 0xE1500006, 0x3AFFFFFB],   # mov r1,r0: from the round before
        "the count summed": [0xE5980000, 0xE0822000, 0xE1500006, 0x3AFFFFFB],   # add r2,r2,r0
        "double precision": [0xEE005A10, 0xEEB80B40, 0xEE201B02, 0xEE812B02, 0xEEBC0BC2, 0xEE101A10, 0xE0841001,
                             0xE5980000, 0xE1500001, 0x3AFFFFF5],
    }

    def end(self, loop, spin: bool, wait: int, start: int, slices: int):
        m = UnicornMachine(bytes([0xFF]) * M.FLASH_SIZE, c=True)
        m._cs.spin = spin
        m.uc.mem_write(CODE, struct.pack("<I", 0xEAFFFFFE))     # b . : the register models are in C from the first run
        m.uc.reg_write(A.UC_ARM_REG_CPSR, 0x1D3)
        m.uc.reg_write(A.UC_ARM_REG_PC, CODE)
        m.resume = True
        m.run(100)
        m.uc.ctl_flush_tb()
        code = self.HEAD + loop + self.TAIL
        m.uc.mem_write(CODE, b"".join(struct.pack("<I", w) for w in code))
        m.bus.write(0, 0xFCFEC420, 1, 2)                        # OSTM1 counts up freely
        m.bus.write(0, 0xFCFEC414, 1, 1)
        m.bus.ticks += start
        self.vfp_on(m)
        for r, v in ((8, self.CNT), (9, self.PORT), (5, wait), (10, 0), (0, 0), (1, 0), (2, 0)):
            m.uc.reg_write(getattr(A, f"UC_ARM_REG_R{r}"), v)
        m.uc.reg_write(A.UC_ARM_REG_D2, struct.unpack("<Q", struct.pack("<d", 1.0))[0])
        m.uc.reg_write(A.UC_ARM_REG_PC, CODE)
        self.assertTrue(m.bus.ostm[1].running)
        states = []
        for _ in range(slices):
            m.run(20_000)
            states.append(([m.uc.reg_read(r) for r in CORE], [m.uc.reg_read(r) for r in VFP],
                           m.uc.reg_read(A.UC_ARM_REG_FPSCR), m.bus.ticks, dict(m.bus.seen)))
        return states, m._cs.spin_stats()

    @staticmethod
    def vfp_on(m) -> None:
        m.uc.reg_write(A.UC_ARM_REG_C1_C0_2, m.uc.reg_read(A.UC_ARM_REG_C1_C0_2) | 0xF << 20)
        m.uc.reg_write(A.UC_ARM_REG_FPEXC, 1 << 30)

    def test_the_same_with_and_without_skipping(self):
        for name, loop in self.LOOPS.items():
            for wait, start in ((1, 0), (9_000, 5), (33_333, 77), (20_000, 0xFFFFFFFF - 12_000), (10**9, 1)):
                with self.subTest(name, wait=wait, start=start):
                    a, stats = self.end(loop, True, wait, start, 12)
                    b, none = self.end(loop, False, wait, start, 12)
                    self.assertEqual(none[2], 0)
                    for i, (x, y) in enumerate(zip(a, b)):
                        self.assertEqual(x, y, f"after run {i}")
                    if wait == 10**9 and "left" not in name and "before" not in name and "summed" not in name:
                        self.assertGreater(stats[2], 100_000, "nothing was skipped")

    @staticmethod
    def random_loop(rng) -> list[int]:
        """A read of the count among moves, sums and comparisons of a few registers, and a branch back."""
        def ins() -> int:
            d, n, m = (rng.choice((0, 0, 1, 2, 3)) for _ in range(3))
            cond = rng.choice((14, 14, 14, 2, 3, 8, 9, 0, 1)) << 28
            return cond | rng.choice((
                0x01A00000 | d << 12 | m, 0x00800000 | n << 16 | d << 12 | m, 0x00400000 | n << 16 | d << 12 | m,
                0x02800000 | n << 16 | d << 12 | rng.randrange(256), 0x02400000 | n << 16 | d << 12 | rng.randrange(256),
                0x00600000 | n << 16 | d << 12 | 4, 0x00400004 | n << 16 | d << 12, 0x03A00000 | d << 12 | rng.randrange(256),
                0x01500006 | n << 16, 0x01560000 | m, 0x01500000 | n << 16 | m, 0x03500000 | n << 16 | rng.randrange(256),
                0x05980000 | d << 12, 0x01D900B0 | d << 12))
        body = [0xE5980000] + [ins() for _ in range(rng.randrange(4))]
        rng.shuffle(body)
        body += [rng.choice((0xE1500006, 0xE1560000, 0xE1500005, 0xE1510006))]
        return body + [rng.choice((3, 3, 9, 8, 2, 1)) << 28 | 0x0A000000 | -(len(body) + 2) & 0xFFFFFF]

    def test_random_loops(self, seed: int = 9, cases: int = 40):
        rng, skipped = random.Random(seed), 0
        for i in range(cases):
            loop, wait, start = self.random_loop(rng), rng.choice((300, 9_000, 30_000, 10**9)), rng.choice((3, 0xFFFFF000, 0x7FFFF000))
            a, stats = self.end(loop, True, wait, start, 5)
            b, _ = self.end(loop, False, wait, start, 5)
            self.assertEqual(a, b, f"case {i}, wait {wait}, start {start:#x}: {[hex(w) for w in loop]}")
            skipped += stats[2] > 20_000
        self.assertGreater(skipped, cases // 10, "too few of the loops are skipped to be tested by this")


@unittest.skipUnless(OK, f"the C version is not usable here ({WHY})")
class StandbyTests(unittest.TestCase):
    """A WFI with STBCR1.STBY set sleeps until an interrupt; without STBY it only ends the slice."""
    #  mov r0,#0 ; 1: add r0,r0,#1 ; wfi ; b 1b
    LOOP = [0xE3A00000, 0xE2800001, 0xE320F003, 0xEAFFFFFC]

    def machine(self, stby: bool):
        m = UnicornMachine(bytes([0xFF]) * M.FLASH_SIZE, c=True)
        m.uc.mem_write(CODE, b"".join(struct.pack("<I", w) for w in self.LOOP))
        m.uc.reg_write(A.UC_ARM_REG_CPSR, 0x1D3)                # interrupts masked: a waiting one still wakes a WFI
        m.uc.reg_write(A.UC_ARM_REG_PC, CODE)
        m.resume = True
        m.bus.write(0, 0xFCFE0020, 1, 0x80 if stby else 0)
        return m

    def test_sleeps_and_wakes(self):
        m = self.machine(True)
        m.run(1_000_000)
        self.assertTrue(m.asleep)
        self.assertEqual((m.pc(), m.uc.reg_read(A.UC_ARM_REG_R0)), (CODE + 8, 1))
        gic = m.bus.gic
        for reg in (gic.DIST, gic.CPU):                         # the GIC on, PMR open, interrupt 39 allowed
            m.bus.write(0, reg, 4, 1)
        m.bus.write(0, gic.CPU + 4, 1, 0xFF)
        m.bus.write(0, gic.DIST + 0x100 + 4, 4, 1 << 7)
        gic.raise_irq(39)
        m.run(20_000)                                       # the slice of the WFI ends behind it
        self.assertGreaterEqual(m.uc.reg_read(A.UC_ARM_REG_R0), 2)

    def test_a_press_waits_for_the_sleep(self):
        m = self.machine(True)
        pressed = []
        m.bus.power_key = lambda hold_ticks=0: pressed.append(hold_ticks)
        m.standby_press = (123,)
        m.run(5_000)
        self.assertEqual((pressed, m.standby_press, m.asleep), ([123], None, True))

    def test_without_standby_it_goes_on(self):
        m = self.machine(False)
        m.run(100_000)
        self.assertFalse(m.asleep)
        self.assertGreater(m.uc.reg_read(A.UC_ARM_REG_R0), 3)


if __name__ == "__main__":
    unittest.main()
