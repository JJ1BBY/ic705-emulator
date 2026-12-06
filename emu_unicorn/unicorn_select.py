# SPDX-License-Identifier: GPL-2.0-only
"""Which unicorn.dll the process uses (C-2.2-13).

The default is the Unicorn that has the store fast-path fix (emu_unicorn/unicorn-patches/, built by hand
into work/unicorn/patched/unicorn.dll); when it is not there, the unicorn package from PyPI (same
behaviour of the emulated machine, slower) with a one-line note on stderr.

    IC705_UNICORN=pip       the PyPI version, no note
    IC705_UNICORN=patched   the patched version is required (RuntimeError if it is missing or not the one loaded)
    LIBUNICORN_PATH=<dir>   an explicit directory of a unicorn.dll (wins over both)
    IC705_UNICORN_DIR=<dir> where to look for the patched one (default work/unicorn/patched; for tests)

emu_unicorn/__init__.py calls choose() before anything imports unicorn (the Python binding loads the
library at import time and looks in LIBUNICORN_PATH first)."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_HELP = "build: emu_unicorn/unicorn-patches/README.md"
kind = "pip"                    # "patched", "pip" or "explicit" (after choose())
loaded = ""                     # path of the unicorn.dll that was loaded (after verify())


def choose() -> str:
    global kind
    mode = os.environ.get("IC705_UNICORN", "")
    if mode not in ("", "pip", "patched"):
        raise RuntimeError(f'IC705_UNICORN="{mode}": use "pip" or "patched"')
    if sys.platform != "win32":
        kind = "pip"
        return kind
    if os.environ.get("LIBUNICORN_PATH"):
        kind = "explicit"
        return kind
    if mode == "pip":
        kind = "pip"
        return kind
    d = Path(os.environ.get("IC705_UNICORN_DIR") or ROOT / "work" / "unicorn" / "patched")
    if (d / "unicorn.dll").exists():
        os.environ["LIBUNICORN_PATH"] = str(d)
        kind = "patched"
        return kind
    if mode == "patched":
        raise RuntimeError(f"IC705_UNICORN=patched, but {d / 'unicorn.dll'} does not exist ({BUILD_HELP})")
    kind = "pip"
    print("emu_unicorn: no patched Unicorn (work/unicorn/patched/unicorn.dll): the PyPI version is used; "
          f"the machine behaves the same, only slower, except that the RTOS threads share the VFP registers "
          f"(no patch 0007, MODEL_VERSION 15) ({BUILD_HELP})", file=sys.stderr)
    return kind


def verify() -> str:
    """After `import unicorn`: the path of the unicorn.dll the process has loaded; checked against the choice."""
    global loaded
    if sys.platform != "win32":
        return ""
    k = ctypes.windll.kernel32
    k.GetModuleHandleW.restype = ctypes.c_void_p
    k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    k.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32]
    h = k.GetModuleHandleW("unicorn.dll")
    buf = ctypes.create_unicode_buffer(520)
    k.GetModuleFileNameW(ctypes.c_void_p(h), buf, 520)
    loaded = buf.value
    want = os.environ.get("LIBUNICORN_PATH")
    if kind in ("patched", "explicit") and want and \
            os.path.normcase(os.path.dirname(os.path.abspath(loaded))) != os.path.normcase(os.path.abspath(want)):
        if kind == "patched" and os.environ.get("IC705_UNICORN") == "patched":
            raise RuntimeError(f"IC705_UNICORN=patched, but {loaded} was loaded")
        print(f"emu_unicorn: {want} was asked for, {loaded} was loaded", file=sys.stderr)
    return loaded
