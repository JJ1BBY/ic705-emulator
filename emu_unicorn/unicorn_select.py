# SPDX-License-Identifier: GPL-2.0-only
"""Which unicorn.dll the process uses (C-2.2-13).

It is the patched Unicorn (emu_unicorn/unicorn-patches/, built by hand into work/unicorn/patched/unicorn.dll):
this checkout's, else, in a git worktree, the main checkout's, used where it is. The PyPI version is slower and the
RTOS threads share the VFP registers in it, so results can differ. When there is no patched one, WITHOUT_PATCHED
says what happens: "error" (RuntimeError: a test or a build must not run on the other version unnoticed), or "pip"
(the public copy of this repository): the PyPI version, with SLOW_NOTICE on stderr once per process; the window
shows the same for as long as it is open. Other systems than Windows have the PyPI version only.

    IC705_UNICORN=pip       the PyPI version, asked for by name (no notice on stderr)
    IC705_UNICORN=patched   the patched version; without it always an error
    LIBUNICORN_PATH=<dir>   an explicit directory of a unicorn.dll (wins over both)
    IC705_UNICORN_DIR=<dir> the folder of the patched one, looked at instead of the two places above

emu_unicorn/__init__.py calls choose() before anything imports unicorn (the Python binding loads the
library at import time and looks in LIBUNICORN_PATH first)."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from emu_unicorn import shared_work

ROOT = Path(__file__).resolve().parents[1]
BUILD_HELP = "build: emu_unicorn/unicorn-patches/README.md"
WITHOUT_PATCHED = "pip"       # or "pip"; "pip" in the public copy
SLOW_NOTICE = ("Running on the slow version of Unicorn: calculations can be wrong. "
               "The patched one: emu_unicorn/unicorn-patches/README.md\n"
               "遅い版で動いています。計算が違うことがあります。")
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
    own = os.environ.get("IC705_UNICORN_DIR")
    dirs = [Path(own)] if own else shared_work.places("unicorn/patched", ROOT)
    for d in dirs:
        if (d / "unicorn.dll").exists():
            os.environ["LIBUNICORN_PATH"] = str(d)
            kind = "patched"
            return kind
    if WITHOUT_PATCHED not in ("error", "pip"):
        raise RuntimeError(f'unicorn_select.WITHOUT_PATCHED = {WITHOUT_PATCHED!r}: use "error" or "pip"')
    if WITHOUT_PATCHED == "pip" and not mode and not own:     # a version or a folder asked for by name is never replaced
        say_slow()
        kind = "pip"
        return kind
    raise RuntimeError("no patched Unicorn: looked for " + " and ".join(str(d / "unicorn.dll") for d in dirs) +
                       f". Put it there ({BUILD_HELP}), or name its folder with IC705_UNICORN_DIR. "
                       "IC705_UNICORN=pip takes the PyPI version instead: slower, and the RTOS threads share the "
                       "VFP registers")


def say_slow() -> None:
    """The notice for programs without a window: on stderr (stdout is the program's own, JSON in service.py)."""
    if sys.stderr:                                         # None in a program started without a console
        code = sys.stderr.encoding or "utf-8"
        print(SLOW_NOTICE.encode(code, "replace").decode(code), file=sys.stderr, flush=True)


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
        raise RuntimeError(f"emu_unicorn: the unicorn.dll of {want} was asked for, {loaded} was loaded "
                           "(was unicorn imported before emu_unicorn?)")
    return loaded
