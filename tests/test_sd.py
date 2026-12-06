"""Tests for the SD host / card models and the FAT32 image tool."""

from __future__ import annotations

import unittest

from tools.rza1h.fat32 import Fat32
from tools.rza1h.machine import Bus
from tools.rza1h.sdhi import SdCard

BASE = 0xE804E000


class Fat32Tests(unittest.TestCase):
    def test_write_read_list(self):
        img = bytearray(64 * 1024 * 1024)
        fs = Fat32.format(img)
        fs.write_file("IC-705/Setting/A.TXT", b"hello" * 2000)
        fs.mkdir("IC-705/Csv")
        fs2 = Fat32.open(img)
        self.assertEqual(fs2.read_file("IC-705/Setting/A.TXT"), b"hello" * 2000)
        self.assertEqual(sorted(n for n, d, s in fs2.listdir("IC-705")), ["CSV", "SETTING"])
        self.assertEqual(img[510:512], b"\x55\xAA")
        self.assertEqual(bytes(img[8192 * 512 + 82:8192 * 512 + 90]), b"FAT32   ")


    def test_long_names(self):
        """Names that are not upper-case 8.3 get long-name entries (the firmware's card has
        IC-705/OpeningPicture; the user's pictures have names like "tsurugi copy.bmp")."""
        img = bytearray(64 * 1024 * 1024)
        fs = Fat32.format(img)
        fs.write_file("IC-705/OpeningPicture/tsurugi copy.bmp", b"A" * 5000)
        fs.write_file("IC-705/OpeningPicture/elecraftbw.bmp", b"B" * 70000)
        fs.write_file("IC-705/openingpicture/hayabusa.bmp", b"C" * 10)       # found by its long name, any case
        fs = Fat32.open(img)
        self.assertEqual(fs.listdir("IC-705"), [("OPENIN~1", True, 0)])
        self.assertEqual([n for n, d, s in fs.listdir("IC-705/OpeningPicture")],
                         ["TSURUG~1.BMP", "ELECRA~1.BMP", "HAYABUSA.BMP"])   # 8.3 fits: its own name
        self.assertEqual(fs.read_file("IC-705/OpeningPicture/ELECRAFTBW.bmp"), b"B" * 70000)
        self.assertEqual(fs.read_file("IC-705/OPENIN~1/TSURUG~1.BMP"), b"A" * 5000)
        with self.assertRaises(FileExistsError):
            fs.write_file("IC-705/OpeningPicture/Hayabusa.BMP", b"")
        # the long name's pieces: last piece first, each with the 8.3 name's checksum
        c = fs._dir_cluster("IC-705/OpeningPicture", False)
        ents = [e for _, e in fs._entries(c) if e[0] not in (0, 0xE5)][2:]   # after "." and ".."
        self.assertEqual([e[0] for e in ents[:3]], [0x42, 0x01, ord("T")])   # 16 characters: 2 pieces
        csum = 0
        for ch in ents[2][:11]:
            csum = ((csum >> 1) | (csum << 7 & 0x80)) + ch & 0xFF
        self.assertEqual({e[13] for e in ents[:2]}, {csum})
        name = (ents[1][1:11] + ents[1][14:26] + ents[1][28:32] + ents[0][1:11] + ents[0][14:26] + ents[0][28:32])
        self.assertEqual(name.decode("utf-16-le").split("\x00")[0], "tsurugi copy.bmp")


    def test_replace_remove_and_folders(self):
        """Files in and out of a card image from the PC side: replace, delete (clusters come
        back), whole folders with long names."""
        import tempfile
        from pathlib import Path

        from tools.rza1h.fat32 import copy_in, copy_out
        img = bytearray(64 * 1024 * 1024)
        fs = Fat32.format(img)
        free = lambda: sum(1 for c in range(3, 400) if fs._fat(c) == 0)
        start = free()
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "IC-705"
            (src / "Voice" / "sub folder").mkdir(parents=True)
            (src / "Voice" / "hello world.txt").write_bytes(b"one")
            (src / "Voice" / "sub folder" / "A.TXT").write_bytes(b"two" * 5000)
            self.assertEqual(copy_in(fs, src), (2, 0))
            self.assertEqual(copy_in(fs, src, overwrite=False), (0, 2))
            self.assertEqual(fs.names("IC-705/Voice"), [("hello world.txt", False, 3), ("sub folder", True, 0)])
            (src / "Voice" / "hello world.txt").write_bytes(b"changed and longer")
            self.assertEqual(copy_in(fs, src / "Voice", "IC-705"), (2, 0))         # replaced in place
            out = Path(t) / "out"
            self.assertEqual(copy_out(fs, "", out), 2)
            self.assertEqual((out / "IC-705" / "Voice" / "hello world.txt").read_bytes(), b"changed and longer")
            self.assertEqual((out / "IC-705" / "Voice" / "sub folder" / "A.TXT").read_bytes(), b"two" * 5000)
            self.assertEqual(copy_out(fs, "IC-705/Voice/sub folder/a.txt", Path(t) / "one"), 1)
        fs.remove("IC-705")
        self.assertEqual(fs.names(""), [])
        self.assertEqual(free(), start)                        # every cluster is free again
        with self.assertRaises(FileNotFoundError):
            fs.remove("IC-705")

    def test_image_bytes_are_unchanged(self):
        """A fixed series of operations on a 64 MiB card: the whole image, byte for byte, equals the
        expected SHA-256 (the byte layout must not change when the writer is sped up)."""
        import hashlib
        img = bytearray(64 * 1024 * 1024)
        fs = Fat32.format(img)
        big = b"".join(b"%08x" % i for i in range(101 * 4096 // 8))[:101 * 4096]
        self.assertGreater(len(big) // fs.csize, 100)                   # 101 clusters' worth
        fs.write_file("IC-705/big.dat", big)
        fs.write_file("IC-705/small.txt", b"x" * 1234)
        fs.remove("IC-705/big.dat")
        fs.write_file("IC-705/again.dat", big * 2)                      # free clusters first, then past them
        fs.write_file("IC-705/OpeningPicture/tsurugi copy.bmp", b"B" * 50000)   # a long name, no 8.3 form
        self.assertEqual(hashlib.sha256(bytes(img)).hexdigest(), "f8363262ba24451c962267f821d25210aa9c1265a9300046e6177402423015dc")

    def test_writing_to_a_4_gib_card_is_fast(self):
        """A 4 GiB card (the emulator's size) written through mmap is quick (a few seconds, not minutes)."""
        import tempfile
        import time
        from pathlib import Path

        from tools.rza1h.sdhi import create_sparse, open_image
        data = (b"%08x" % 0) * (4 * 1024 * 1024 // 8)
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "card.img"
            create_sparse(path, 4 * 1024 ** 3)
            img = open_image(str(path))
            try:
                fs = Fat32.format(img)
                start = time.perf_counter()
                fs.write_file("IC-705/MODS/big.bin", data)
                elapsed = time.perf_counter() - start
                self.assertLess(elapsed, 5.0)
                self.assertEqual(fs.read_file("IC-705/MODS/big.bin"), data)
            finally:
                img.flush()
                img.close()


class SdhiTests(unittest.TestCase):
    def setUp(self):
        self.bus = Bus()
        self.img = bytearray(4 * 1024 * 1024)
        self.img[512:1024] = bytes(range(256)) * 2
        self.bus.sdhi.insert(SdCard(self.img))

    def cmd(self, word, arg=0):
        b = self.bus
        b.write(0, BASE + 0x04, 2, arg & 0xFFFF)
        b.write(0, BASE + 0x06, 2, arg >> 16)
        b.write(0, BASE + 0x00, 2, word)
        b.advance(200)
        return b.read(0, BASE + 0x0C, 2) | b.read(0, BASE + 0x0E, 2) << 16

    def test_card_detect_and_init(self):
        b = self.bus
        self.assertEqual(b.read(0, BASE + 0x1C, 2) & 0x30, 0x30)          # present + inserted
        self.cmd(0)
        self.assertEqual(self.cmd(8, 0x1AA), 0x1AA)
        self.cmd(55)
        self.assertEqual(self.cmd(0x40 | 41, 0x40FF8000), 0xC0FF8000)     # ACMD41: ready, SDHC
        self.cmd(2)
        self.assertEqual(self.cmd(3) >> 16, SdCard.RCA)
        self.assertEqual(b.read(0, BASE + 0x1C, 2) & 1, 1)                # response end

    def test_single_block_read_by_cpu(self):
        b = self.bus
        b.write(0, BASE + 0x26, 2, 512)
        self.cmd(17, 1)                                                    # block 1
        self.assertTrue(b.read(0, BASE + 0x1E, 2) & 0x0100)               # BRE
        words = [b.read(0, BASE + 0x30, 4) for _ in range(128)]
        data = b"".join(w.to_bytes(4, "little") for w in words)
        self.assertEqual(data, bytes(self.img[512:1024]))
        self.assertTrue(b.read(0, BASE + 0x1C, 2) & 0x0004)               # access end

    def test_flags_clear_by_writing_zero(self):
        b = self.bus
        self.cmd(13)
        self.assertTrue(b.read(0, BASE + 0x1C, 2) & 1)
        b.write(0, BASE + 0x1C, 2, 0xFFFE)
        self.assertFalse(b.read(0, BASE + 0x1C, 2) & 1)
        self.assertEqual(b.read(0, BASE + 0x1C, 2) & 0x30, 0x30)          # card bits unchanged


if __name__ == "__main__":
    unittest.main()
