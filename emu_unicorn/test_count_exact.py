# SPDX-License-Identifier: GPL-2.0-only
"""C-2.5 / C-2.9: emu_start(count=n) stops at the same instruction whether the count is compiled into the translated
code (Unicorn patch 0005, used when no other UC_HOOK_CODE hook exists) or done by Unicorn's count hook
(forced here by a code hook on an address that is never executed). Scenarios: ARM (loads, stores, a call,
conditional instructions), Thumb with IT blocks (the count runs out at every position of a block), an MMIO
read or write that calls emu_stop (also inside and after an IT block; patch 0006 takes it in the
slow path), WFE (UC_ERR_INSN_INVALID, stepped over as run.py
does), self-modifying code, a code hook added in the middle of a run, and a stop from another thread
(timeout). Every scenario runs with many slice lengths; the state after each emu_start is compared.
C-2.16 (patch 0008, the count per block): the count cut at every position of an ARM loop, and SVC, UDF and a
conditional SVC in the middle of ARM and Thumb blocks, MMIO stops before and after an IT block in the same
block, data aborts (the MMU, an invalid descriptor) in the middle of ARM blocks; no mid-block exit loses its
instruction.

The same scenarios print a digest with `python -m emu_unicorn.test_count_exact digest`, to compare the
DLLs of patch 0004 and 0005 (and the PyPI Unicorn) with each other.
"""
from __future__ import annotations

import hashlib
import random
import struct
import sys
import time
import unittest

import unicorn
from unicorn import arm_const as A

CODE, DATA, MMIO = 0x10000, 0x20000, 0x30000
REGS = [getattr(A, f"UC_ARM_REG_R{i}") for i in range(13)] + [A.UC_ARM_REG_SP, A.UC_ARM_REG_LR,
                                                              A.UC_ARM_REG_PC, A.UC_ARM_REG_CPSR]

ARM_LOOP = [
    0xE3A00000,  # 00 mov r0, #0
    0xE3A01C01,  # 04 mov r1, #0x100
    0xE2800001,  # 08 loop: add r0, r0, #1
    0xE5932000,  # 0c ldr r2, [r3]
    0xE0822000,  # 10 add r2, r2, r0
    0xE5832004,  # 14 str r2, [r3, #4]
    0xE3100003,  # 18 tst r0, #3
    0x02844001,  # 1c addeq r4, r4, #1
    0xEB000004,  # 20 bl 0x38
    0xE2511001,  # 24 subs r1, r1, #1
    0x1AFFFFF6,  # 28 bne loop
    0xEAFFFFFE,  # 2c b .
    0xE1A00000, 0xE1A00000,
    0xE0855000,  # 38 add r5, r5, r0
    0xE12FFF1E,  # 3c bx lr
]
ARM_WFE = [
    0xE3A01040,  # 00 mov r1, #0x40
    0xE2800001,  # 04 loop: add r0, r0, #1
    0xE320F002,  # 08 wfe
    0xE2855003,  # 0c add r5, r5, #3
    0xE2511001,  # 10 subs r1, r1, #1
    0x1AFFFFFA,  # 14 bne loop
    0xEAFFFFFE,  # 18 b .
]
ARM_SMC = [
    0xE3A01080,  # 00 mov r1, #0x80
    0xE2800001,  # 04 loop: add r0, r0, #1
    0xE028800A,  # 08 eor r8, r8, r10
    0xE5898000,  # 0c str r8, [r9]
    0xE2855001,  # 10 add r5, r5, #1   (rewritten: #1 / #2)
    0xE2511001,  # 14 subs r1, r1, #1
    0x1AFFFFF9,  # 18 bne loop
    0xEAFFFFFE,  # 1c b .
]
THUMB_IT = [
    0x2000,  # 00 movs r0, #0
    0x21C8,  # 02 movs r1, #200
    0x3001,  # 04 loop: adds r0, #1
    0x0782,  # 06 lsls r2, r0, #30
    0xBF08,  # 08 it eq
    0x3401,  # 0a addeq r4, #1
    0xBF14,  # 0c ite ne
    0x3502,  # 0e addne r5, #2
    0x3603,  # 10 addeq r6, #3
    0xBF1F,  # 12 itttt ne
    0x3701,  # 14 addne r7, #1
    0x681A,  # 16 ldrne r2, [r3]
    0x3701,  # 18 addne r7, #1
    0x3701,  # 1a addne r7, #1
    0x681A,  # 1c ldr r2, [r3]
    0x3901,  # 1e subs r1, #1
    0xD1F0,  # 20 bne loop
    0xE7FE,  # 22 b .
]


# C-2.16 (patch 0008, the count per block): exceptions in the middle of blocks (Unicorn stops at UDF with
# UC_ERR_INSN_INVALID; drive steps over it). Handlers at 0 (ARM): undef and SVC return to the next instruction, data abort to the faulting one + 4.
# SCTLR.A = 1 and ldr r2, [r3] with an unaligned r3 were meant to give an alignment fault (a data abort through
# cpu_restore_state); no data abort was seen in this Unicorn (why was not looked into), so the load just runs.
VECTORS = [0xEAFFFFFE, 0xE1B0F00E, 0xE1B0F00E, 0xE25EF004, 0xE25EF004, 0xEAFFFFFE, 0xE25EF004, 0xE25EF004]
ARM_EXC = [
    0xE3A01040,  # 00 mov r1, #0x40
    0xEE118F10,  # 04 mrc p15, 0, r8, c1, c0, 0
    0xE3888002,  # 08 orr r8, r8, #2
    0xEE018F10,  # 0c mcr p15, 0, r8, c1, c0, 0   (SCTLR.A)
    0xE2800001,  # 10 loop: add r0, r0, #1
    0xE2844002,  # 14 add r4, r4, #2
    0xEF000000,  # 18 svc #0
    0xE2855001,  # 1c add r5, r5, #1
    0xE7F000F0,  # 20 udf #0
    0xE2866001,  # 24 add r6, r6, #1
    0xE5932000,  # 28 ldr r2, [r3]        (unaligned r3)
    0xE2877001,  # 2c add r7, r7, #1
    0xE3100001,  # 30 tst r0, #1
    0x1F000000,  # 34 svcne #0
    0xE2511001,  # 38 subs r1, r1, #1
    0x1AFFFFF3,  # 3c bne loop
    0xEAFFFFFE,  # 40 b .
]
THUMB_EXC = [
    0x2140,          # 00 movs r1, #0x40
    0xEE11, 0x8F10,  # 02 mrc p15, 0, r8, c1, c0, 0
    0xF048, 0x0802,  # 06 orr.w r8, r8, #2
    0xEE01, 0x8F10,  # 0a mcr p15, 0, r8, c1, c0, 0   (SCTLR.A)
    0x3001,          # 0e loop: adds r0, #1
    0x3402,          # 10 adds r4, #2
    0xDF00,          # 12 svc #0
    0x3501,          # 14 adds r5, #1
    0xDE00,          # 16 udf #0
    0x3601,          # 18 adds r6, #1
    0x681A,          # 1a ldr r2, [r3]    (unaligned r3)
    0x3701,          # 1c adds r7, #1
    0x07C2,          # 1e lsls r2, r0, #31
    0xBF18,          # 20 it ne
    0xDF00,          # 22 svcne #0         (an exception inside an IT block)
    0x3901,          # 24 subs r1, #1
    0xD1F2,          # 26 bne loop
    0xE7FE,          # 28 b .
]


# C-2.16 (patch 0008): MMIO reads that stop before and after an IT block in the same block, so that the
# instructions given back when the block is left skip the IT block's (counted one by one) and count the rest.
THUMB_IT_MMIO = [
    0x2000,  # 00 movs r0, #0
    0x21C8,  # 02 movs r1, #200
    0x3001,  # 04 loop: adds r0, #1
    0x681A,  # 06 ldr r2, [r3]     (MMIO, before the IT block)
    0x0782,  # 08 lsls r2, r0, #30
    0xBF1C,  # 0a itt ne
    0x3502,  # 0c addne r5, #2
    0x3603,  # 0e addne r6, #3
    0x681C,  # 10 ldr r4, [r3]     (MMIO, after it)
    0x3701,  # 12 adds r7, #1
    0xBF08,  # 14 it eq
    0x3401,  # 16 addeq r4, #1
    0x3901,  # 18 subs r1, #1
    0xD1F3,  # 1a bne loop
    0xE7FE,  # 1c b .
]
# C-2.16 (patch 0008): a data abort in the middle of a block (through cpu_restore_state): the MMU on with one
# section (VA 0 = PA 0, full access) and an invalid descriptor for VA 0x00100000, which ldr [r9] reads. The
# UC_HOOK_INTR hook steps over the aborted load (Unicorn does not enter the exception when such a hook exists).
TTB = 0x40000
ARM_DABORT = [
    0xE3A01040,  # 00 mov r1, #0x40
    0xE3A08701,  # 04 mov r8, #0x40000
    0xEE028F10,  # 08 mcr p15, 0, r8, c2, c0, 0   (TTBR0)
    0xE3A08003,  # 0c mov r8, #3
    0xEE038F10,  # 10 mcr p15, 0, r8, c3, c0, 0   (DACR: domain 0 manager)
    0xE3A08000,  # 14 mov r8, #0
    0xEE028F50,  # 18 mcr p15, 0, r8, c2, c0, 2   (TTBCR)
    0xEE118F10,  # 1c mrc p15, 0, r8, c1, c0, 0
    0xE3888001,  # 20 orr r8, r8, #1
    0xEE018F10,  # 24 mcr p15, 0, r8, c1, c0, 0   (SCTLR.M)
    0xE2800001,  # 28 loop: add r0, r0, #1
    0xE2844002,  # 2c add r4, r4, #2
    0xE5992000,  # 30 ldr r2, [r9]        (data abort)
    0xE2855001,  # 34 add r5, r5, #1
    0xE3100001,  # 38 tst r0, #1
    0x15992000,  # 3c ldrne r2, [r9]      (a conditional one)
    0xE2866001,  # 40 add r6, r6, #1
    0xE2511001,  # 44 subs r1, r1, #1
    0x1AFFFFF6,  # 48 bne loop
    0xEAFFFFFE,  # 4c b .
]


THUMB_IT_ST = list(THUMB_IT)
THUMB_IT_ST[11] = 0x601A    # 16 strne r2, [r3]   (a store inside the IT block)
THUMB_IT_ST[14] = 0x601A    # 1c str r2, [r3]     (and after it)


def make(reference: bool, page4k: bool = True):
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
    if page4k:
        uc.ctl_set_page_size(4096)
    uc.mem_map(CODE, 0x1000)
    uc.mem_map(DATA, 0x1000)
    if reference:     # a code hook that never runs: Unicorn counts with its count hook (mode 1)
        uc.hook_add(unicorn.UC_HOOK_CODE, lambda *a: None, begin=0xFFFF0000, end=0xFFFF0000)
    return uc


def state(uc) -> tuple:
    regs = tuple(uc.reg_read(r) for r in REGS)
    return regs + (hashlib.sha256(bytes(uc.mem_read(DATA, 0x1000)) + bytes(uc.mem_read(CODE, 0x100))).hexdigest()[:12],)


def drive(uc, start: int, thumb: bool, slices: list[int], wfe_step: bool = False, on_slice=None,
          udf_step: bool = False) -> list:
    out = []
    pc = start
    for i, n in enumerate(slices):
        if on_slice:
            on_slice(uc, i)
        try:
            uc.emu_start(pc | (1 if thumb else 0), 0xFFFFFFFF, count=n)
            err = 0
        except unicorn.UcError as e:
            err = e.errno
            if wfe_step and e.errno == unicorn.UC_ERR_INSN_INVALID:
                p = uc.reg_read(A.UC_ARM_REG_PC)
                if struct.unpack("<I", bytes(uc.mem_read(p, 4)))[0] == 0xE320F002:
                    uc.reg_write(A.UC_ARM_REG_PC, p + 4)
            if udf_step and e.errno == unicorn.UC_ERR_INSN_INVALID:
                # Unicorn stops at UDF (UC_ERR_INSN_INVALID) instead of taking UNDEF: step over it
                p = uc.reg_read(A.UC_ARM_REG_PC)
                t = uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20
                uc.reg_write(A.UC_ARM_REG_PC, (p + (2 if t else 4)) | (1 if t else 0))
        pc = uc.reg_read(A.UC_ARM_REG_PC)
        thumb = bool(uc.reg_read(A.UC_ARM_REG_CPSR) & 0x20)
        out.append((i, n, err) + state(uc))
    return out


def slices(seed: int, k: int = 120) -> list[int]:
    r = random.Random(seed)
    return [r.choice((1, 1, 2, 3, 4, 5, 7, 11, 13, 17, 31, 64, 200, 1000)) for _ in range(k)]


def words(ws, fmt="<I"):
    return b"".join(struct.pack(fmt, w) for w in ws)


def scenario(name: str, reference: bool) -> list:
    if name == "arm":
        uc = make(reference)
        uc.mem_write(CODE, words(ARM_LOOP))
        uc.reg_write(A.UC_ARM_REG_R3, DATA + 0x100)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        return drive(uc, CODE, False, slices(1))
    if name == "thumb_it":
        out = []
        uc = make(reference)
        uc.mem_write(CODE, words(THUMB_IT, "<H"))
        uc.reg_write(A.UC_ARM_REG_R3, DATA + 0x100)
        for start_len in range(1, 20):             # the first slice ends at every position of the loop
            uc.reg_write(A.UC_ARM_REG_R4, 0)
            out += drive(uc, CODE, True, [start_len] + slices(start_len, 30))
        return out
    if name in ("mmio_arm", "mmio_thumb"):
        uc = make(reference)
        reads = [0]

        def rd(uc_, off, size, ud):
            reads[0] += 1
            if reads[0] % 3 == 0:
                uc_.emu_stop()
            return reads[0] * 7 & 0xFFFFFFFF

        uc.mmio_map(MMIO, 0x1000, rd, None, lambda *a: None, None)
        uc.reg_write(A.UC_ARM_REG_R3, MMIO)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        if name == "mmio_arm":
            uc.mem_write(CODE, words(ARM_LOOP))
            return drive(uc, CODE, False, slices(2))
        uc.mem_write(CODE, words(THUMB_IT, "<H"))   # ldrne r2, [r3] inside an IT block and ldr after it
        return drive(uc, CODE, True, slices(3, 200))
    if name in ("mmio_write_arm", "mmio_write_thumb", "mmio_rw_arm"):
        # C-2.9 (patch 0006): the stop comes from an MMIO write callback (and from reads and writes)
        uc = make(reference)
        acc = [0]

        def rd(uc_, off, size, ud):
            acc[0] += 1
            if name == "mmio_rw_arm" and acc[0] % 5 == 0:
                uc_.emu_stop()
            return acc[0] * 3 & 0xFFFFFFFF

        def wr(uc_, off, size, value, ud):
            acc[0] += 1
            if acc[0] % 3 == 0:
                uc_.emu_stop()

        uc.mmio_map(MMIO, 0x1000, rd, None, wr, None)
        uc.reg_write(A.UC_ARM_REG_R3, MMIO)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        if name == "mmio_write_thumb":
            uc.mem_write(CODE, words(THUMB_IT_ST, "<H"))
            return drive(uc, CODE, True, slices(8, 200))
        uc.mem_write(CODE, words(ARM_LOOP))
        return drive(uc, CODE, False, slices(7 if name == "mmio_write_arm" else 9))
    if name == "wfe":
        uc = make(reference)
        uc.mem_write(CODE, words(ARM_WFE))
        return drive(uc, CODE, False, slices(4), wfe_step=True)
    if name == "smc":
        uc = make(reference)
        uc.mem_write(CODE, words(ARM_SMC))
        uc.reg_write(A.UC_ARM_REG_R8, 0xE2855001)
        uc.reg_write(A.UC_ARM_REG_R10, 0xE2855001 ^ 0xE2855002)
        uc.reg_write(A.UC_ARM_REG_R9, CODE + 0x10)
        return drive(uc, CODE, False, slices(5))
    if name == "arm_cut":
        # C-2.16: the first slice ends at every position of the loop (and of the called function)
        out = []
        uc = make(reference)
        uc.mem_write(CODE, words(ARM_LOOP))
        uc.reg_write(A.UC_ARM_REG_R3, DATA + 0x100)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        for start_len in range(1, 24):
            out += drive(uc, CODE, False, [start_len] + slices(100 + start_len, 25))
        return out
    if name in ("exc_arm", "exc_thumb"):
        # C-2.16: SVC, UDF, a conditional SVC (in an IT block on Thumb) in the middle of blocks
        out = []
        uc = make(reference)
        uc.mem_map(0, 0x1000)
        uc.mem_write(0, words(VECTORS))
        uc.hook_add(unicorn.UC_HOOK_INTR, lambda *a: None)
        thumb = name == "exc_thumb"
        uc.mem_write(CODE, words(THUMB_EXC, "<H") if thumb else words(ARM_EXC))
        for start_len in range(1, 22):
            uc.reg_write(A.UC_ARM_REG_R3, DATA + 0x101)
            out += drive(uc, CODE, thumb, [start_len] + slices(200 + start_len, 25), udf_step=True)
        return out
    if name == "mmio_thumb_it2":
        # C-2.16: MMIO stops before and after an IT block in the same block
        uc = make(reference)
        reads = [0]

        def rd2(uc_, off, size, ud):
            reads[0] += 1
            if reads[0] % 3 != 1:
                uc_.emu_stop()
            return reads[0] * 5 & 0xFFFFFFFF

        uc.mmio_map(MMIO, 0x1000, rd2, None, lambda *a: None, None)
        uc.reg_write(A.UC_ARM_REG_R3, MMIO)
        uc.mem_write(CODE, words(THUMB_IT_MMIO, "<H"))
        return drive(uc, CODE, True, slices(11, 250))
    if name == "dabort_arm":
        # C-2.16: data aborts in the middle of blocks (the MMU and an invalid section descriptor)
        out = []
        uc = make(reference)
        uc.mem_map(0, 0x1000)
        uc.mem_write(0, words(VECTORS))
        uc.mem_map(TTB, 0x4000)
        uc.mem_write(TTB, struct.pack("<II", 0x00000C02, 0))

        def intr(uc_, intno, ud):
            # with a UC_HOOK_INTR hook Unicorn does not enter the exception (the emulator's cexc.c does): the
            # PC is the aborted load's (restored from the block); go on after it, as the handler at 0x10 would
            if intno == 4:
                uc_.reg_write(A.UC_ARM_REG_PC, uc_.reg_read(A.UC_ARM_REG_PC) + 4)
        uc.hook_add(unicorn.UC_HOOK_INTR, intr)
        uc.mem_write(CODE, words(ARM_DABORT))
        uc.reg_write(A.UC_ARM_REG_R9, 0x00100000)
        for start_len in range(1, 22):
            out += drive(uc, CODE, False, [start_len] + slices(300 + start_len, 25))
        return out
    if name == "hook_added":
        uc = make(reference)
        uc.mem_write(CODE, words(ARM_LOOP))
        uc.reg_write(A.UC_ARM_REG_R3, DATA + 0x100)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        seen = []

        def mid(uc_, i):
            if i == 40:                               # between slices: a code hook on the loop body
                uc_.hook_add(unicorn.UC_HOOK_CODE, lambda u, a, s, d: seen.append(a), begin=CODE + 0x18, end=CODE + 0x18)
        out = drive(uc, CODE, False, slices(6), on_slice=mid)
        return out + [("hook calls", len(seen))]
    if name == "hook_added_in_run":
        uc = make(reference)
        reads = [0]
        seen = []

        def rd(uc_, off, size, ud):
            reads[0] += 1
            if reads[0] == 25:                        # in the middle of a slice
                uc_.hook_add(unicorn.UC_HOOK_CODE, lambda u, a, s, d: seen.append(a), begin=CODE + 0x24, end=CODE + 0x24)
            return reads[0]
        uc.mmio_map(MMIO, 0x1000, rd, None, lambda *a: None, None)
        uc.mem_write(CODE, words(ARM_LOOP))
        uc.reg_write(A.UC_ARM_REG_R3, MMIO)
        uc.reg_write(A.UC_ARM_REG_SP, DATA + 0xF00)
        out = drive(uc, CODE, False, [37, 500, 13, 999, 4, 77])
        return out + [("hook calls", len(seen))]
    raise KeyError(name)


SCENARIOS = ("arm", "thumb_it", "mmio_arm", "mmio_thumb", "mmio_write_arm", "mmio_write_thumb", "mmio_rw_arm",
             "wfe", "smc", "hook_added", "hook_added_in_run", "arm_cut", "exc_arm", "exc_thumb", "mmio_thumb_it2",
             "dabort_arm")


def count_stats(uc):
    """C-2.16 (patch 0008): (mid-block exits whose instruction was not found, short blocks run), or None when the
    loaded Unicorn has no uc_ic705_count_stats (before 0008, or the PyPI one)."""
    import ctypes
    k = ctypes.WinDLL("kernel32") if sys.platform == "win32" else None
    if k is None:
        return None
    k.GetModuleHandleW.restype = ctypes.c_void_p
    h = k.GetModuleHandleW("unicorn.dll")
    if not h:
        return None
    lib = ctypes.CDLL("unicorn.dll", handle=h)
    try:
        f = lib.uc_ic705_count_stats
    except AttributeError:
        return None
    out = (ctypes.c_uint64 * 2)()
    f(ctypes.c_void_p(uc._uch.value), out)
    return out[0], out[1]


class CountExact(unittest.TestCase):
    def test_scenarios_same_as_the_count_hook(self):
        for name in SCENARIOS:
            with self.subTest(name):
                a, b = scenario(name, False), scenario(name, True)
                self.assertEqual(len(a), len(b))
                for x, y in zip(a, b):
                    if x[0] == "hook calls":
                        # how often a hook added later runs is Unicorn's business, not the count's: with only
                        # the count hook, Unicorn calls it directly from the translated code and a hook added
                        # then is not seen until the blocks are translated again (patch 0005 translates
                        # them again when it switches to the count hook)
                        continue
                    self.assertEqual(x, y, name)

    def test_no_count_lost(self):
        """C-2.16 (patch 0008): every exit from the middle of a block found its instruction (count_lost 0)."""
        for name in ("exc_arm", "exc_thumb", "mmio_thumb", "smc", "mmio_thumb_it2", "dabort_arm"):
            with self.subTest(name):
                got = []
                orig = make

                def make_kept(reference, page4k=True):
                    uc = orig(reference, page4k)
                    got.append(uc)
                    return uc
                globals()["make"] = make_kept
                try:
                    scenario(name, False)
                finally:
                    globals()["make"] = orig
                st = count_stats(got[0])
                if st is None:
                    self.skipTest("the Unicorn loaded has no uc_ic705_count_stats (patch 0008)")
                self.assertEqual(st[0], 0, name)

    def test_stop_from_another_thread(self):
        """emu_start's timeout (another thread calls uc_emu_stop) ends a run that would not end."""
        for reference in (False, True):
            uc = make(reference)
            uc.mem_write(CODE, words([0xE2800001, 0xEAFFFFFD]))      # loop: add r0, #1; b loop
            t = time.perf_counter()
            uc.emu_start(CODE, 0xFFFFFFFF, timeout=100_000, count=10 ** 12)
            self.assertLess(time.perf_counter() - t, 10.0)
            self.assertGreater(uc.reg_read(A.UC_ARM_REG_R0), 0)


def digest() -> None:
    for name in SCENARIOS:
        r = scenario(name, False)
        states = [x for x in r if x[0] != "hook calls"]
        print(name, hashlib.sha256(repr(states).encode()).hexdigest()[:16], [x for x in r if x[0] == "hook calls"])


if __name__ == "__main__":
    if sys.argv[1:] == ["digest"]:
        import emu_unicorn  # noqa: F401  (the Unicorn choice)
        digest()
    else:
        unittest.main()
