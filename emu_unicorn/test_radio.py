# SPDX-License-Identifier: GPL-2.0-only
"""emu_unicorn/radio.py: one entry for every radio. No firmware is needed (blank flash images).

    .venv/Scripts/python -m unittest emu_unicorn.test_radio
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from emu_unicorn import radio
from tools.rza1h import machine as M

BLANK = bytes([0xFF]) * M.FLASH_SIZE


def blank(name: str) -> radio.Radio:
    spec = radio.SPECS[name]
    return radio.Radio(spec, spec.make(BLANK, None))


class RadioTests(unittest.TestCase):
    def test_every_radio_has_the_same_entry(self):
        for name in radio.SPECS:
            with self.subTest(name):
                r = blank(name)
                self.assertEqual(r.m.bus.board, name)
                self.assertEqual(len(r.eeprom_image()), r.spec.eeprom.total)
                for key in ("MENU", "EXIT", "QUICK", "FUNCTION", "M.SCOPE"):
                    r.key(key, True)
                    r.key(key, False)
                r.touch(100, 50, True)
                r.touch(100, 50, False)
                r.turn("MAIN", 3)
                r.power(True)
                r.power(False)
                self.assertGreater(r.spec.boot_steps, 0)

    def test_no_key_that_transmits(self):
        for name in radio.SPECS:
            s = radio.SPECS[name]
            for table in (s.keys, s.knob_push):
                self.assertFalse({"TRANSMIT", "PTT", "TUNER", "SEND"} & set(table), name)
        self.assertNotIn((16, 0), [k.data for k in radio.SPECS["ic9700"].keys.values()])

    def test_front_table_and_knobs(self):
        r = blank("ic9700")
        t = r.m.bus.front.table
        r.key("MENU", True)
        self.assertEqual(t[13], 1 << 3)
        r.key("MENU", False)
        self.assertEqual(t[13], 0)
        r.turn("MAIN", -1)
        self.assertEqual(bytes(t[24:26]), b"\xff\xff")
        r.turn("SUB_AF", 100)
        self.assertEqual(t[30], 255)
        r.touch(300, 200)
        self.assertEqual((t[19], bytes(t[20:24])), (0, b"\x01\x2c\x00\xc8"))

    def test_mistakes_are_errors(self):
        with self.assertRaises(ValueError):
            radio.detect(BLANK)                                 # no radio is ever assumed
        with self.assertRaises(ValueError):
            radio.open(BLANK)
        r = blank("ic9700")
        with self.assertRaises(KeyError):
            r.key("TRANSMIT", True)
        with self.assertRaises(ValueError):
            r.spec.eeprom.load(r.m, bytes(100))

    def test_a_tool_for_one_radio_refuses_anothers_image(self):
        """No radio is assumed: each command names the image's radio and stops before it makes a machine."""
        import contextlib
        import io
        from unittest import mock
        from emu_unicorn import run, run7300, service, sublink
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "flash.bin"
            p.write_bytes(b"")
            for name in ("ic9700", "ic7300"):
                with mock.patch.object(radio, "detect", return_value=name):
                    with self.assertRaisesRegex(ValueError, f"image of the {radio.SPECS[name].title}.*only the IC-705"):
                        radio.image_of(p, "ic705")
            self.assertRaises(ValueError, radio.image_of, p, "ic705")                    # nobody's
            tools = [(run, [str(p)], "ic7300"), (run7300, [str(p)], "ic705"),
                     (sublink, [str(p), "--spi4", "x", "--eeprom", "x", "--save", "x"], "ic9700")]
            for module, argv, name in tools:
                err = io.StringIO()
                with self.subTest(module.__name__), mock.patch.object(radio, "detect", return_value=name), \
                        contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
                    module.main(argv)
                self.assertEqual(e.exception.code, 2)
                self.assertIn(f"image of the {radio.SPECS[name].title}", err.getvalue())
            for command in (service.Service().cmd_boot, service.Service().cmd_load):
                with mock.patch.object(radio, "detect", return_value="ic9700"), self.assertRaisesRegex(ValueError, "IC-9700"):
                    command({"flash": str(p), "eeprom": "x", "spi4": "x", "snapshot": "x"})

    def test_another_radios_snapshot_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.bin"
            blank("ic7300").m.save_snapshot(p)
            blank("ic7300").m.load_snapshot(p)
            for name in ("ic705", "ic9700"):
                with self.assertRaises(ValueError):
                    blank(name).m.load_snapshot(p)

    def test_memory_outside_the_chip_is_in_the_snapshot(self):
        r = blank("ic9700")
        r.m.uc.mem_write(0x0C123456, b"SDRAM")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.bin"
            r.m.save_snapshot(p)
            q = blank("ic9700")
            q.m.load_snapshot(p)
        self.assertEqual(bytes(q.m.uc.mem_read(0x0C123456, 5)), b"SDRAM")

    def test_power_by_hand_drops_the_press_still_waiting(self):
        r = blank("ic9700")
        r.power_on()
        self.assertIsNotNone(r.m.standby_press)
        r.power(True)
        self.assertIsNone(r.m.standby_press)


if __name__ == "__main__":
    unittest.main()
