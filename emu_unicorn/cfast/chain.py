# SPDX-License-Identifier: GPL-2.0-only
"""The per-slice chain hash of compare.py (C-2.2): the Python run loop and the C
slice loop (cslice.c, `mix`) must compute the same value."""

CHAIN_INIT = 0xCBF29CE484222325
MASK64 = (1 << 64) - 1


def chain_step(h: int, ticks: int, pc: int, irq: int, taken: int) -> int:
    for v in (ticks, pc, irq, taken):
        h = ((h ^ (v & MASK64)) * 0x100000001B3) & MASK64
    return h
