# SPDX-License-Identifier: GPL-2.0-only
"""C-2.2-13: what the emulator needs from Unicorn, on whichever unicorn.dll is loaded (the patched one
with the store fast-path fix, or pip's): code that was translated and is then overwritten (by a store of
the guest, or from outside with uc.mem_write) runs as the new code; a UC_HOOK_MEM_WRITE hook sees every
store; and the choice of the library (emu_unicorn/unicorn_select.py)."""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import unicorn
from unicorn import arm_const as A

ROOT = Path(__file__).resolve().parents[1]
CODE, DATA = 0x10000000, 0x20000000
FUNC = DATA + 0x100
MOV_R0_1, MOV_R0_2, BX_LR = 0xE3A00001, 0xE3A00002, 0xE12FFF1E


def w(*words) -> bytes:
    return struct.pack(f"<{len(words)}I", *words)


def machine(hooks: bool = False) -> unicorn.Uc:
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.mem_map(CODE, 0x100000)
    uc.mem_map(DATA, 0x100000)
    if hooks:                                   # what UnicornMachine installs
        uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, lambda *a: False)
        uc.hook_add(unicorn.UC_HOOK_MEM_READ_PROT, lambda *a: False, begin=CODE, end=CODE + 0xFFFFF)
    return uc


def call(uc: unicorn.Uc) -> int:
    """blx r9 (FUNC), then stop; returns r0."""
    uc.mem_write(CODE, w(0xE12FFF39, 0xEAFFFFFE))
    uc.reg_write(A.UC_ARM_REG_R9, FUNC)
    uc.emu_start(CODE, CODE + 4)
    return uc.reg_read(A.UC_ARM_REG_R0)


class SelfModifyingCode(unittest.TestCase):
    def test_overwritten_from_outside(self):
        """uc.mem_write on a page with translated code (the emulator's own writes of code into RAM): Unicorn
        2.1.4 does not drop the translation by itself, neither pip's nor the patched one (the stale code
        may still run); after uc.ctl_flush_tb() the new code runs. A guest store to
        the page before it was translated (a fast TLB entry in the patched Unicorn) must not change that."""
        for hooks in (False, True):
            uc = machine(hooks)
            uc.mem_write(FUNC, w(MOV_R0_1, BX_LR))
            uc.reg_write(A.UC_ARM_REG_R4, FUNC + 0x80)
            uc.mem_write(CODE + 0x40, w(0xE5845000, 0xEAFFFFFE))       # str r5, [r4] ; b .
            uc.emu_start(CODE + 0x40, CODE + 0x44)                       # a guest store to the page (before translation)
            self.assertEqual(call(uc), 1)
            uc.mem_write(FUNC, w(MOV_R0_2, BX_LR))
            uc.ctl_flush_tb()
            self.assertEqual(call(uc), 2, f"hooks={hooks}")
            uc.mem_write(FUNC, w(MOV_R0_1, BX_LR))
            uc.ctl_flush_tb()
            self.assertEqual(call(uc), 1)

    def test_overwritten_by_a_store(self):
        for hooks in (False, True):
            uc = machine(hooks)
            uc.mem_write(FUNC, w(MOV_R0_1, BX_LR))
            self.assertEqual(call(uc), 1)
            # str r3, [r4] ; b .  (r3 = mov r0,#2, r4 = FUNC)
            uc.mem_write(CODE + 0x40, w(0xE5843000, 0xEAFFFFFE))
            uc.reg_write(A.UC_ARM_REG_R3, MOV_R0_2)
            uc.reg_write(A.UC_ARM_REG_R4, FUNC)
            uc.emu_start(CODE + 0x40, CODE + 0x44)
            self.assertEqual(call(uc), 2, f"hooks={hooks}")

    def test_store_beside_translated_code_then_patch(self):
        uc = machine(True)
        uc.mem_write(FUNC, w(MOV_R0_1, BX_LR))
        self.assertEqual(call(uc), 1)
        # a store to another word of the page, then the patch, then a run
        uc.mem_write(CODE + 0x40, w(0xE584A080, 0xE5843000, 0xEAFFFFFE))   # str r10,[r4,#0x80] ; str r3,[r4]
        uc.reg_write(A.UC_ARM_REG_R3, MOV_R0_2)
        uc.reg_write(A.UC_ARM_REG_R4, FUNC)
        uc.emu_start(CODE + 0x40, CODE + 0x48)
        self.assertEqual(call(uc), 2)


class MemWriteHook(unittest.TestCase):
    def test_every_store_is_seen(self):
        """A UC_HOOK_MEM_WRITE hook is called for every store (1000 stores, different pages too)."""
        uc = machine()
        seen = []
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, lambda u, t, a, s, v, d: seen.append((a, s, v)),
                    begin=DATA, end=DATA + 0xFFFFF)
        n = 1000
        # loop: str r1,[r0],#4 ; subs r2,r2,#1 ; bne loop ; b .
        uc.mem_write(CODE, w(0xE4801004, 0xE2522001, 0x1AFFFFFC, 0xEAFFFFFE))
        uc.reg_write(A.UC_ARM_REG_R0, DATA + 0x2000)
        uc.reg_write(A.UC_ARM_REG_R1, 0x5A5A5A5A)
        uc.reg_write(A.UC_ARM_REG_R2, n)
        uc.emu_start(CODE, CODE + 0xC)
        self.assertEqual(len(seen), n)
        self.assertEqual(seen[0], (DATA + 0x2000, 4, 0x5A5A5A5A))
        self.assertEqual(seen[-1][0], DATA + 0x2000 + 4 * (n - 1))
        # and again after the loop ran fast without a hook: a hook added later still sees every store
        uc2 = machine()
        uc2.mem_write(CODE, w(0xE4801004, 0xE2522001, 0x1AFFFFFC, 0xEAFFFFFE))
        for uc_ in (uc2,):
            uc_.reg_write(A.UC_ARM_REG_R0, DATA + 0x2000)
            uc_.reg_write(A.UC_ARM_REG_R1, 1)
            uc_.reg_write(A.UC_ARM_REG_R2, 100)
            uc_.emu_start(CODE, CODE + 0xC)
        seen2 = []
        uc2.hook_add(unicorn.UC_HOOK_MEM_WRITE, lambda u, t, a, s, v, d: seen2.append(a), begin=DATA, end=DATA + 0xFFFFF)
        uc2.reg_write(A.UC_ARM_REG_R0, DATA + 0x2000)
        uc2.reg_write(A.UC_ARM_REG_R2, 100)
        uc2.emu_start(CODE, CODE + 0xC)
        self.assertEqual(len(seen2), 100)


WORK = ROOT / "work"
FIRMWARE = (WORK / "705J140.flash.bin", WORK / "snap_main_now.bin", WORK / "705J140" / "part_a.img")


@unittest.skipUnless(all(f.exists() for f in FIRMWARE), "needs work/705J140.flash.bin, work/snap_main_now.bin, part_a.img")
class MemWriteHookOnFirmware(unittest.TestCase):
    """A memory hook added after the code ran sees every store: in the patched Unicorn the translated
    blocks have the store fast path compiled in, so uc_hook_add must drop them (patch 0003)."""

    @staticmethod
    def stores(late: bool, n: int = 4_000_000) -> int:
        from emu_unicorn.run import UnicornMachine, attach_spi_flash
        m = UnicornMachine(FIRMWARE[0].read_bytes())
        m.load_snapshot(FIRMWARE[1])
        attach_spi_flash(m, FIRMWARE[2].read_bytes())
        if late:
            m.run(1_000_000)                          # translate the code first
            m.load_snapshot(FIRMWARE[1])              # the same state again (the translations stay)
        count = [0]
        m.uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, lambda u, t, a, s, v, d: count.__setitem__(0, count[0] + 1),
                      begin=0x20000000, end=0x20000000 + 0x4000000)
        m.run(n)
        return count[0]

    def test_late_hook_sees_every_store(self):
        early = self.stores(False)
        late = self.stores(True)
        self.assertGreater(early, 1000)
        self.assertEqual(late, early)


class Selection(unittest.TestCase):
    def run_py(self, env: dict, code: str = "import emu_unicorn; from emu_unicorn import unicorn_select as u; print(u.kind)"):
        e = {k: v for k, v in os.environ.items() if k not in ("IC705_UNICORN", "LIBUNICORN_PATH", "IC705_UNICORN_DIR")}
        e.update(env)
        return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=e, capture_output=True, text=True)

    def test_missing_patched_falls_back_with_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_py({"IC705_UNICORN_DIR": d})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split()[-1], "pip")
            lines = [x for x in r.stderr.splitlines() if x.strip()]
            self.assertEqual(len(lines), 1, r.stderr)
            self.assertIn("PyPI", lines[0])

    def test_pip_is_silent(self):
        r = self.run_py({"IC705_UNICORN": "pip"})
        self.assertEqual((r.returncode, r.stdout.split()[-1], r.stderr.strip()), (0, "pip", ""), r.stderr)

    def test_patched_required_but_missing(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_py({"IC705_UNICORN": "patched", "IC705_UNICORN_DIR": d})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("IC705_UNICORN=patched", r.stderr)

    def test_bad_value(self):
        r = self.run_py({"IC705_UNICORN": "other"})
        self.assertNotEqual(r.returncode, 0)

    def test_patched_when_built(self):
        dll = ROOT / "work" / "unicorn" / "patched" / "unicorn.dll"
        if not dll.exists():
            self.skipTest("work/unicorn/patched/unicorn.dll is not built")
        r = self.run_py({})
        self.assertEqual((r.returncode, r.stdout.split()[-1], r.stderr.strip()), (0, "patched", ""), r.stderr)
        r = self.run_py({"IC705_UNICORN": "patched"},
                        "import emu_unicorn; from emu_unicorn import unicorn_select as u; print(u.loaded)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().lower().endswith(os.path.join("patched", "unicorn.dll")), r.stdout)


if __name__ == "__main__":
    unittest.main()
