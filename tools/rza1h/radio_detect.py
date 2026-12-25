"""Which radio a main flash image is for, from its shape alone.

The radios keep their program as an LZSS stream in the 16 MiB main flash image (the same LZSS), and
two things about the image tell them apart:

  1. The program's block. IC-7300: one little-endian word, the program's size, then the stream.
     IC-705 and IC-9700: two words, the stream's stored length (a multiple of 4) and the program's size,
     then the stream; right behind it the IC-9700 has another such block, the IC-705 nothing (0xFF).
     Decoded with the right header, the program starts with the ARM exception vector table: eight
     instructions that each load the PC (`LDR PC, [PC, #imm]`, 0xE59FF000 | imm, or a branch `B`,
     0xEA000000 | offset; ARM Architecture Reference Manual).
  2. Where the fonts are: a word (the length) and then a TrueType file's first four bytes.

A radio is named only when both say the same. Where a radio has two sides (IC-7300, IC-9700), either
side will do. Nothing of the firmware is kept here: only lengths' places, the font format's and the
architecture's encodings. A new radio is one more row of SHAPES.
"""

from __future__ import annotations

import struct
from typing import NamedTuple

FLASH_SIZE = 0x01000000
PROGRAM_OFFSET = 0x10000           # side A's program
TRUETYPE = b"\x00\x01\x00\x00"     # the first four bytes of a TrueType file
EMPTY = 0xFFFFFFFF                 # a word of erased flash


class Shape(NamedTuple):
    words: int                     # words in front of the program's stream: (size) or (stored length, size)
    second_block: bool             # another block right behind the program's (two words only)
    sides: tuple[int, ...]         # where the program's block can be: side A, side B
    fonts: tuple[int, ...]         # the fonts, from the start of the program's block


SHAPES = {"ic705": Shape(2, False, (PROGRAM_OFFSET,), (0xBF0000,)),
          "ic7300": Shape(1, False, (PROGRAM_OFFSET, 0x400000), (0x200000, 0x230000)),
          "ic9700": Shape(2, True, (PROGRAM_OFFSET, 0x800000), (0x3F0000, 0x7E0000))}
RADIOS = tuple(SHAPES)


def _lzss_prefix(src: bytes, n: int) -> bytes:
    """The first n bytes the LZSS stream decodes to (fewer if the stream ends first)."""
    ring, r, out, i = bytearray(4096), 4096 - 18, bytearray(), 0
    while len(out) < n and i < len(src):
        flags = src[i]
        i += 1
        for bit in range(8):
            if len(out) >= n or i >= len(src):
                break
            if flags >> bit & 1:
                ch = src[i]
                i += 1
                out.append(ch)
                ring[r] = ch
                r = (r + 1) & 4095
            else:
                if i + 1 >= len(src):
                    return bytes(out)
                lo, hi = src[i], src[i + 1]
                i += 2
                pos = lo | (hi & 0xF0) << 4
                for k in range((hi & 0x0F) + 3):
                    ch = ring[(pos + k) & 4095]
                    out.append(ch)
                    ring[r] = ch
                    r = (r + 1) & 4095
    return bytes(out[:n])


def _vector_table(code: bytes) -> bool:
    if len(code) < 32:
        return False
    for w in struct.unpack("<8I", code[:32]):
        if (w & 0xFFFFF000) != 0xE59FF000 and (w & 0xFF000000) != 0xEA000000:
            return False
    return True


def _block(flash: bytes, at: int) -> int | None:
    """The end of a (stored length, size) block, or None when the two words cannot be one."""
    if at + 8 > len(flash):
        return None
    stored, size = struct.unpack_from("<II", flash, at)
    end = at + 8 + stored
    return end if stored and stored % 4 == 0 and end <= len(flash) and 0 < size <= 18 * stored else None


def _program_fits(flash: bytes, at: int, shape: Shape) -> bool:
    if shape.words == 2:
        end = _block(flash, at)
        if end is None:
            return False
        if shape.second_block:
            if _block(flash, end) is None:
                return False
        elif flash[end:end + 4] != EMPTY.to_bytes(4, "little"):
            return False
    elif not 0 < struct.unpack_from("<I", flash, at)[0] <= 0x00A00000:
        return False
    start = at + 4 * shape.words
    return _vector_table(_lzss_prefix(flash[start:start + 256], 32))


def _fonts_fit(flash: bytes, at: int, shape: Shape) -> bool:
    for f in shape.fonts:
        n = struct.unpack_from("<I", flash, at + f)[0]
        if flash[at + f + 4:at + f + 8] != TRUETYPE or not 0 < n <= len(flash) - at - f - 4:
            return False
    return True


def radio_of(flash: bytes) -> str | None:
    """The radio ('ic705', 'ic7300', 'ic9700') when exactly one shape fits, else None."""
    if len(flash) != FLASH_SIZE:
        return None
    found = [radio for radio, shape in SHAPES.items()
             if any(_program_fits(flash, at, shape) and _fonts_fit(flash, at, shape) for at in shape.sides)]
    return found[0] if len(found) == 1 else None
