# SPDX-License-Identifier: GPL-2.0-only
"""C-2.2-1 tests: the C slice loop and register space (IC705_C_BUS=1) give the same
dump as the Python version; the compare definition of C-2.2 (zero registers, the MTU2
caches, the per-slice chain hash) does what it should.

    .venv/Scripts/python -m unittest emu_unicorn.test_cslice -v
"""
from __future__ import annotations

import argparse
import copy
import os
import unittest
from pathlib import Path

from emu_unicorn import compare
from emu_unicorn.cfast.chain import CHAIN_INIT, chain_step

SNAP = Path("work/snap_main_now.bin")
FLASH = Path("work/705J140.flash.bin")


def args(insns=20_000_000, every=10_000_000, impl=None) -> argparse.Namespace:
    return argparse.Namespace(snap=str(SNAP), boot=False, flash=str(FLASH), eeprom=None,
                              spi4=None, insns=insns, every=every, impl=impl)


def dump(c_bus: bool, **kw) -> dict:
    """One dump with the version chosen explicitly (C-2.2-7: the default is the C version)."""
    return compare.run_dump(args(impl="c" if c_bus else "py", **kw))


class TestChain(unittest.TestCase):
    def test_chain_step_sees_every_field(self):
        base = chain_step(CHAIN_INIT, 100, 0x2000, 1, 0)
        for other in (chain_step(CHAIN_INIT, 101, 0x2000, 1, 0), chain_step(CHAIN_INIT, 100, 0x2004, 1, 0),
                      chain_step(CHAIN_INIT, 100, 0x2000, 0, 0), chain_step(CHAIN_INIT, 100, 0x2000, 1, 1)):
            self.assertNotEqual(base, other)
        # order matters: a slice that is swapped with another one changes the chain
        a = chain_step(chain_step(CHAIN_INIT, 1, 2, 0, 0), 3, 4, 0, 0)
        b = chain_step(chain_step(CHAIN_INIT, 3, 4, 0, 0), 1, 2, 0, 0)
        self.assertNotEqual(a, b)

    def test_diff_reports_a_chain_difference(self):
        d = {"oracle": "x", "model_version": 8, "mode": "snap", "insns": 2, "every": 1,
             "start_insns": 0, "inputs": {}, "cuts": [{"chain": "0000000000000001", "ram": "a"},
                                                    {"chain": "0000000000000002", "ram": "a"}]}
        e = copy.deepcopy(d)
        self.assertEqual(compare.diff_dumps(d, e), 0)
        e["cuts"][1]["chain"] = "0000000000000003"
        self.assertEqual(compare.diff_dumps(d, e), 1)


@unittest.skipUnless(SNAP.exists() and FLASH.exists(), "no snapshot/flash in work/")
class TestCBus(unittest.TestCase):
    def test_c_bus_identical_to_python(self):
        """Python and C from the same snapshot: registers, RAM, interrupts, screens, every
        model, the access counts and the chain hash at every cut."""
        try:
            from emu_unicorn.cfast import cslice
            cslice.lib()
        except Exception as e:      # noqa: BLE001
            self.skipTest(f"cslice.dll cannot be built: {e}")
        py = dump(False)
        c = dump(True)
        self.assertEqual(compare.diff_dumps(py, c), 0)
        self.assertNotEqual(py["cuts"][-1]["chain"], format(CHAIN_INIT, "016x"))

    def test_compare_ignores_zero_registers_and_mtu2_caches(self):
        """The C-2.2 definitions: a register that holds 0 is the same as an absent one; the MTU2
        caches (_due, _pend) are not state; a register that holds something else is."""
        from emu_unicorn.run import UnicornMachine
        m = UnicornMachine(FLASH.read_bytes())
        m.load_snapshot(SNAP)
        h0 = compare._bus_hash(m)
        m.bus._put(0xE8000F00, 1, 0)                 # a key with value 0
        mtu2 = m.bus.mtu2
        mtu2.__dict__.pop("_due", None)
        mtu2.__dict__.pop("_pend", None)
        hm = compare._model_hash(mtu2)
        mtu2.__dict__["_due"], mtu2.__dict__["_pend"] = {0: 123}, [139]
        self.assertEqual(compare._model_hash(mtu2), hm)
        self.assertEqual(compare._bus_hash(m), h0)
        m.bus._put(0xE8000F00, 1, 1)                 # a different register value
        self.assertNotEqual(compare._bus_hash(m), h0)


class TestSelection(unittest.TestCase):
    """C-2.2-7: the C version is the default; the Python version by IC705_C_BUS=0 / IC705_C_EXC=0
    or c=False; a C version that cannot be loaded falls back with one warning line (unless it
    was explicitly required)."""

    def _machine(self, **kw):
        from emu_unicorn.run import UnicornMachine
        return UnicornMachine(FLASH.read_bytes(), **kw)

    def _env(self, **kv):
        import contextlib

        @contextlib.contextmanager
        def cm():
            old = {k: os.environ.get(k) for k in kv}
            try:
                for k, v in kv.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                yield
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        return cm()

    def test_default_is_c_and_switches_select_python(self):
        with self._env(IC705_C_BUS=None, IC705_C_EXC=None):
            m = self._machine()
            self.assertIsNotNone(m._cs)
        with self._env(IC705_C_BUS="0", IC705_C_EXC="0"):
            m = self._machine()
            self.assertIsNone(m._cs)
            self.assertIsNone(m._cexc)
        with self._env(IC705_C_BUS=None, IC705_C_EXC=None):
            m = self._machine(c=False)
            self.assertIsNone(m._cs)
            self.assertIsNone(m._cexc)

    def test_unusable_c_falls_back_with_a_warning(self):
        import contextlib
        import io
        from emu_unicorn import run
        from emu_unicorn.cfast import cexc, cslice
        old = (cslice.available, cexc.available, set(run._warned))
        cslice.available = cexc.available = lambda: (False, "test: no library")
        run._warned.clear()
        err = io.StringIO()
        try:
            with self._env(IC705_C_BUS=None, IC705_C_EXC=None), contextlib.redirect_stderr(err):
                m = self._machine()
            self.assertIsNone(m._cs)
            self.assertEqual(err.getvalue().count("C version not usable"), 1)   # one line
            with self._env(IC705_C_BUS="1", IC705_C_EXC=None):
                with self.assertRaises(RuntimeError):
                    self._machine()
        finally:
            cslice.available, cexc.available = old[0], old[1]
            run._warned.clear()
            run._warned.update(old[2])


if __name__ == "__main__":
    unittest.main()
