# SPDX-License-Identifier: GPL-2.0-only
"""Tests that run a radio's own program in the emulator (slow). They run only
with IC705_EMU=1 / IC9700_EMU=1 and the local firmware files under work/:

    IC705_EMU=1 python -m unittest discover -s emu_unicorn/emutests -t .
"""
