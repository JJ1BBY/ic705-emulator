"""Which radio a main flash image is for, from its shape alone.

Both radios keep their program as an LZSS stream at offset 0x10000 of the 16 MiB main flash
image (the same LZSS: tools/rza1h/program_image.py), with a different header in front of it:

  * IC-705:  two little-endian words, the stream's stored length (a multiple of 4) and the
             program's size; the stream starts at 0x10008.
  * IC-7300: one word, the program's size; the stream starts at 0x10004.

A program starts with the ARM exception vector table: eight instructions that each load the PC
(`LDR PC, [PC, #imm]`, 0xE59FF000 | imm, or a branch `B`, 0xEA000000 | offset; ARM Architecture
Reference Manual). Decoded with the right header, the first 32 bytes are such a table; with the
wrong one they are not (checked with the IC-705 1.40 J and 1.41 E and the IC-7300 1.43 images).
Nothing of the firmware is kept here: only the two header shapes and the architecture's encodings.
"""

from __future__ import annotations

import struct

FLASH_SIZE = 0x01000000
PROGRAM_OFFSET = 0x10000
RADIOS = ("ic705", "ic7300")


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


def _layouts(flash: bytes):
    """(radio, stream start) for each header shape the words at PROGRAM_OFFSET can be."""
    w0, w1 = struct.unpack_from("<II", flash, PROGRAM_OFFSET)
    if w0 % 4 == 0 and 0 < w0 < FLASH_SIZE and 0 < w1 <= 18 * w0:
        yield "ic705", PROGRAM_OFFSET + 8
    if 0 < w0 <= 0x00A00000:
        yield "ic7300", PROGRAM_OFFSET + 4


def radio_of(flash: bytes) -> str | None:
    """'ic705' or 'ic7300' when exactly one header shape decodes to a vector table, else None."""
    if len(flash) != FLASH_SIZE:
        return None
    found = [radio for radio, start in _layouts(flash)
             if _vector_table(_lzss_prefix(flash[start:start + 256], 32))]
    return found[0] if len(found) == 1 else None
