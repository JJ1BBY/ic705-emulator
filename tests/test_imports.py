"""Every import of this repository's own packages (emu_unicorn, tools, tests) names a module that is in
the repository, including imports inside functions. The repository was cut out of a larger project;
this catches a leftover import of a module that was not brought over (it would fail only when that
code path runs, for example turning a dial in the window).

The files are parsed, not imported (tests/ must not import emu_unicorn: test_license_boundary)."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OWN = ("emu_unicorn", "tools", "tests")
SKIP = {".venv", "work", "firmware", ".git", "__pycache__", ".claude", "third_party"}   # .claude: other worktrees


def py_files():
    for p in ROOT.rglob("*.py"):
        if not SKIP.intersection(p.relative_to(ROOT).parts):
            yield p


def exists(module: str) -> bool:
    path = ROOT.joinpath(*module.split("."))
    return path.with_suffix(".py").is_file() or path.is_dir()   # a module, a package or a namespace package


def package_of(p: Path) -> list[str]:
    return list(p.relative_to(ROOT).with_suffix("").parts[:-1])


def imported(p: Path):
    """(line, module) for each import of an own module; `from X import Y` also gives X.Y when Y is a
    module of the package X."""
    tree = ast.parse(p.read_text(encoding="utf-8"), str(p))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name, False
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package_of(p)[:len(package_of(p)) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            yield node.lineno, mod, False
            for a in node.names:
                yield node.lineno, f"{mod}.{a.name}", True


class OwnImportsTests(unittest.TestCase):
    def test_every_own_import_is_in_the_repository(self):
        missing = []
        for p in py_files():
            for line, mod, maybe_name in imported(p):
                if mod.split(".")[0] not in OWN:
                    continue
                if exists(mod):
                    continue
                if maybe_name:
                    continue                 # `from pkg.mod import name`: a name, not a module
                missing.append(f"{p.relative_to(ROOT)}:{line}: {mod}")
        self.assertEqual(missing, [], "imports of modules that are not in this repository")

    def test_the_check_sees_a_missing_module(self):
        self.assertFalse(exists("emu_unicorn.no_such_module"))
        self.assertTrue(exists("emu_unicorn.run"))
        self.assertTrue(exists("tools.rza1h"))


if __name__ == "__main__":
    unittest.main()
