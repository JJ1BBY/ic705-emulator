"""Keep Unicorn (and emu_unicorn/, which links it) out of the rest of the repo.

The whole repository is GPL-2.0-only (LICENSE); this boundary keeps the peripheral
models in tools/ free of any particular CPU emulator. Only files inside emu_unicorn/
may import `unicorn` or `emu_unicorn`. The same holds for C: only .c/.h files inside
emu_unicorn/ may use the Unicorn API or include its headers or the emulator's files;
they are marked GPL-2.0-only.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", "work", "firmware", ".git", "__pycache__"}
# an import statement naming one of them anywhere in its list, a `from` import, and an
# import by name (importlib's import_module or __import__ with the name as a string)
GPL_IMPORT = re.compile(r"^\s*(?:import\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*|from\s+)(unicorn|emu_unicorn)\b"
                        r"""|(?:import_module|__import__)\(\s*["'](unicorn|emu_unicorn)\b""", re.M)


# C code: the Unicorn headers, its API (uc_*), its DLL, or the emulator's files
GPL_C = re.compile(r'#\s*include\s*[<"][^>"]*(unicorn|emu_unicorn)|uc_[a-z_]+\s*\(|UC_[A-Z0-9_]+'
                   r'|unicorn\.dll|emu_unicorn', re.I)


def walk(suffixes):
    """Files with these suffixes, not going into SKIP_DIRS at the top (work/ can hold large
    builds: walking it first and skipping later is slow)."""
    import os
    for d, dirs, files in os.walk(ROOT):
        if Path(d) == ROOT:
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            if f.endswith(suffixes):
                yield Path(d) / f


def c_files():
    for ext in ((".c", ".h"),):
        for p in walk(ext):
            rel = p.relative_to(ROOT)
            if rel.parts[0] in SKIP_DIRS or "__pycache__" in rel.parts or "third_party" in rel.parts:
                continue
            yield rel, p


def python_files():
    for p in walk((".py",)):
        rel = p.relative_to(ROOT)
        if rel.parts[0] in SKIP_DIRS or "__pycache__" in rel.parts:
            continue
        yield rel, p


class LicenseBoundaryTests(unittest.TestCase):
    def test_only_emu_unicorn_imports_gpl_code(self):
        offenders = []
        for rel, p in python_files():
            if rel.parts[0] == "emu_unicorn":
                continue
            if GPL_IMPORT.search(p.read_text(encoding="utf-8")):
                offenders.append(str(rel))
        self.assertEqual(offenders, [], "GPL imports outside emu_unicorn/")

    def test_only_emu_unicorn_c_uses_unicorn(self):
        """tools/rza1h/c/ (the models in C) has no Unicorn in it (C-2.2): the CPU front end
        can be replaced without touching the models."""
        offenders = []
        for rel, p in c_files():
            if rel.parts[0] == "emu_unicorn":
                continue
            m = GPL_C.search(p.read_text(encoding="utf-8", errors="replace"))
            if m:
                offenders.append(f"{rel}: {m.group(0)!r}")
        self.assertEqual(offenders, [], "Unicorn / emulator names in C outside emu_unicorn/")

    def test_emu_unicorn_c_is_marked_gpl(self):
        for rel, p in c_files():
            if rel.parts[0] == "emu_unicorn":
                first = p.read_text(encoding="utf-8").splitlines()[0]
                self.assertIn("SPDX-License-Identifier: GPL-2.0-only", first, str(rel))

    def test_emu_unicorn_is_marked_gpl(self):
        self.assertTrue((ROOT / "emu_unicorn" / "LICENSE").exists())
        for rel, p in python_files():
            if rel.parts[0] == "emu_unicorn":
                self.assertIn("SPDX-License-Identifier: GPL-2.0-only",
                              p.read_text(encoding="utf-8").splitlines()[0], str(rel))


if __name__ == "__main__":
    unittest.main()
