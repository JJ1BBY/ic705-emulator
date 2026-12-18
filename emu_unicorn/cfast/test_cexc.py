# SPDX-License-Identifier: GPL-2.0-only
"""C-2.1 self-check: the C exception entry gives the same registers as
UnicornMachine._exception (Python) for every intno, both instruction sets,
every SCTLR.TE / SCTLR.V combination, from several modes.

    .venv/Scripts/python -m unittest emu_unicorn.cfast.test_cexc -v
"""
from __future__ import annotations

import os as _os
_os.environ.setdefault("IC705_KEEP_EXC", "1")   # this tool reads m.exceptions (emu_unicorn/run.py)

import types
import unittest

import unicorn
from unicorn import arm_const as A

from emu_unicorn.cfast import cexc
from emu_unicorn.run import UnicornMachine

REGS = [("cpsr", A.UC_ARM_REG_CPSR), ("spsr", A.UC_ARM_REG_SPSR),
        ("lr", A.UC_ARM_REG_LR), ("pc", A.UC_ARM_REG_PC), ("sp", A.UC_ARM_REG_SP)]


def cp_write(uc, crn, crm, opc1, opc2, val):
    uc.reg_write(A.UC_ARM_REG_CP_REG, (15, 0, 0, crn, crm, opc1, opc2, val))


def fresh(cpsr, sctlr_bits, vbar, thumb):
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_A9)
    uc.mem_map(0x10000000, 0x1000)
    sctlr = uc.reg_read(A.UC_ARM_REG_CP_REG, (15, 0, 0, 1, 0, 0, 0))
    sctlr = (sctlr & ~((1 << 30) | (1 << 13))) | sctlr_bits
    cp_write(uc, 1, 0, 0, 0, sctlr)
    cp_write(uc, 12, 0, 0, 0, vbar)
    uc.reg_write(A.UC_ARM_REG_CPSR, cpsr | (0x20 if thumb else 0))
    uc.reg_write(A.UC_ARM_REG_PC, 0x10000100 | (1 if thumb else 0))
    for r in range(13):
        uc.reg_write(getattr(A, f"UC_ARM_REG_R{r}"), 0x1000 + r)
    return uc


def state(uc):
    return {name: uc.reg_read(r) for name, r in REGS}


class TestCExc(unittest.TestCase):
    def test_same_as_python(self):
        n = 0
        for intno in (1, 2, 3, 4, 5, 6, 7):
            for mode in (0x13, 0x1F, 0x12):            # SVC, SYS, IRQ
                for thumb in (False, True):
                    for bits in (0, 1 << 30, 1 << 13, (1 << 30) | (1 << 13)):
                        args = ((0x60000000 | mode), bits, 0x20000000, thumb)
                        # Python: the real UnicornMachine._exception
                        up = fresh(*args)
                        me = types.SimpleNamespace(exceptions=[], EXC=UnicornMachine.EXC, uc=up)
                        me.cp15 = lambda crn, crm, o1, o2, me=me: UnicornMachine.cp15(me, crn, crm, o1, o2)
                        UnicornMachine._exception(me, up, intno, None)
                        # C
                        uc = fresh(*args)
                        ctx = cexc.install(uc)
                        L = cexc.lib()
                        L.cexc_take_test.argtypes = [cexc.ctypes.c_void_p, cexc.ctypes.c_uint32]
                        L.cexc_take_test(ctx, intno)
                        rec = cexc.drain(ctx)
                        cexc.lib().cexc_remove(ctx)
                        self.assertEqual(rec, me.exceptions, (intno, mode, thumb, bits))
                        if intno <= 6:
                            self.assertEqual(state(uc), state(up), (intno, mode, thumb, bits))
                        n += 1
        self.assertEqual(n, 7 * 3 * 2 * 4)

    def test_hook_on_svc(self):
        """A real `svc #0` reaches the native UC_HOOK_INTR (ARM and Thumb)."""
        for thumb, word in ((False, bytes.fromhex("000000ef")), (True, bytes.fromhex("00df"))):
            results = []
            for use_c in (False, True):
                uc = fresh(0x60000013, 0, 0x20000000, thumb)
                uc.mem_write(0x10000100, word)
                if use_c:
                    ctx = cexc.install(uc)
                else:
                    me = types.SimpleNamespace(exceptions=[], EXC=UnicornMachine.EXC, uc=uc)
                    me.cp15 = lambda crn, crm, o1, o2, me=me: UnicornMachine.cp15(me, crn, crm, o1, o2)
                    uc.hook_add(unicorn.UC_HOOK_INTR,
                                lambda u, intno, user, me=me: UnicornMachine._exception(me, u, intno, user))
                try:
                    uc.emu_start(0x10000100 | (1 if thumb else 0), 0xFFFFFFFF, count=1)
                except unicorn.UcError:
                    pass
                rec = cexc.drain(ctx) if use_c else me.exceptions
                results.append((rec, state(uc)))
                if use_c:
                    cexc.lib().cexc_remove(ctx)
            self.assertEqual(results[0], results[1], thumb)
            self.assertEqual(results[1][0][0][1], 2)      # intno 2 = SVC



if __name__ == "__main__":
    unittest.main()
