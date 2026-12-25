"""tools/rza1h/program_form.py: what the partner chips must answer is found in a program by how the code uses it.
Made-up programs only (tests/made_up_program.py)."""
from __future__ import annotations

import unittest

from tests import made_up_program as made
from tools.rza1h.machine import Bus
from tools.rza1h.program_form import PROGRAM, FormError, ic705_versions, ic9700_places


class Ic705(unittest.TestCase):
    def test_the_texts_are_found(self):
        for row in (0x1000, 0x2000, 0x2F0C):
            self.assertEqual(ic705_versions(made.ic705(row=row)), made.IC705_TEXTS)

    def test_equal_texts_kept_once(self):
        two = {k: v for k, v in made.IC705_TEXTS.items() if k != "fpga"}
        self.assertEqual(ic705_versions(made.ic705(two))["fpga"], two["dsp"])

    def test_another_program_is_an_error(self):
        for bad in (bytes(0x8000), made.ic705({**made.IC705_TEXTS, "dv": "text"})):
            with self.assertRaisesRegex(FormError, "0 places .* row of version texts"):
                ic705_versions(bad)
        with self.assertRaisesRegex(FormError, "2 places"):
            ic705_versions(made.ic705() + made.ic705())

    def test_the_partners_take_them_when_the_links_start(self):
        b, program = Bus(), made.ic705()
        with self.assertRaises(RuntimeError):                       # no memory: no answer made up
            b.dvdsp.version_reply()
        b.mem_read = lambda a, n: program[a - PROGRAM:a - PROGRAM + n]
        self.assertFalse(any(b.panel.status[3:15]))
        b.write(0, b.scif[3].base + 4, 1, 7)                        # the speed of the sub-CPU's link
        self.assertEqual(b.panel.status[3:9], b"987X00")
        self.assertEqual(b.dspver.VERSIONS[0, 0], b"7.65")
        self.assertEqual((b.dspver.VERSIONS[1, 0], b.dspver.VERSIONS[2, 0]), (b"5.43", b"5.43"))
        self.assertIn(b"6.54", b.dvdsp.version_reply())


class Ic9700(unittest.TestCase):
    def test_the_places_are_found(self):
        self.assertEqual(ic9700_places(made.ic9700()), {k: PROGRAM + v for k, v in made.IC9700_PLACES.items()})

    def test_another_program_is_an_error(self):
        program = bytearray(made.ic9700())
        for at, what in ((0x3000, "the FPGA's name"), (0x4004, "the destination")):
            bad = bytearray(program)
            bad[at:at + 4] = bytes(4)
            with self.assertRaisesRegex(FormError, f"0 places .* {what}"):
                ic9700_places(bytes(bad))


if __name__ == "__main__":
    unittest.main()
