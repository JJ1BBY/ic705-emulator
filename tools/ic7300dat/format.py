"""IC-7300 firmware DAT container format (clean-room analysis).

Derived from reading an IC-7300 DAT byte by byte; no other project's code or notes.
Unlike the IC-705 DAT there is no obfuscation: every region is stored as is, and
nothing here removes or applies any obfuscation.

Layout (all integers little-endian):

    0x00  header, 0x2C bytes
            0x00  u32  identification value (not checked here)
            0x04  12   version text
            0x10  u32  main length
            0x14  u32  part 1 stored length    0x18  u32  part 1 unpacked length
            0x1C  u32  part 2 stored length    0x20  u32  part 2 unpacked length
            0x24  u32  part 3 stored length    0x28  u32  part 3 unpacked length
    0x2C  main (written to the start of the SPI flash, side A)
          MD5 of main as stored (16 bytes)
          part 1 (LZSS), its MD5
          part 2 (LZSS), its MD5
          part 3 (LZSS), its MD5
          tail, 2 bytes

The file is accepted only when these lengths add up to the file size exactly and
the four MD5s match: the identification value is not compared with a constant,
so no value of the firmware is kept here.

Inside main, the program is at main + 0x10000: a u32 (unpacked length), then the
LZSS stream (tools/ic7300dat/lzss.py). The second stage loader unpacks it to
0x20005000.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from . import lzss

HEADER_SIZE = 0x2C
MD5_SIZE = 16
TAIL_SIZE = 2
PARTS = ("part1", "part2", "part3")
_PART_FIELDS = {"part1": (0x14, 0x18), "part2": (0x1C, 0x20), "part3": (0x24, 0x28)}

PROGRAM_OFFSET = 0x10000          # inside main
PROGRAM_LOAD = 0x20005000         # where the second stage loader unpacks it
FLASH_SIZE = 0x01000000           # the CPU's 16 MiB window at 0x18000000 (3-byte addressing)
SIDE_B_MARK = 0x7F0000            # 16 bytes; left 0xFF here, so the loaders use side A
VERSION_MARK = 0x4F00             # 16-character version mark inside main (printed only)


class DatFormatError(ValueError):
    pass


def u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def md5(data: bytes) -> bytes:
    return hashlib.md5(data).digest()


@dataclass
class Dat:
    header: bytes
    main: bytes
    parts: dict            # name -> stored bytes (LZSS)
    unpacked: dict         # name -> unpacked length from the header
    tail: bytes

    @property
    def version(self) -> str:
        return self.header[4:16].decode("ascii", "replace")

    def part_image(self, name: str) -> bytes:
        data, used = lzss.decode(self.parts[name], self.unpacked[name])
        if len(data) != self.unpacked[name]:
            raise DatFormatError(f"{name}: LZSS stream ends early ({len(data)} of {self.unpacked[name]} bytes)")
        if used != len(self.parts[name]):
            raise DatFormatError(f"{name}: {len(self.parts[name]) - used} bytes left after the LZSS stream")
        return data

    def program(self) -> bytes:
        return program_extract(self.main)


def program_extract(main: bytes) -> bytes:
    """The unpacked program (what the loader writes at 0x20005000)."""
    if len(main) < PROGRAM_OFFSET + 4:
        raise DatFormatError("main is too short to hold the program")
    n = u32(main, PROGRAM_OFFSET)
    if n == 0 or n > 0x00A00000:
        raise DatFormatError(f"program length {n:#x} at main+0x10000 is not plausible")
    data, _ = lzss.decode(main[PROGRAM_OFFSET + 4:], n)
    if len(data) != n:
        raise DatFormatError(f"program LZSS stream ends early ({len(data)} of {n} bytes)")
    return data


def _layout(buf: bytes) -> list[tuple[str, int, int]]:
    """(name, offset, length) of every region, from the header lengths."""
    if len(buf) < HEADER_SIZE:
        raise DatFormatError("file is shorter than the header")
    regions = [("header", 0, HEADER_SIZE)]
    p = HEADER_SIZE
    sizes = [("main", u32(buf, 0x10))] + [(n, u32(buf, _PART_FIELDS[n][0])) for n in PARTS]
    for name, n in sizes:
        regions.append((name, p, n))
        p += n
        regions.append((name + ".md5", p, MD5_SIZE))
        p += MD5_SIZE
    regions.append(("tail", p, TAIL_SIZE))
    p += TAIL_SIZE
    if p != len(buf):
        raise DatFormatError(f"header lengths give {p:#x} bytes, the file has {len(buf):#x}")
    return regions


def check(buf: bytes, deep: bool = False) -> list[str]:
    """Problems found (empty: the file is a well-formed IC-7300 DAT). deep: also unpack
    the program and the three parts."""
    try:
        regions = {name: (off, n) for name, off, n in _layout(buf)}
    except DatFormatError as e:
        return [str(e)]
    problems = []
    for name in ("main", *PARTS):
        off, n = regions[name]
        moff, _ = regions[name + ".md5"]
        if md5(buf[off:off + n]) != buf[moff:moff + MD5_SIZE]:
            problems.append(f"{name}: MD5 does not match")
    if deep and not problems:
        dat = parse(buf)
        for name in PARTS:
            try:
                dat.part_image(name)
            except (DatFormatError, IndexError) as e:
                problems.append(str(e))
        try:
            dat.program()
        except (DatFormatError, IndexError) as e:
            problems.append(str(e))
    return problems


def parse(buf: bytes) -> Dat:
    problems = check(buf)
    if problems:
        raise DatFormatError("; ".join(problems))
    r = {name: (off, n) for name, off, n in _layout(buf)}
    get = lambda name: buf[r[name][0]:r[name][0] + r[name][1]]
    return Dat(header=get("header"), main=get("main"),
               parts={n: get(n) for n in PARTS},
               unpacked={n: u32(buf, _PART_FIELDS[n][1]) for n in PARTS},
               tail=get("tail"))


SIDE_B_BASE = 0x400000           # side B holds main from 0x10000 on (the program, fonts, data)
SIDE_B_FROM = 0x10000            # main[SIDE_B_FROM:] goes to SIDE_B_BASE (the update, 0x20025DE0)
MARK_SIZE = 16


def main_flash_image(dat: Dat, sides: str = "a", active: str = "a") -> bytes:
    """The 16 MiB SPI flash as the CPU sees it at 0x18000000. main always goes to 0 (the loaders and side A). sides "ab"
    also puts side B: main from 0x10000 on at 0x400000, as the program's own update writes it.
    active "b" writes the side mark at 0x7F0000 = the 16-byte version mark of main (at 0x4F00), so the
    loaders and the program use side B; active "a" leaves the mark 0xFF. Everything else is 0xFF."""
    if sides not in ("a", "ab") or active not in ("a", "b"):
        raise DatFormatError("sides must be 'a' or 'ab', active 'a' or 'b'")
    if active == "b" and "b" not in sides:
        raise DatFormatError("side B is active but not written")
    if len(dat.main) > SIDE_B_BASE or SIDE_B_BASE + len(dat.main) - SIDE_B_FROM > SIDE_B_MARK:
        raise DatFormatError("main does not fit in a side")
    img = bytearray(b"\xff" * FLASH_SIZE)
    img[:len(dat.main)] = dat.main
    if "b" in sides:
        part = dat.main[SIDE_B_FROM:]
        img[SIDE_B_BASE:SIDE_B_BASE + len(part)] = part
    if active == "b":
        img[SIDE_B_MARK:SIDE_B_MARK + MARK_SIZE] = dat.main[VERSION_MARK:VERSION_MARK + MARK_SIZE]
    return bytes(img)


# ---- the one combining step: the user's DAT with another program ----

PROGRAM_AREA_END = 0x210000      # inside main: the fonts begin here; the program's stream ends before


def with_program(buf: bytes, program: bytes, main_md5: str | None = None) -> bytes:
    """The user's DAT with `program` (the unpacked image the loader writes at 0x20005000, the same
    length as the stock one) in place of the stock program: packed with the same LZSS, put at
    main + 0x10000 where the stock stream was (the rest of the area 0xFF, as it was), main's MD5
    made again. Everything else (header, parts, tail) is the user's file as it is. main_md5: the
    stock main's MD5 the caller expects (a firmware profile's); another file is refused. This is
    the only place that combines: a tool that makes a DAT for a radio calls it, and the emulator
    runs the flash image made from that DAT (main_flash_image), so both have the same bytes. It
    changes the program only: the transmit settings and checks stay the firmware's own."""
    dat = parse(buf)
    if main_md5 is not None and md5(dat.main).hex() != main_md5.lower():
        raise DatFormatError(f"this DAT's main (MD5 {md5(dat.main).hex()}) is not the firmware {main_md5} "
                             "the profile was made for")
    stock = dat.program()
    if len(program) != len(stock):
        raise DatFormatError(f"the program is {len(program)} bytes, the stock one {len(stock)}")
    end = min(PROGRAM_AREA_END, len(dat.main))
    n_old = _stream_end(dat.main)
    if any(b != 0xFF for b in dat.main[n_old:end]):
        raise DatFormatError("main after the program's stream is not empty (0xFF) up to the fonts")
    stream = struct.pack("<I", len(program)) + lzss.encode(program)
    if PROGRAM_OFFSET + len(stream) > end:
        raise DatFormatError(f"the packed program ({len(stream)} bytes) does not fit before the fonts")
    back, _ = lzss.decode(stream[4:], len(program))
    if back != program:
        raise DatFormatError("the packed program does not unpack to itself")
    main = bytearray(dat.main)
    main[PROGRAM_OFFSET:end] = stream + b"\xff" * (end - PROGRAM_OFFSET - len(stream))
    r = {name: (off, n) for name, off, n in _layout(buf)}
    off, n = r["main"]
    moff, _ = r["main.md5"]
    out = bytearray(buf)
    out[off:off + n] = main
    out[moff:moff + MD5_SIZE] = md5(bytes(main))
    if check(bytes(out)):
        raise DatFormatError(f"the combined DAT fails the check: {check(bytes(out))}")
    return bytes(out)


def _stream_end(main: bytes) -> int:
    """Where the stock program's LZSS stream ends inside main."""
    n = u32(main, PROGRAM_OFFSET)
    _, used = lzss.decode(main[PROGRAM_OFFSET + 4:], n)
    return PROGRAM_OFFSET + 4 + used

RADIO = "ic7300"


def emulator_images(data: bytes) -> tuple[bytes, dict]:
    """The flash image the emulator runs, and the other images only the DAT holds, by Spec.needs name
    (emu_unicorn/radio.py). Joined to the emulator here so emu_unicorn/gui_firmware.py needs no per-radio case."""
    dat = parse(data)
    return main_flash_image(dat), {}
