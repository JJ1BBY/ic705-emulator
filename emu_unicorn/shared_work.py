# SPDX-License-Identifier: GPL-2.0-only
"""Files of work/ that a new git worktree does not have: found in the main checkout, read there and never copied
(the patched Unicorn, the test card's base; 2026-12-25). work/ is not in Git, so each worktree starts without it.

Imported before unicorn is chosen (unicorn_select.py): the standard library only."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main_checkout(root: Path = ROOT) -> Path | None:
    """The main checkout when `root` is a linked worktree of it, else None. A worktree's .git is a file that names
    <main>/.git/worktrees/<name>."""
    dot = root / ".git"
    if not dot.is_file():
        return None
    text = dot.read_text(encoding="utf-8").strip()
    if not text.startswith("gitdir:"):
        return None
    git = Path(text[len("gitdir:"):].strip())
    git = git if git.is_absolute() else (root / git).resolve()
    if git.parent.name != "worktrees" or git.parent.parent.name != ".git":
        return None                                       # a submodule, or a bare repository's worktree
    return git.parent.parent.parent


def places(rel: str | Path, root: Path = ROOT) -> list[Path]:
    """Where work/<rel> may be: this checkout, then the main one."""
    main = main_checkout(root)
    return [r / "work" / rel for r in (root, main) if r is not None]
