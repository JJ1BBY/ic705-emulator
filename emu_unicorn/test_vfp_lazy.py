# SPDX-License-Identifier: GPL-2.0-only
"""MODEL_VERSION 15 (C-2.10, Unicorn patch 0007): a VFP instruction while CPACR.cp10 is off is UNDEF, as on the
radio; the firmware's RTOS switches the VFP lazily on that exception (0x200050DC -> 0x200054DC). Unicorn stops
at the UNDEF with UC_ERR_INSN_INVALID (it does not call UC_HOOK_INTR for it); the run loops enter the UNDEF
exception through cexc (cexc_take_undef: LR = the instruction + 4 in ARM state, + 2 in Thumb).

Here: a small vector table whose UNDEF handler turns the VFP on (as the firmware does) and returns to the
instruction; the program turns the VFP off with mcr (NSACR.CP10 / CP11 = 1, as run.py sets them) and runs
VFP instructions in ARM and Thumb state. Needs the patched Unicorn (skipped with the PyPI one)."""
from __future__ import annotations

import struct
import unittest

from emu_unicorn import unicorn_select  # noqa: F401  (chooses the DLL before unicorn is imported)
import unicorn
from unicorn import arm_const as A

from emu_unicorn.cfast import cexc

VEC, CODE, STACK = 0x1000, 0x2000, 0x8000

# vectors: every entry b to its own handler slot; UNDEF (0x04) -> 0x1100
HANDLER = [
    0xE92D0002,  # push {r1}
    0xE3A0160F,  # mov r1, #0xF00000
    0xEE011F50,  # mcr p15, 0, r1, c1, c0, 2   (CPACR: cp10 / cp11 full access)
    0xF57FF06F,  # isb
    0xE2899001,  # add r9, r9, #1               (UNDEF count)
    0xE1A0A00E,  # mov r10, lr                  (LR as entered)
    0xE8BD0002,  # pop {r1}
    0xE14FB000,  # mrs fp, spsr
    0xE31B0020,  # tst fp, #0x20                (Thumb?)
    0x024EE004,  # subeq lr, lr, #4
    0x124EE002,  # subne lr, lr, #2
    0xE1B0F00E,  # movs pc, lr
]
ARM_PROG = [
    0xE3A01000,  # mov r1, #0
    0xEE011F50,  # mcr p15, 0, r1, c1, c0, 2    (VFP off)
    0xF57FF06F,  # isb
    0xEE000A10,  # +0c: vmov s0, r0             (UNDEF, then again with the VFP on)
    0xEE102A10,  # vmov r2, s0
    0xEAFFFFFE,  # b .
]
THUMB_PROG = struct.pack("<8H",
                         0x2100,          # movs r1, #0
                         0xEE01, 0x1F50,  # mcr p15, 0, r1, c1, c0, 2
                         0xF3BF, 0x8F6F,  # isb
                         0xEE00, 0x0A10,  # +0a: vmov s0, r0
                         0xBF00) + struct.pack("<3H", 0xEE10, 0x2A10, 0xE7FE)   # vmov r2, s0; b .


def patched_0007() -> bool:
    """Does this Unicorn make a VFP instruction UNDEF while CPACR.cp10 is off?"""
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.mem_map(0, 0x1000)
    uc.mem_write(0, struct.pack("<2I", 0xEE000A10, 0xEAFFFFFE))
    uc.reg_write(A.UC_ARM_REG_CPSR, 0x1D3)
    uc.reg_write(A.UC_ARM_REG_FPEXC, 0x40000000)          # FPEXC.EN: else every Unicorn makes it UNDEF (C-2.13)
    uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 1, 1, 1, 0, 2, 0xC00))
    uc.reg_write(A.UC_ARM_REG_C1_C0_2, 0)
    try:
        uc.emu_start(0, 4, count=1)
    except unicorn.UcError as e:
        return e.errno == unicorn.UC_ERR_INSN_INVALID
    return False


class PatchedDll(unittest.TestCase):
    def test_patched_dll_has_0007(self):
        """The repository's work/unicorn/patched/unicorn.dll (chosen by unicorn_select) must have 0007: a DLL
        built before it runs the firmware with all RTOS threads sharing the VFP registers (C-2.10)."""
        if unicorn_select.kind != "patched":
            self.skipTest(f"Unicorn chosen: {unicorn_select.kind} (not work/unicorn/patched)")
        self.assertTrue(patched_0007(), f"{unicorn_select.loaded or 'work/unicorn/patched/unicorn.dll'} was built "
                        "before patch 0007: build it again (emu_unicorn/unicorn-patches/README.md)")


@unittest.skipUnless(patched_0007(), "needs the Unicorn with patch 0007 (work/unicorn/patched)")
class LazyVfp(unittest.TestCase):
    def machine(self, code: bytes, thumb: bool):
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        uc.mem_map(0, 0x10000)
        uc.mem_write(VEC, b"".join(struct.pack("<I", 0xEAFFFFFE) for _ in range(8)))
        uc.mem_write(VEC + 4, struct.pack("<I", 0xEA000000 | ((0x1100 - (VEC + 4) - 8) >> 2)))
        uc.mem_write(0x1100, struct.pack(f"<{len(HANDLER)}I", *HANDLER))
        uc.mem_write(CODE, code)
        uc.reg_write(A.UC_ARM_REG_CPSR, 0x1D3)                    # SVC, I and F masked
        uc.reg_write(A.UC_ARM_REG_SP, STACK)
        uc.reg_write(A.UC_ARM_REG_CPSR, 0x1DB)                    # UND mode: its stack
        uc.reg_write(A.UC_ARM_REG_SP, STACK - 0x800)
        uc.reg_write(A.UC_ARM_REG_CPSR, 0x1D3)
        uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, 12, 0, 0, 0, VEC))       # VBAR
        uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 1, 1, 1, 0, 2, 0xC00))      # NSACR, as run.py
        uc.reg_write(A.UC_ARM_REG_C1_C0_2, 0xF00000)
        uc.reg_write(A.UC_ARM_REG_FPEXC, 0x40000000)
        uc.reg_write(A.UC_ARM_REG_R0, 0x3F800000)
        ctx = cexc.install(uc)
        pc = CODE | (1 if thumb else 0)
        for _ in range(10):                                       # the run loop of run.py / cslice.c
            try:
                uc.emu_start(pc, 0xFFFFFFFF, count=40)
            except unicorn.UcError as e:
                self.assertEqual(e.errno, unicorn.UC_ERR_INSN_INVALID)
                self.assertTrue(cexc.vfp_off(uc))
                cexc.take_undef(ctx)
            pc = uc.reg_read(A.UC_ARM_REG_PC) | (1 if uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20 else 0)
        return uc, cexc.drain(ctx)

    def check(self, uc, exc, vmov: int, thumb: bool):
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R9), 1, "one UNDEF")
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R10), vmov + (2 if thumb else 4), "LR as on the CPU")
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R2), 0x3F800000, "the VFP instruction ran after the UNDEF")
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_C1_C0_2) >> 20 & 0xF, 0xF)
        self.assertEqual([e[1] for e in exc], [1])
        self.assertEqual(bool(uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20), thumb, "back in the program's state")

    def test_arm(self):
        uc, exc = self.machine(struct.pack(f"<{len(ARM_PROG)}I", *ARM_PROG), False)
        self.check(uc, exc, CODE + 0x0C, False)

    def test_thumb(self):
        uc, exc = self.machine(THUMB_PROG, True)
        self.check(uc, exc, CODE + 0x0A, True)

    def test_vfp_on_runs_without_undef(self):
        prog = [w for w in ARM_PROG]
        prog[0] = 0xE3A0160F                                       # mov r1, #0xF00000: the VFP stays on
        uc, exc = self.machine(struct.pack(f"<{len(prog)}I", *prog), False)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R9), 0)
        self.assertEqual(uc.reg_read(A.UC_ARM_REG_R2), 0x3F800000)
        self.assertEqual(exc, [])


if __name__ == "__main__":
    unittest.main()
