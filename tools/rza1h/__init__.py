"""RZ/A1H machine description and peripheral models for the IC-705 firmware.

This package must not depend on any CPU emulator. Emulator front ends (for
example emu_unicorn/, which is GPL-2.0 because it links Unicorn) talk to it
only through Bus.read() / Bus.write() and the constants below.
"""
