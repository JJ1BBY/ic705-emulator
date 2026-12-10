# SPDX-License-Identifier: GPL-2.0-only
"""The sub-CPU emulator in C (subfast.c + the peripheral models tools/stm32l0/c/stm32l0.c, MIT;
notes/sub-cpu-in-tools.md 3.2, 3.6, 3.8). Built on first use with zig, like cexc.dll.
emu_unicorn/subcpu.py and emu_unicorn/sublink.py use it unless IC705_SUB_C is "0"."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import unicorn

from tools.stm32l0 import cbus

HERE = Path(__file__).resolve().parent
UC_DIR = Path(unicorn.__file__).resolve().parent
DLL = HERE / "subfast.dll"
SOURCES = (HERE / "subfast.c", cbus.SOURCE, cbus.HEADER)
_lib = None

# subfast.c: the run loop's words (subcpu_state) and the link's (sublink_state)
C_PC, C_SLEEPING, C_PRECISE, C_STEPS, C_EXECUTED, C_PM, C_NACTIVE, C_RETURN, C_SLICE, C_ERR, C_ACTIVE = range(11)
C_ACTIVE_MAX = 32
C_N = C_ACTIVE + C_ACTIVE_MAX
K_NAMES = ("T0", "SUB_CYCLES", "TX_SEEN", "BYTES_OUT", "RX_POS", "RX_ESC", "LETTER", "ACTIVE_UNTIL", "LAST_UPDATE",
           "LAZY_UNTIL", "LAZY_SET", "LAZY_REQ", "LAZY_WIN", "LAZY_NTX", "LAZY_SKIPS", "LAZY", "IDLE_TICKS",
           "ACTIVE_TICKS", "ACTIVE_STEP", "LAZY_MAX", "ERR", "UPDATES", "CBUS_ON", "GATE", "PD_ATTN", "PD_ACK",
           "SCIF_BASE", "RD_STATE", "RUNS")
K = {n: i for i, n in enumerate(K_NAMES)}
K_N = len(K_NAMES)


class Ctx(ctypes.Structure):
    _fields_ = [("executed", ctypes.c_uint64), ("limit", ctypes.c_uint64),
                ("uc", ctypes.c_void_p), ("hook", ctypes.c_size_t),
                # the idle skip (subfast.c): skip_on, dirty and probe are set by the run loop
                ("skip_on", ctypes.c_int32), ("dirty", ctypes.c_int32), ("probe", ctypes.c_int32),
                ("have", ctypes.c_int32), ("period_known", ctypes.c_int32), ("pad", ctypes.c_int32),
                ("total", ctypes.c_uint64), ("anchor", ctypes.c_uint64), ("snap_total", ctypes.c_uint64),
                ("period", ctypes.c_uint64), ("bound", ctypes.c_uint64),
                ("skipped", ctypes.c_uint64), ("matches", ctypes.c_uint64), ("snapshots", ctypes.c_uint64),
                ("primask", ctypes.c_uint32), ("pad2", ctypes.c_uint32),
                ("owner", ctypes.c_void_p), ("ret_hook", ctypes.c_size_t),
                ("ret_pc", ctypes.c_uint32), ("ret_stop", ctypes.c_int32), ("ret_addr", ctypes.c_uint64),
                ("ramp", ctypes.c_void_p),
                ("regs", ctypes.c_uint32 * 18), ("ram", ctypes.c_uint8 * 0x2000), ("tmp", ctypes.c_uint8 * 0x2000)]


def build() -> Path:
    new = DLL.with_suffix(".new.dll")
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-shared", "-target", "x86_64-windows-gnu",
           "-I", str(UC_DIR / "include"), "-I", str(cbus.CDIR), str(HERE / "subfast.c"), str(cbus.SOURCE),
           "-o", str(new)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    try:
        os.replace(new, DLL)
    except PermissionError:
        # another emulator has the library loaded: Windows lets a loaded file be renamed, not replaced
        os.replace(DLL, DLL.with_suffix(f".old{os.getpid()}.dll"))
        os.replace(new, DLL)
    return DLL


def lib() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        os.add_dll_directory(str(UC_DIR / "lib"))
        if not DLL.exists() or DLL.stat().st_mtime < max(p.stat().st_mtime for p in SOURCES):
            build()
        L = cbus.declare(ctypes.CDLL(str(DLL)))
        missing = L.subfast_init()
        if missing:
            raise RuntimeError(f"subfast: {missing} Unicorn functions not found in unicorn.dll")
        vp, i32, i64, u32 = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64, ctypes.c_uint32
        sig = {
            "subcpu_create": ([vp, vp, u32, i32, i64], vp), "subcpu_state": ([vp], vp), "subcpu_bus": ([vp], vp),
            "subcpu_fast": ([vp], ctypes.POINTER(Ctx)), "subcpu_run": ([vp, i64], i32),
            "subcpu_waiting": ([vp], ctypes.c_int),
            "sublink_new": ([vp], vp), "sublink_state": ([vp], vp),
            "sublink_log": ([vp, ctypes.c_int, ctypes.POINTER(u32)], vp),
            "sublink_log_set": ([vp, ctypes.c_int, ctypes.c_char_p, u32], ctypes.c_int),
            "sublink_quiet": ([vp, i64], i64),
            "sublink_frame_ticks": ([vp, ctypes.c_int, ctypes.POINTER(u32)], vp),
            "sublink_update": ([vp, i64, i32, i32, i64, ctypes.c_char_p, i64, i32, i64, vp, ctypes.POINTER(i32)],
                               ctypes.c_int),
            "sublink_set_cbus": ([vp, vp, vp, vp, vp, i64, i64, i64, i64], None),
            "sublink_gate": ([vp, ctypes.c_int], i64),
        }
        for name, (args, res) in sig.items():
            f = getattr(L, name)
            f.argtypes, f.restype = args, res
        _lib = L
    return _lib


def usable() -> ctypes.CDLL | None:
    """The library, or None when the C version is off (IC705_SUB_C=0) or cannot be built / loaded."""
    if not cbus.use_c():
        return None
    try:
        return lib()
    except Exception as e:                 # noqa: BLE001
        print(f"emu_unicorn: subfast not usable ({type(e).__name__}: {e}); the sub-CPU runs in Python "
              "(set IC705_SUB_C=0 to silence this)", file=sys.stderr)
        return None


def handle(uc) -> int:
    h = uc._uch
    return h.value if hasattr(h, "value") else h
