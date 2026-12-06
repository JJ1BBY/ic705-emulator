# SPDX-License-Identifier: GPL-2.0-only
"""C-2.1: ARMv7-A exception entry in C (cexc.dll), as a drop-in for
UnicornMachine._exception. Build with `python -m emu_unicorn.cfast.build`.
Used by UnicornMachine unless the environment variable IC705_C_EXC is "0" (C-2.2-7)."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import unicorn

HERE = Path(__file__).resolve().parent
UC_DIR = Path(unicorn.__file__).resolve().parent          # site-packages/unicorn
DLL = HERE / "cexc.dll"
_lib = None


def build() -> Path:
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-shared",
           "-target", "x86_64-windows-gnu", "-I", str(UC_DIR / "include"),
           str(HERE / "cexc.c"), "-o", str(DLL)]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)
    return DLL


def lib() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        os.add_dll_directory(str(UC_DIR / "lib"))
        if not DLL.exists() or DLL.stat().st_mtime < (HERE / "cexc.c").stat().st_mtime:
            build()                      # C-2.2-7: built on first use (zig), like cslice.dll
        L = ctypes.CDLL(str(DLL))
        missing = L.cexc_init()
        if missing:
            raise RuntimeError(f"cexc: {missing} Unicorn functions not found in unicorn.dll")
        L.cexc_install.argtypes = [ctypes.c_void_p]
        L.cexc_install.restype = ctypes.c_void_p
        L.cexc_take_irq.argtypes = [ctypes.c_void_p]
        L.cexc_pending.argtypes = [ctypes.c_void_p]
        L.cexc_pending.restype = ctypes.c_uint32
        L.cexc_oom.argtypes = [ctypes.c_void_p]
        L.cexc_drain.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
        L.cexc_drain.restype = ctypes.c_uint32
        L.cexc_remove.argtypes = [ctypes.c_void_p]
        L.cexc_vfp_off.argtypes = [ctypes.c_void_p]              # MODEL_VERSION 15
        L.cexc_take_undef.argtypes = [ctypes.c_void_p]
        _lib = L
    return _lib


def available() -> tuple[bool, str]:
    try:
        lib()
        return True, ""
    except Exception as e:            # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def handle(uc) -> int:
    """The uc_engine* behind a Python Uc object."""
    h = uc._uch
    return h.value if hasattr(h, "value") else h


def install(uc) -> int:
    """Hook UC_HOOK_INTR natively for this Uc. Returns the context pointer."""
    ctx = lib().cexc_install(handle(uc))
    if not ctx:
        raise RuntimeError("cexc_install failed")
    return ctx


def take_irq(ctx: int) -> None:
    lib().cexc_take_irq(ctx)


def vfp_off(uc) -> bool:
    return bool(lib().cexc_vfp_off(handle(uc)))


def take_undef(ctx: int) -> None:
    """MODEL_VERSION 15: enter UNDEF for the instruction at PC (LR = PC + 4 ARM / + 2 Thumb)."""
    lib().cexc_take_undef(ctx)


def drain(ctx: int) -> list[tuple[int, int, int]]:
    """Recorded (pc, intno, cpsr), oldest first; removes them from C."""
    L = lib()
    n = L.cexc_pending(ctx)
    if not n:
        return []
    if L.cexc_oom(ctx):
        raise MemoryError("cexc: the record buffer could not grow")
    buf = (ctypes.c_uint32 * (3 * n))()
    k = L.cexc_drain(ctx, buf, n)
    return [(buf[3 * i], buf[3 * i + 1], buf[3 * i + 2]) for i in range(k)]


if __name__ == "__main__":
    build()
