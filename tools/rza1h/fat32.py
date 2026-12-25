"""A small FAT32 writer/reader for SD card images used by the emulator.

General FAT32 layout (public knowledge of the format; no vendor code):
MBR with one partition (type 0x0C, FAT32 LBA) starting at sector 8192, a
boot sector with the BIOS parameter block, an FS information sector,
two FATs, and the data area from cluster 2. Directories use 8.3 names
only (upper case), which is what the IC-705's folder names need.

    img = bytearray(64 * 1024 * 1024)
    fs = Fat32.format(img)
    fs.write_file("IC-705/Setting/README.TXT", b"hello")
    fs.read_file("IC-705/Setting/README.TXT")
    fs.listdir("IC-705")
"""

from __future__ import annotations

import struct
from itertools import chain

SECTOR = 512
PART_START = 8192                       # 4 MiB alignment, as SD cards are formatted
EOC = 0x0FFFFFFF


def _name83(name: str) -> bytes:
    base, _, ext = name.upper().partition(".")
    if not base or len(base) > 8 or len(ext) > 3:
        raise ValueError(f"{name!r} is not an 8.3 name")
    return base.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")


class Fat32:
    def __init__(self, img, part_lba: int):
        self.img = img
        self.part = part_lba * SECTOR
        bs = bytes(img[self.part:self.part + SECTOR])
        self.bps, self.spc = struct.unpack_from("<HB", bs, 11)
        self.reserved, self.nfats = struct.unpack_from("<HB", bs, 14)
        self.fatsz = struct.unpack_from("<I", bs, 36)[0]
        self.root = struct.unpack_from("<I", bs, 44)[0]
        self.total = struct.unpack_from("<I", bs, 32)[0]
        self.fat0 = self.part + self.reserved * SECTOR
        self.data = self.fat0 + self.nfats * self.fatsz * SECTOR
        self.csize = self.spc * SECTOR
        self.nclusters = (self.total - self.reserved - self.nfats * self.fatsz) // self.spc

    # ---- creation ---------------------------------------------------------------------
    @classmethod
    def format(cls, img, label: str = "IC705EMU") -> "Fat32":
        sectors = len(img) // SECTOR - PART_START
        spc = 8 if sectors < 16 * 1024 * 1024 // SECTOR * 1024 else 64       # 4 KiB / 32 KiB clusters
        reserved, nfats = 32, 2
        clusters = sectors // spc
        fatsz = (clusters * 4 + SECTOR - 1) // SECTOR + 1
        img[0:SECTOR * 2] = bytes(SECTOR * 2)
        mbr = bytearray(SECTOR)
        end_lba = PART_START + sectors - 1
        mbr[446:462] = bytes([0x00, 0xFE, 0xFF, 0xFF, 0x0C, 0xFE, 0xFF, 0xFF]) + struct.pack("<II", PART_START, sectors)
        mbr[510:512] = b"\x55\xAA"
        img[0:SECTOR] = mbr
        bs = bytearray(SECTOR)
        bs[0:3] = b"\xEB\x58\x90"
        bs[3:11] = b"MSWIN4.1"
        struct.pack_into("<HBHBHHBHHHII", bs, 11, SECTOR, spc, reserved, nfats, 0, 0, 0xF8, 0, 63, 255,
                         PART_START, sectors)
        struct.pack_into("<IHHIHH", bs, 36, fatsz, 0, 0, 2, 1, 6)
        bs[64] = 0x80
        bs[66] = 0x29
        struct.pack_into("<I", bs, 67, 0x12345678)
        bs[71:82] = label.upper().ljust(11)[:11].encode("ascii")
        bs[82:90] = b"FAT32   "
        bs[510:512] = b"\x55\xAA"
        p = PART_START * SECTOR
        img[p:p + SECTOR] = bs
        img[p + 6 * SECTOR:p + 7 * SECTOR] = bs                          # backup boot sector
        fsinfo = bytearray(SECTOR)
        struct.pack_into("<I", fsinfo, 0, 0x41615252)
        struct.pack_into("<III", fsinfo, 484, 0x61417272, 0xFFFFFFFF, 3)
        fsinfo[510:512] = b"\x55\xAA"
        img[p + SECTOR:p + 2 * SECTOR] = fsinfo
        fat_bytes = fatsz * SECTOR
        for i in range(nfats):
            start = p + (reserved + i * fatsz) * SECTOR
            img[start:start + fat_bytes] = bytes(fat_bytes)
        fs = cls(img, PART_START)
        fs._set_fat(0, 0x0FFFFFF8)
        fs._set_fat(1, EOC)
        fs._set_fat(2, EOC)                                             # root directory
        fs._zero_cluster(2)
        return fs

    @classmethod
    def open(cls, img) -> "Fat32":
        lba = struct.unpack_from("<I", bytes(img[454:458]))[0]
        return cls(img, lba)

    # ---- FAT -----------------------------------------------------------------------------
    def _fat(self, c: int) -> int:
        return struct.unpack_from("<I", bytes(self.img[self.fat0 + 4 * c:self.fat0 + 4 * c + 4]))[0] & 0x0FFFFFFF

    def _set_fat(self, c: int, v: int) -> None:
        for i in range(self.nfats):
            o = self.fat0 + i * self.fatsz * SECTOR + 4 * c
            self.img[o:o + 4] = struct.pack("<I", v)

    def _alloc(self) -> int:
        start = getattr(self, "_free_hint", 3)                 # where the last search ended (speed only)
        for c in chain(range(start, self.nclusters + 2), range(3, start)):
            if self._fat(c) == 0:
                self._set_fat(c, EOC)
                self._zero_cluster(c)
                self._free_hint = c + 1
                return c
        raise OSError("card full")

    def _free_chain(self, c: int) -> None:
        for x in self._chain(c):
            self._set_fat(x, 0)
        self._free_hint = 3

    def _zero_cluster(self, c: int) -> None:
        o = self._coff(c)
        self.img[o:o + self.csize] = bytes(self.csize)

    def _coff(self, c: int) -> int:
        return self.data + (c - 2) * self.csize

    def _chain(self, c: int) -> list[int]:
        out = []
        while 2 <= c < 0x0FFFFFF8 and len(out) < self.nclusters:
            out.append(c)
            c = self._fat(c)
        return out

    # ---- directories ------------------------------------------------------------------------
    def _entries(self, cluster: int):
        for c in self._chain(cluster):
            o = self._coff(c)
            for i in range(0, self.csize, 32):
                yield o + i, bytes(self.img[o + i:o + i + 32])

    def _find(self, cluster: int, name: str):
        """The entry (offset, bytes) called `name`: its 8.3 name, or its long name (any case)."""
        try:
            n = _name83(name)
        except (ValueError, UnicodeEncodeError):
            n = None
        parts: list[bytes] = []
        for off, e in self._entries(cluster):
            if e[0] == 0:
                return None
            if e[0] == 0xE5:
                parts = []
                continue
            if e[11] == 0x0F:                                  # a piece of a long name (last piece first)
                parts.insert(0, e[1:11] + e[14:26] + e[28:32])
                continue
            long = b"".join(parts).decode("utf-16-le", "replace").split("\x00")[0] if parts else None
            parts = []
            if (n is not None and e[:11] == n) or (long is not None and long.casefold() == name.casefold()):
                return off, e
        return None

    def _new_entries(self, cluster: int, count: int) -> list[int]:
        """Offsets of `count` free entries in a row (a long name's pieces and its 8.3 entry)."""
        run: list[int] = []
        for off, e in self._entries(cluster):
            run = run + [off] if e[0] in (0, 0xE5) else []
            if len(run) == count:
                return run
        while True:                                            # extend the directory
            last = self._chain(cluster)[-1]
            c = self._alloc()
            self._set_fat(last, c)
            run += [self._coff(c) + i for i in range(0, self.csize, 32)]
            if len(run) >= count:
                return run[:count]

    def _alias(self, cluster: int, name: str) -> bytes:
        """An unused 8.3 name (BASE~N.EXT) for a long name."""
        base, _, ext = name.rpartition(".") if "." in name else (name, "", "")
        ok = lambda t: "".join(ch for ch in t.upper() if ch.isascii() and (ch.isalnum() or ch in "_-$"))
        base, ext = ok(base) or "FILE", ok(ext)[:3]
        used = {e[:11] for _, e in self._entries(cluster) if e[0] not in (0, 0xE5) and e[11] != 0x0F}
        for k in range(1, 1000):
            tail = f"~{k}"
            raw = (base[:8 - len(tail)] + tail).ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")
            if raw not in used:
                return raw
        raise OSError("no free 8.3 name")

    def _add(self, cluster: int, name: str, attr: int, first: int, size: int) -> None:
        """Write the directory entry of `name`: one entry for an upper-case 8.3 name, else the
        long name's pieces followed by an 8.3 entry (the name in upper case if it fits 8.3, else
        a made-up BASE~N.EXT)."""
        try:
            raw = _name83(name)
            plain = name == name.upper()
        except (ValueError, UnicodeEncodeError):
            raw, plain = None, False
        if plain:
            off = self._new_entries(cluster, 1)[0]
            self.img[off:off + 32] = self._dirent(name, attr, first, size)
            return
        if raw is None:                                        # does not fit 8.3: a made-up short name
            raw = self._alias(cluster, name)                   # (else its own, in upper case, as Windows does)
        u = name.encode("utf-16-le")
        if len(u) > 255 * 2:
            raise ValueError("name too long")
        if len(u) % 26:
            u += b"\x00\x00"
            u += bytes([0xFF]) * (-len(u) % 26)
        n = len(u) // 26
        csum = 0
        for ch in raw:
            csum = ((csum >> 1) | (csum << 7 & 0x80)) + ch & 0xFF
        offs = self._new_entries(cluster, n + 1)
        for i in range(n):                                     # last piece first
            k = n - i
            piece = u[26 * (k - 1):26 * k]
            e = bytearray(32)
            e[0] = k | (0x40 if i == 0 else 0)
            e[1:11], e[11], e[13], e[14:26], e[28:32] = piece[:10], 0x0F, csum, piece[10:22], piece[22:26]
            self.img[offs[i]:offs[i] + 32] = e
        self.img[offs[n]:offs[n] + 32] = self._dirent(name, attr, first, size, raw=raw)

    def _new_entry(self, cluster: int) -> int:
        for off, e in self._entries(cluster):
            if e[0] in (0, 0xE5):
                return off
        last = self._chain(cluster)[-1]
        c = self._alloc()
        self._set_fat(last, c)
        return self._coff(c)

    def _dir_cluster(self, path: str, create: bool) -> int:
        c = self.root
        for part in [p for p in path.replace("\\", "/").split("/") if p]:
            hit = self._find(c, part)
            if hit is None:
                if not create:
                    raise FileNotFoundError(path)
                nc = self._alloc()
                self._add(c, part, 0x10, nc, 0)
                base = self._coff(nc)
                self.img[base:base + 32] = self._dirent(".", 0x10, nc, 0, raw=b".          ")
                self.img[base + 32:base + 64] = self._dirent("..", 0x10, 0 if c == self.root else c, 0,
                                                              raw=b"..         ")
                c = nc
            else:
                e = hit[1]
                if not e[11] & 0x10:
                    raise NotADirectoryError(part)
                c = struct.unpack_from("<H", e, 20)[0] << 16 | struct.unpack_from("<H", e, 26)[0]
        return c

    @staticmethod
    def _dirent(name: str, attr: int, cluster: int, size: int, raw: bytes | None = None) -> bytes:
        e = bytearray(32)
        e[0:11] = raw if raw is not None else _name83(name)
        e[11] = attr
        struct.pack_into("<HH", e, 14, 0x6000, 0x5B7B)        # 12:00, 2025-11-27 (fixed)
        struct.pack_into("<HHH", e, 16, 0x5B7B, 0x5B7B, cluster >> 16)
        struct.pack_into("<HHHI", e, 22, 0x6000, 0x5B7B, cluster & 0xFFFF, size)
        return bytes(e)

    # ---- files ------------------------------------------------------------------------------
    def mkdir(self, path: str) -> None:
        self._dir_cluster(path, True)

    def write_file(self, path: str, data: bytes, overwrite: bool = False) -> None:
        d, _, name = path.replace("\\", "/").rpartition("/")
        dc = self._dir_cluster(d, True)
        hit = self._find(dc, name)
        if hit:
            if not overwrite:
                raise FileExistsError(path)
            if hit[1][11] & 0x10:
                raise IsADirectoryError(path)
            self.remove(path)
        first = prev = 0
        for i in range(0, len(data), self.csize):
            c = self._alloc()
            o = self._coff(c)
            chunk = data[i:i + self.csize]
            self.img[o:o + len(chunk)] = chunk
            if prev:
                self._set_fat(prev, c)
            else:
                first = c
            prev = c
        self._add(dc, name, 0x20, first, len(data))

    def listdir(self, path: str = "") -> list[tuple[str, bool, int]]:
        out = []
        for off, e in self._entries(self._dir_cluster(path, False)):
            if e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] == 0x0F or e[11] & 0x08 or e[:2] in (b". ", b".."):
                continue
            base, ext = e[:8].decode("ascii", "replace").rstrip(), e[8:11].decode("ascii", "replace").rstrip()
            out.append((base + ("." + ext if ext else ""), bool(e[11] & 0x10), struct.unpack_from("<I", e, 28)[0]))
        return out

    def _walk_dir(self, cluster: int):
        """(offsets of the entry's pieces, entry, name) of a directory's files and folders. The
        name is the long name when there is one, else the 8.3 name (lower case where the entry's
        case flags say so, as Windows shows it)."""
        offs: list[int] = []
        parts: list[bytes] = []
        for off, e in self._entries(cluster):
            if e[0] == 0:
                return
            if e[0] == 0xE5:
                offs, parts = [], []
                continue
            if e[11] == 0x0F:
                offs.append(off)
                parts.insert(0, e[1:11] + e[14:26] + e[28:32])
                continue
            if e[11] & 0x08 or e[:2] in (b". ", b".."):
                offs, parts = [], []
                continue
            if parts:
                name = b"".join(parts).decode("utf-16-le", "replace").split("\x00")[0]
            else:
                base = e[:8].decode("cp932", "replace").rstrip()
                ext = e[8:11].decode("cp932", "replace").rstrip()
                if e[12] & 0x08:
                    base = base.lower()
                if e[12] & 0x10:
                    ext = ext.lower()
                name = base + ("." + ext if ext else "")
            yield offs + [off], e, name
            offs, parts = [], []

    @staticmethod
    def _first(e: bytes) -> int:
        return struct.unpack_from("<H", e, 20)[0] << 16 | struct.unpack_from("<H", e, 26)[0]

    def names(self, path: str = "") -> list[tuple[str, bool, int]]:
        """Like listdir, with the names a PC shows (long names)."""
        return [(name, bool(e[11] & 0x10), struct.unpack_from("<I", e, 28)[0])
                for _, e, name in self._walk_dir(self._dir_cluster(path, False))]

    def remove(self, path: str) -> None:
        """Delete a file, or a folder with everything in it."""
        d, _, name = path.replace("\\", "/").rstrip("/").rpartition("/")
        dc = self._dir_cluster(d, False)
        for offs, e, n in self._walk_dir(dc):
            short = (e[:8].decode("cp932", "replace").rstrip() + "."
                     + e[8:11].decode("cp932", "replace").rstrip()).rstrip(".")
            if n.casefold() != name.casefold() and short.casefold() != name.casefold():
                continue
            if e[11] & 0x10:
                for sub, _, _ in self.names(path):
                    self.remove(path.rstrip("/\\") + "/" + sub)
            if self._first(e):
                self._free_chain(self._first(e))
            for off in offs:
                self.img[off] = 0xE5
            return
        raise FileNotFoundError(path)

    def read_file(self, path: str) -> bytes:
        d, _, name = path.replace("\\", "/").rpartition("/")
        hit = self._find(self._dir_cluster(d, False), name)
        if hit is None:
            raise FileNotFoundError(path)
        e = hit[1]
        c = struct.unpack_from("<H", e, 20)[0] << 16 | struct.unpack_from("<H", e, 26)[0]
        size = struct.unpack_from("<I", e, 28)[0]
        data = b"".join(bytes(self.img[self._coff(x):self._coff(x) + self.csize]) for x in self._chain(c))
        return data[:size]


# ---- whole folders between the PC and the card ---------------------------------------------------
def copy_in(fs: Fat32, host, card_dir: str = "", overwrite: bool = True) -> tuple[int, int]:
    """Copy a PC file, or a folder with everything in it, into the card folder `card_dir`
    (a folder keeps its own name: copy_in(fs, "card/IC-705") makes IC-705 on the card).
    Returns (files written, files left alone because they were there)."""
    from pathlib import Path
    host = Path(host)
    target = (card_dir.strip("/\\") + "/" + host.name).strip("/")
    if host.is_file():
        try:
            fs.write_file(target, host.read_bytes(), overwrite=overwrite)
            return 1, 0
        except FileExistsError:
            return 0, 1
    fs.mkdir(target)
    done = kept = 0
    for p in sorted(host.iterdir()):
        a, b = copy_in(fs, p, target, overwrite)
        done, kept = done + a, kept + b
    return done, kept


def copy_out(fs: Fat32, card_path: str, host_dir) -> int:
    """Copy a card file, or a folder with everything in it, into the PC folder `host_dir`
    ("" = the whole card). Returns the number of files written."""
    from pathlib import Path
    host_dir = Path(host_dir)
    card_path = card_path.replace("\\", "/").strip("/")
    if card_path:
        d, _, name = card_path.rpartition("/")
        hit = next((x for x in fs.names(d) if x[0].casefold() == name.casefold()), None)
        if hit is None:
            raise FileNotFoundError(card_path)
        if not hit[1]:
            host_dir.mkdir(parents=True, exist_ok=True)
            (host_dir / hit[0]).write_bytes(fs.read_file(card_path))
            return 1
        host_dir = host_dir / hit[0]
    host_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for name, is_dir, _ in fs.names(card_path):
        if not name or name in (".", "..") or any(ch in name for ch in '/\\:*?"<>|'):
            continue                                           # not a name this PC can hold
        sub = (card_path + "/" + name).strip("/")
        if is_dir:
            n += copy_out(fs, sub, host_dir)
        else:
            (host_dir / name).write_bytes(fs.read_file(sub))
            n += 1
    return n


def main(argv=None) -> int:
    """python -m tools.rza1h.fat32 IMAGE ls [CARD_PATH] | put PC_PATH [CARD_DIR] | get CARD_PATH PC_DIR
    | rm CARD_PATH      (CARD_PATH "" or / = the whole card; use it only while no emulator has the card)"""
    import argparse
    from .sdhi import open_image
    ap = argparse.ArgumentParser(description="Files in an SD card image of the emulator (FAT32).")
    ap.add_argument("image")
    ap.add_argument("cmd", choices=["ls", "put", "get", "rm"])
    ap.add_argument("args", nargs="*")
    a = ap.parse_args(argv)
    import os
    new = not os.path.exists(a.image)
    if new and a.cmd != "put":
        ap.error(f"{a.image} does not exist")
    img = open_image(a.image, 4 * 1024 ** 3)
    fs = Fat32.format(img) if new else Fat32.open(img)
    try:
        if a.cmd == "ls":
            def show(path, depth):
                for name, is_dir, size in fs.names(path):
                    print("  " * depth + (name + "/" if is_dir else f"{name}  {size}"))
                    if is_dir:
                        show((path + "/" + name).strip("/"), depth + 1)
            show((a.args[0] if a.args else "").strip("/"), 0)
        elif a.cmd == "put":
            done, kept = copy_in(fs, a.args[0], a.args[1] if len(a.args) > 1 else "")
            print(f"{done} files written")
        elif a.cmd == "get":
            print(f"{copy_out(fs, a.args[0], a.args[1])} files written")
        else:
            fs.remove(a.args[0])
    finally:
        img.flush()
        img.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
