"""The firmware's program inside the main flash image.

The main flash image (16 MiB, the CPU's view of the main SPI flash at 0x18000000) holds the program as
an LZSS stream at offset 0x10000: two little-endian words (the stream's stored length, rounded up to 4
bytes, and the program's size), then the stream. The firmware decompresses it into RAM at start-up;
the emulator does the same here when it needs the program's bytes before the firmware runs
(`emu_unicorn.run.format_eeprom`).

LZSS (as the firmware decodes it):
  * 4096-byte ring buffer, initially all 0x00, write position starts at 0xFEE
  * a flag byte precedes every 8 items; bits are read LSB first;
    1 = one literal byte, 0 = a 2-byte reference
  * reference bytes (lo, hi): position = lo | (hi & 0xF0) << 4,
    length = (hi & 0x0F) + 3   (3..18 bytes)
"""

from __future__ import annotations

import struct

PROGRAM_OFFSET = 0x10000
PROGRAM_LIMIT = 0x262000
N = 4096
F = 18
THRESHOLD = 2


def program_extract(flash: bytes) -> bytes:
    """Decompress the program stored at PROGRAM_OFFSET of the main flash image."""
    if len(flash) < PROGRAM_OFFSET + 8:
        raise ValueError("the image is too short to hold a program")
    stored, size = struct.unpack_from("<II", flash, PROGRAM_OFFSET)
    start = PROGRAM_OFFSET + 8
    if start + stored > PROGRAM_LIMIT:
        raise ValueError("the program stream runs past its region")
    if size > F * stored:
        raise ValueError(f"an LZSS stream of {stored} bytes cannot hold {size} bytes")
    data, used = _lzss_decode(flash[start:start + stored], size)
    if (used + 3) & ~3 != stored:
        raise ValueError(f"the program stream uses {used} bytes but its header says {stored}")
    return data


def _lzss_decode(src: bytes, out_len: int) -> tuple[bytes, int]:
    """Decode until `out_len` bytes are produced. Returns (data, bytes consumed)."""
    ring = bytearray(N)
    r = N - F
    out = bytearray()
    i = 0
    n = len(src)
    while len(out) < out_len and i < n:
        flags = src[i]
        i += 1
        for bit in range(8):
            if len(out) >= out_len or i >= n:
                break
            if flags >> bit & 1:
                ch = src[i]
                i += 1
                out.append(ch)
                ring[r] = ch
                r = (r + 1) & (N - 1)
            else:
                lo, hi = src[i], src[i + 1]
                i += 2
                pos = lo | (hi & 0xF0) << 4
                for k in range((hi & 0x0F) + THRESHOLD + 1):
                    ch = ring[(pos + k) & (N - 1)]
                    out.append(ch)
                    ring[r] = ch
                    r = (r + 1) & (N - 1)
    if len(out) != out_len:
        raise ValueError(f"LZSS stream ended early ({len(out)} of {out_len} bytes)")
    return bytes(out), i
