# SPDX-License-Identifier: GPL-2.0-only
"""The sub-CPU firmware (STM32L051) in its own emulator, driven over the link as the main CPU
does. Needs the sub-CPU's flash image you prepared (README, section 1):
work/subcpu_flash.bin, or the path in IC705_SUB_IMAGE; takes some tens of seconds. Without it,
only the tests that need no firmware run."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE = Path(os.environ.get("IC705_SUB_IMAGE", ROOT / "work" / "subcpu_flash.bin"))


def init_image() -> bytes:
    """A 22-byte control image made for these tests. No byte is copied from what the main CPU's
    firmware writes: bytes 0-10 and 12 are 0, bytes 11 and 13 carry the one-shot bits the tests
    watch (bit 3 of 11, bits 0-1 of 13) and bit 2 of 13, which must stay, and bytes 14-21 are key
    windows worked out from our own ladder levels (tools/stm32l0/keys.py LEVELS): the no-key
    level, then high and low edge of each window from the top one down, the lowest window's
    low edge being 0 (each value / 4, the unit the sub-CPU takes)."""
    from tools.stm32l0 import keys
    half = 40                                                     # half a window, in 10-bit steps
    mids = [round(v * 1023) for v in keys.LEVELS]                 # the middle of each window
    edges = [(mids[-1] + half + 1023) // 2]                       # between the top window and idle
    for mid in reversed(mids):
        edges += [mid + half, mid - half]
    edges.pop()                                                   # the lowest window starts at 0
    assert len(edges) == 8 and all(a > b > 0 for a, b in zip(edges, edges[1:])), edges
    return bytes(11) + bytes([0x08, 0x00, 0x07]) + bytes(e // 4 for e in edges)


INIT_IMAGE = init_image()


class VersionLetterTests(unittest.TestCase):
    def test_rewrite_only_the_region_letter(self):
        """sublink's version_letter: status byte 6 of a sub frame, 'E' -> 'J'; escapes and other
        positions untouched."""
        from emu_unicorn.sublink import SubCpuLink
        link = SubCpuLink.__new__(SubCpuLink)
        link.version_letter, link._rx_pos, link._rx_esc = ord("J"), None, False
        # bytes 0-14 of a status report: three escaped ones, then two versions of six characters (made up)
        frame = b"\xfc\x00" + b"\xff\x0f" * 3 + b"987E65" + b"432E10" + b"\xfe"
        out = bytes(link._rewrite(b) for b in frame)
        self.assertEqual(out, frame.replace(b"987E65", b"987J65"))
        frame = bytes.fromhex("fc0545fe")                    # a frame starting at byte 5: byte 5 stays
        self.assertEqual(bytes(link._rewrite(b) for b in frame), frame)
        frame = bytes.fromhex("fc0645fe")                    # starting at byte 6: rewritten
        self.assertEqual(bytes(link._rewrite(b) for b in frame), bytes.fromhex("fc064afe"))
        link.version_letter = None
        self.assertEqual(bytes(link._rewrite(b) for b in bytes.fromhex("fc0645fe")), bytes.fromhex("fc0645fe"))


class SubImageTests(unittest.TestCase):
    def test_the_image_is_checked(self):
        """sublink.sub_flash takes a 64 KiB image that starts with this chip's vector table only."""
        import tempfile
        from emu_unicorn.sublink import sub_flash
        good = (0x20002000).to_bytes(4, "little") + (0x08000E71).to_bytes(4, "little") + bytes(0x10000 - 8)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub.bin"
            p.write_bytes(good)
            self.assertEqual(len(sub_flash(p)), 0x10000)
            for bad in (good[:-1], bytes(0x10000), (0x20002000).to_bytes(4, "little") + (0x08000E70).to_bytes(4, "little") + bytes(0x10000 - 8)):
                p.write_bytes(bad)
                with self.assertRaises(ValueError):
                    sub_flash(p)


@unittest.skipUnless(IMAGE.exists(), f"no sub-CPU flash image at {IMAGE} (README, section 1)")
class SubCpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from emu_unicorn.sublink import sub_flash
        cls.flash = sub_flash(IMAGE)

    def start(self):
        from emu_unicorn.subcpu import SubCpu
        from tools.stm32l0 import master as M
        m = SubCpu(self.flash)
        m.run(2_000_000)
        link = M.Master(m.bus, m.run)
        table = bytearray(54)

        def rx(n=1, timeout=1_600_000):
            got = []
            for _ in range(n):
                f = link.receive(timeout=timeout)
                M.status_update(table, f)
                got.append(f)
            return got
        return m, link, table, rx

    def test_boot_sleeps_until_the_main_calls(self):
        m, link, table, rx = self.start()
        self.assertTrue(m.sleeping)
        self.assertEqual(m.bus.spi1.cr1, 0x283)                 # slave, mode 3, LSB first
        self.assertEqual(m.bus.exti.ftsr & m.bus.exti.imr, 1 << 13)   # woken by PC13 going low
        self.assertEqual(m.bus.gpio["B"].odr & 0x90, 0x90)       # PB4 (attention), PB7 (acknowledge) high
        self.assertFalse(link.attention())

    def test_start_up_and_version(self):
        from tools.stm32l0 import master as M
        m, link, table, rx = self.start()
        link.send(M.command(0xA4))
        f = rx()[0]
        self.assertEqual(f[:2], b"\xfc\x00")
        for at in (3, 9):                                         # two versions: three digits, region, two digits
            self.assertRegex(bytes(table[at:at + 6]), rb"^[0-9]{3}[A-Z][0-9]{2}$")
        link.send(M.write(0, INIT_IMAGE))
        rx()
        img = m.read(0x200001B0, 22)                              # the sub's control image
        self.assertEqual(img[:11] + img[14:], INIT_IMAGE[:11] + INIT_IMAGE[14:])
        self.assertEqual((img[11], img[13]), (0x00, 0x04))       # one-shot bits taken (3 of 11, 0-1 of 13)

    def test_monitor_values_follow_the_adc(self):
        from tools.stm32l0 import master as M
        m, link, table, rx = self.start()
        for ch, v in ((6, 0.25), (8, 0.5), (9, 0.75), (7, 0.125), (4, 0.375), (5, 0.625)):
            m.bus.adc.values[ch] = v
        link.send(M.command(0xA4))
        rx()
        link.send(M.write(0, INIT_IMAGE))
        rx()
        m.run(1_600_000)
        link.send(M.write(0x0C, b"\x3f"))                         # the six "measure" requests
        self.assertEqual(rx()[0][1], 39)                          # the answer: values 4-9 (bytes 39-50)
        vals =[table[31 + 2 * k] * 128 + table[32 + 2 * k] for k in range(4, 10)]
        self.assertEqual(vals, [round(v * 1023) for v in (0.25, 0.5, 0.75, 0.125, 0.375, 0.625)])

    def test_power_down_and_wake(self):
        """`FB A3` (the main's start-up check ends with it) puts the sub-CPU back to sleep with
        the ADC off; `FB A1` must still be acknowledged (it hung while the ADC model kept ADEN)."""
        from tools.stm32l0 import master as M
        m, link, table, rx = self.start()
        link.send(M.command(0xA4))
        rx()
        link.send(M.command(0xA3))
        m.run(1_600_000)
        self.assertTrue(m.sleeping)
        self.assertEqual(m.bus.adc.r.get(0x08, 0) & 1, 0)            # ADEN off
        link.send(M.command(0xA1), timeout=800_000)                  # raises on no acknowledge

    def test_pin_key(self):
        """Row 1 bit 7 is pin PC15 (low = pressed), not a ladder."""
        from tools.stm32l0 import master as M
        m, link, table, rx = self.start()
        link.send(M.command(0xA4))
        rx()
        link.send(M.write(0, INIT_IMAGE))
        rx()
        m.bus.gpio["C"].set_input(15, 0)
        m.run(800_000)
        self.assertTrue(link.attention())
        rx()
        self.assertEqual((table[51], table[52]), (0, 0x80))

    def test_key_ladders(self):
        from tools.stm32l0 import keys
        from tools.stm32l0 import master as M
        m, link, table, rx = self.start()
        link.send(M.command(0xA4))
        rx()
        link.send(M.write(0, INIT_IMAGE))
        rx()
        for name in ("QUICK", "MENU", "EXIT"):
            keys.press(m.bus.adc, name)
            m.run(800_000)
            self.assertTrue(link.attention(), name)               # a key change is reported unasked
            f = rx()[0]
            self.assertEqual(f[1], 51, name)
            row, bit = keys.NAMES[name]
            self.assertEqual((table[51], table[52]), ((1 << bit, 0) if row == 0 else (0, 1 << bit)), name)
            keys.release_all(m.bus.adc)
            m.run(800_000)
            self.assertTrue(link.attention(), name)               # and the release
            rx()
            self.assertEqual((table[51], table[52]), (0, 0), name)


if __name__ == "__main__":
    unittest.main()
