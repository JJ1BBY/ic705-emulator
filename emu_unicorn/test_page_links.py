# SPDX-License-Identifier: GPL-2.0-only
"""Patch 0009 (emu_unicorn/unicorn-patches/README.md): a jump from a translated block to a block of another page
is linked, and taken back when the TLB is flushed. The guest calls a function of another section in a loop while
the function's mapping, its code or the caller's code changes; every call must run what is there at that time.
The same must hold on an unpatched library (these are the rules of the processor)."""
from __future__ import annotations

import struct
import unittest

import unicorn
from unicorn import arm_const as A

import emu_unicorn  # noqa: F401  (chooses the unicorn.dll)

MAIN, FUNC = 0x00100000, 0x00200000             # virtual
LOOP = MAIN + 0x800
P_MAIN, P_A, P_B, P_TAB = 0x40100000, 0x40200000, 0x40300000, 0x40400000
SECTION = 0xC02                                 # a section, full access, domain 0
TLBIALL, TLBIMVA = 0xEE080F17, 0xEE08BF37       # mcr p15,0,r0,c8,c7,0 ; mcr p15,0,r11,c8,c7,1
DSB, ISB = 0xF57FF04F, 0xF57FF06F
STR_R3_R4, STR_R5_R4, SELF = 0xE5843000, 0xE5845000, 0xEAFFFFFE
ADD_R0, ADD_R1, BX_LR = 0xE2800001, 0xE2811001, 0xE12FFF1E      # r0 += 1 ; r1 += 1
N = 50


def branch(at: int, to: int, link: bool, cond: int = 14) -> int:
    return cond << 28 | (0xB if link else 0xA) << 24 | (to - at - 8 >> 2 & 0xFFFFFF)


class Program:
    def __init__(self):
        self.words = []

    @property
    def pc(self) -> int:
        return MAIN + 4 * len(self.words)

    def add(self, *words) -> None:
        self.words += words

    def calls(self) -> None:
        """N calls of FUNC, always by the same loop (LOOP), so by the same translated blocks."""
        self.add(branch(self.pc, LOOP, True))

    def finish(self) -> int:
        """`b .` (returns its address) and the loop: mov r12, lr ; mov r6, #N ; bl FUNC ; subs ; bne ; bx r12."""
        end = self.pc
        self.add(SELF)
        self.add(*[0] * ((LOOP - self.pc) // 4))
        self.add(0xE1A0C00E, 0xE3A06000 | N)
        top = self.pc
        self.add(branch(top, FUNC, True), 0xE2566001)
        self.add(branch(self.pc, top, False, 1), 0xE12FFF1C)
        return end


def machine(program: Program) -> unicorn.Uc:
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
    uc.mem_map(0x40000000, 0x800000)
    uc.mem_map(0, 0x10000)
    uc.mem_write(P_TAB, b"\0" * 0x4000)
    for va, pa in ((0, 0), (MAIN, P_MAIN), (FUNC, P_A), (P_TAB, P_TAB), (P_A, P_A), (P_MAIN, P_MAIN)):
        uc.mem_write(P_TAB + (va >> 20) * 4, struct.pack("<I", pa | SECTION))
    uc.mem_write(P_MAIN, struct.pack(f"<{len(program.words)}I", *program.words))
    uc.mem_write(P_A, struct.pack("<2I", ADD_R0, BX_LR))
    uc.mem_write(P_B, struct.pack("<2I", ADD_R1, BX_LR))
    # MMU on: TTBR0, DACR, SCTLR.M, then to MAIN
    uc.mem_write(0, struct.pack("<7I", 0xEE022F10, 0xEE037F10, 0xEE118F10, 0xE3888001, 0xEE018F10, ISB, 0xE12FFF19))
    for reg, value in ((A.UC_ARM_REG_R2, P_TAB), (A.UC_ARM_REG_R7, 0xFFFFFFFF), (A.UC_ARM_REG_R9, MAIN),
                       (A.UC_ARM_REG_R0, 0), (A.UC_ARM_REG_R1, 0), (A.UC_ARM_REG_R11, FUNC)):
        uc.reg_write(reg, value)
    return uc


def run(uc: unicorn.Uc, end: int, slice_: int) -> tuple[int, int]:
    """To `end` in slices of slice_ instructions; the number of calls that ran A's and B's code."""
    pc = 0
    for _ in range(100_000):
        uc.emu_start(pc, 0xFFFFFFFF, count=slice_)
        pc = uc.reg_read(A.UC_ARM_REG_PC)
        if pc == end:
            return uc.reg_read(A.UC_ARM_REG_R0), uc.reg_read(A.UC_ARM_REG_R1)
    raise AssertionError(f"not at the end: PC {pc:08X}")


class PageLinks(unittest.TestCase):
    SLICES = (7, 100, 100_000)

    def test_mapping_changed(self):
        """The function's section goes from A to B and back, twice, with a flush of all or of the one address."""
        for flush in (TLBIALL, TLBIMVA):
            p = Program()
            for word in (STR_R3_R4, STR_R5_R4) * 2:                     # r3: B's descriptor, r5: A's
                p.calls()
                p.add(word, DSB, flush, DSB, ISB)
            p.calls()
            end = p.finish()
            for n in self.SLICES:
                uc = machine(p)
                uc.reg_write(A.UC_ARM_REG_R3, P_B | SECTION)
                uc.reg_write(A.UC_ARM_REG_R5, P_A | SECTION)
                uc.reg_write(A.UC_ARM_REG_R4, P_TAB + (FUNC >> 20) * 4)
                self.assertEqual(run(uc, end, n), (3 * N, 2 * N), f"flush {flush:08X}, slices of {n}")

    def test_function_overwritten(self):
        """A store of the guest changes the function's code while the caller's block is linked to it."""
        p = Program()
        for word in (STR_R3_R4, STR_R5_R4) * 2:
            p.calls()
            p.add(word, DSB, ISB)
        p.calls()
        end = p.finish()
        for n in self.SLICES:
            uc = machine(p)
            uc.reg_write(A.UC_ARM_REG_R3, ADD_R1)
            uc.reg_write(A.UC_ARM_REG_R5, ADD_R0)
            uc.reg_write(A.UC_ARM_REG_R4, P_A)
            self.assertEqual(run(uc, end, n), (3 * N, 2 * N), f"slices of {n}")

    def test_caller_overwritten(self):
        """The caller's block is dropped (overwritten with the same word) and made again, then the mapping changes:
        nothing of the dropped block may be left in the function's list of jumps."""
        p = Program()
        for _ in range(3):
            p.calls()
            p.add(0xE59A8000, 0xE58A8000, DSB, ISB)                     # ldr r8, [r10] ; str r8, [r10]
        p.add(STR_R3_R4, DSB, TLBIALL, DSB, ISB)
        p.calls()
        end = p.finish()
        for n in self.SLICES:
            uc = machine(p)
            uc.reg_write(A.UC_ARM_REG_R3, P_B | SECTION)
            uc.reg_write(A.UC_ARM_REG_R4, P_TAB + (FUNC >> 20) * 4)
            uc.reg_write(A.UC_ARM_REG_R10, P_MAIN + LOOP - MAIN + 8)                # the bl of the loop
            self.assertEqual(run(uc, end, n), (3 * N, N), f"slices of {n}")


if __name__ == "__main__":
    unittest.main()
