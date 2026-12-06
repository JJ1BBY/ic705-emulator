# SPDX-License-Identifier: GPL-2.0-only
"""Unicorn front end for the RZ/A1H machine in tools/rza1h.

This directory is the only place that imports Unicorn (GPL-2.0), so this
directory is licensed GPL-2.0-only. Nothing outside emu_unicorn/ may import
it (enforced by tests/test_license_boundary.py). It reads the main flash
image from a file the user provides (README).
"""

# which unicorn.dll: before anything imports unicorn (C-2.2-13)
from emu_unicorn import unicorn_select as _unicorn_select  # noqa: E402
_unicorn_select.choose()
import unicorn as _unicorn  # noqa: E402,F401
_unicorn_select.verify()
