"""Tests for tools.ic7300dat (the IC-7300 DAT container, the emulator's flash image and the one step
that puts another program into a DAT).

Run:  .venv/Scripts/python -m unittest tests.test_ic7300dat   (from the repo root)

The synthetic tests build a DAT here (no firmware bytes). The test with your own DAT needs it in
work/ic7300/ (*.dat; not in Git) and is skipped when there is none.
"""

from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from tools.ic7300dat import lzss
from tools.ic7300dat import cli
from tools.ic7300dat import format as F

ROOT = Path(__file__).resolve().parents[1]
USER_DATS = sorted((ROOT / "work" / "ic7300").glob("*.dat")) if (ROOT / "work" / "ic7300").is_dir() else []

PROGRAM = b"synthetic program " * 400 + bytes(range(256)) * 8
IMAGES = {"part1": b"part one " * 300, "part2": bytes(range(256)) * 20, "part3": bytes(3000)}


def synthetic_dat(main_len: int = 0x30000) -> bytes:
    main = bytearray(b"\xff" * main_len)
    main[0:16] = b"synthetic loader"
    stream = lzss.encode(PROGRAM)
    struct.pack_into("<I", main, F.PROGRAM_OFFSET, len(PROGRAM))
    main[F.PROGRAM_OFFSET + 4:F.PROGRAM_OFFSET + 4 + len(stream)] = stream
    hdr = bytearray(F.HEADER_SIZE)
    struct.pack_into("<I", hdr, 0, 0x12345678)
    hdr[4:16] = b"TEST-0000000"
    struct.pack_into("<I", hdr, 0x10, main_len)
    body = bytes(main) + F.md5(bytes(main))
    for name, (f_len, f_unp) in F._PART_FIELDS.items():
        packed = lzss.encode(IMAGES[name])
        struct.pack_into("<II", hdr, f_len, len(packed), len(IMAGES[name]))
        body += packed + F.md5(packed)
    return bytes(hdr) + body + b"\x00\x00"


class Synthetic(unittest.TestCase):
    def test_parse_and_unpack(self):
        dat = F.parse(synthetic_dat())
        self.assertEqual(dat.version, "TEST-0000000")
        self.assertEqual(dat.program(), PROGRAM)
        for name in F.PARTS:
            self.assertEqual(dat.part_image(name), IMAGES[name])
        self.assertEqual(F.check(synthetic_dat(), deep=True), [])

    def test_flash_image(self):
        dat = F.parse(synthetic_dat())
        img = F.main_flash_image(dat)
        self.assertEqual(len(img), F.FLASH_SIZE)
        self.assertEqual(img[:len(dat.main)], dat.main)
        self.assertEqual(set(img[len(dat.main):]), {0xFF})

    def test_flash_image_both_sides(self):
        main = bytearray(synthetic_dat()[F.HEADER_SIZE:F.HEADER_SIZE + 0x30000])
        dat = F.parse(synthetic_dat())
        mark = bytes(range(0x41, 0x51))                      # a made-up 16-byte version mark
        dat.main = bytes(main[:F.VERSION_MARK]) + mark + bytes(main[F.VERSION_MARK + 16:])
        a = F.main_flash_image(dat, "ab", "a")
        b = F.main_flash_image(dat, "ab", "b")
        for img in (a, b):
            self.assertEqual(img[:len(dat.main)], dat.main)
            n = len(dat.main) - F.SIDE_B_FROM
            self.assertEqual(img[F.SIDE_B_BASE:F.SIDE_B_BASE + n], dat.main[F.SIDE_B_FROM:])
        self.assertEqual(set(a[F.SIDE_B_MARK:F.SIDE_B_MARK + 16]), {0xFF})
        self.assertEqual(b[F.SIDE_B_MARK:F.SIDE_B_MARK + 16], mark)
        self.assertEqual(a[:F.SIDE_B_MARK], b[:F.SIDE_B_MARK])
        with self.assertRaises(F.DatFormatError):
            F.main_flash_image(dat, "a", "b")

    def test_bad_md5(self):
        buf = bytearray(synthetic_dat())
        buf[F.HEADER_SIZE + 5] ^= 1                    # a byte of main
        self.assertIn("main: MD5 does not match", F.check(bytes(buf)))
        with self.assertRaises(F.DatFormatError):
            F.parse(bytes(buf))

    def test_bad_length(self):
        buf = synthetic_dat() + b"\x00"
        self.assertTrue(F.check(buf))
        self.assertTrue(F.check(buf[:10]))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.dat"
            p.write_bytes(synthetic_dat())
            self.assertEqual(cli.main(["check", str(p)]), 0)
            self.assertEqual(cli.main(["flash", str(p), str(Path(d) / "f.bin")]), 0)
            self.assertEqual(len((Path(d) / "f.bin").read_bytes()), F.FLASH_SIZE)
            self.assertEqual(cli.main(["split", str(p), str(Path(d) / "s")]), 0)
            self.assertEqual((Path(d) / "s" / "program.bin").read_bytes(), PROGRAM)
            self.assertEqual((Path(d) / "s" / "part2.img").read_bytes(), IMAGES["part2"])


class Combine(unittest.TestCase):
    """with_program: the one step that puts another program into the user's DAT."""

    def test_other_program(self):
        buf = synthetic_dat()
        other = bytes(b ^ 0x5A for b in PROGRAM)              # the same length, other bytes
        out = F.with_program(buf, other)
        self.assertEqual(F.check(out, deep=True), [])
        dat, new = F.parse(buf), F.parse(out)
        self.assertEqual(new.program(), other)
        self.assertEqual(new.header, dat.header)
        self.assertEqual(new.parts, dat.parts)
        self.assertEqual(new.tail, dat.tail)
        self.assertEqual(new.main[:F.PROGRAM_OFFSET], dat.main[:F.PROGRAM_OFFSET])
        self.assertEqual(len(out), len(buf))

    def test_refused(self):
        buf = synthetic_dat()
        with self.assertRaises(F.DatFormatError):
            F.with_program(buf, PROGRAM + b"x")                 # another length
        with self.assertRaises(F.DatFormatError):
            F.with_program(buf, PROGRAM, main_md5="00" * 16)    # not the firmware expected
        md5 = F.md5(F.parse(buf).main).hex()
        self.assertEqual(F.parse(F.with_program(buf, PROGRAM, main_md5=md5)).program(), PROGRAM)


@unittest.skipUnless(USER_DATS, "no DAT of your own in work/ic7300/")
class UserDat(unittest.TestCase):
    def test_user_dat(self):
        for p in USER_DATS:
            buf = p.read_bytes()
            self.assertEqual(F.check(buf, deep=True), [], p)
            dat = F.parse(buf)
            img = F.main_flash_image(dat)
            self.assertEqual(len(img), F.FLASH_SIZE)
            self.assertEqual(img[:len(dat.main)], dat.main)
            self.assertEqual(set(img[F.SIDE_B_MARK:F.SIDE_B_MARK + 16]), {0xFF})
            from tools.rza1h.radio_detect import radio_of
            self.assertEqual(radio_of(img), "ic7300", p)


class Packing(unittest.TestCase):
    def test_a_faster_version_gives_the_same_bytes(self):
        data = (PROGRAM + bytes(5000) + IMAGES["part2"]) * 2
        packed = lzss.encode(data)
        self.assertEqual(packed, lzss.encode_py(data))
        self.assertEqual(lzss.decode(packed, len(data)), lzss.decode_py(packed, len(data)))


if __name__ == "__main__":
    unittest.main()
