# SPDX-License-Identifier: GPL-2.0-only
"""What a git worktree without its own work/ files uses: the main checkout's patched Unicorn, or an error that
says where to put it (emu_unicorn/shared_work.py, unicorn_select.py). No firmware."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from emu_unicorn import shared_work, unicorn_select


class SharedWorkTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.main, self.tree = Path(d.name) / "main", Path(d.name) / "tree"
        (self.main / ".git" / "worktrees" / "tree").mkdir(parents=True)
        self.tree.mkdir()
        (self.tree / ".git").write_text(f"gitdir: {(self.main / '.git' / 'worktrees' / 'tree').as_posix()}\n")

    def put(self, root: Path, rel: str, data: bytes = b"x") -> Path:
        p = root / "work" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def test_main_checkout(self):
        self.assertEqual(shared_work.main_checkout(self.tree), self.main)
        self.assertIsNone(shared_work.main_checkout(self.main))              # .git is a folder there
        self.assertIsNone(shared_work.main_checkout(self.main / "nowhere"))
        (self.tree / ".git").write_text("gitdir: ../main/.git/modules/x\n")  # a submodule
        self.assertIsNone(shared_work.main_checkout(self.tree))
        (self.tree / ".git").write_text("gitdir: ../main/.git/worktrees/tree\n")
        self.assertEqual(shared_work.main_checkout(self.tree).resolve(), self.main.resolve())

    def choose(self, root: Path, **env) -> tuple[str, str | None]:
        e = {k: v for k, v in os.environ.items() if k not in ("IC705_UNICORN", "LIBUNICORN_PATH", "IC705_UNICORN_DIR")}
        with mock.patch.dict(os.environ, {**e, **env}, clear=True), mock.patch.object(unicorn_select, "ROOT", root), \
                mock.patch.object(unicorn_select, "kind", ""), mock.patch.object(unicorn_select.sys, "platform", "win32"):
            return unicorn_select.choose(), os.environ.get("LIBUNICORN_PATH")

    def without(self, what: str):
        return mock.patch.object(unicorn_select, "WITHOUT_PATCHED", what)

    def test_unicorn(self):
        dll = "unicorn/patched/unicorn.dll"
        with self.without("error"), \
                self.assertRaisesRegex(RuntimeError, "no patched Unicorn.*tree.* and .*main.*IC705_UNICORN_DIR"):
            self.choose(self.tree)
        self.assertEqual(self.choose(self.tree, IC705_UNICORN="pip"), ("pip", None))
        there = self.put(self.main, dll).parent
        self.assertEqual(self.choose(self.tree), ("patched", str(there)))    # the main checkout's
        own = self.put(self.tree, dll).parent
        self.assertEqual(self.choose(self.tree), ("patched", str(own)))      # its own first
        with self.assertRaisesRegex(RuntimeError, "nowhere"):                # a folder named wrongly: no other is taken
            self.choose(self.tree, IC705_UNICORN_DIR=str(self.main / "nowhere"))

    def test_the_other_version_says_so(self):
        """WITHOUT_PATCHED = "pip": the PyPI version, with the notice; never in the place of one asked for by name."""
        err = io.StringIO()
        with self.without("pip"), mock.patch.object(unicorn_select.sys, "stderr", err):
            self.assertEqual(self.choose(self.tree), ("pip", None))
            self.assertEqual(err.getvalue(), unicorn_select.SLOW_NOTICE + "\n")
            err.truncate(0)
            for env in ({"IC705_UNICORN": "patched"}, {"IC705_UNICORN_DIR": str(self.main / "nowhere")}):
                with self.assertRaisesRegex(RuntimeError, "no patched Unicorn"):
                    self.choose(self.tree, **env)
            self.assertEqual(self.choose(self.tree, IC705_UNICORN="pip"), ("pip", None))
            there = self.put(self.main, "unicorn/patched/unicorn.dll").parent
            self.assertEqual(self.choose(self.tree), ("patched", str(there)))
            self.assertEqual(err.getvalue(), "")
        with self.without("slow"), self.assertRaisesRegex(RuntimeError, 'use "error" or "pip"'):
            (there / "unicorn.dll").unlink()
            self.choose(self.tree)

    def test_a_console_without_japanese_and_none_at_all(self):
        for err in (io.TextIOWrapper(io.BytesIO(), encoding="ascii"), None):
            with mock.patch.object(unicorn_select.sys, "stderr", err):
                unicorn_select.say_slow()


if __name__ == "__main__":
    unittest.main()
