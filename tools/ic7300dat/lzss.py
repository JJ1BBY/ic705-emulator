"""LZSS as used in the IC-7300's update file and flash (the same LZSS the firmware's loader decodes).

  * 4096-byte ring buffer, initially all 0x00, write position starts at 0xFEE
  * a flag byte precedes every 8 items; bits are read LSB first;
    1 = one literal byte, 0 = a 2-byte reference
  * reference bytes (lo, hi): position = lo | (hi & 0xF0) << 4,
    length = (hi & 0x0F) + 3   (3..18 bytes)

The encoder is the classic binary-tree longest-match LZSS encoder (the well-known 1989
public-domain algorithm), written from the algorithm's description. In Python the IC-7300
program (about 3.7 MB) decodes in about a second and encodes in well under a minute.
"""

from __future__ import annotations

import importlib.util

N = 4096
F = 18
THRESHOLD = 2
NIL = N

# a copy of this repository may have the same LZSS in a compiled language (fast.py: decode, encode; the same bytes)
fast = None
if importlib.util.find_spec(__package__ + ".fast"):
    from . import fast


def decode(src: bytes, out_len: int) -> tuple[bytes, int]:
    """Decode until `out_len` bytes are produced. Returns (data, bytes consumed)."""
    if out_len > F * len(src):
        # a length field of a damaged file: no stream gives more than F bytes for
        # 2 of its own, so nothing is allocated for it
        raise ValueError(f"LZSS stream of {len(src)} bytes cannot hold {out_len} bytes")
    return fast.decode(src, out_len) if fast else decode_py(src, out_len)


def encode(data: bytes) -> bytes:
    return fast.encode(data) if fast else encode_py(data)


def decode_py(src: bytes, out_len: int) -> tuple[bytes, int]:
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


def encode_py(data: bytes) -> bytes:
    text = bytearray(N + F - 1)
    lson = [NIL] * (N + 1)
    rson = [NIL] * (N + 257)
    dad = [NIL] * (N + 1)
    match_position = 0
    match_length = 0

    def insert_node(r: int) -> None:
        nonlocal match_position, match_length
        cmp = 1
        p = N + 1 + text[r]
        rson[r] = lson[r] = NIL
        match_length = 0
        while True:
            if cmp >= 0:
                if rson[p] != NIL:
                    p = rson[p]
                else:
                    rson[p] = r
                    dad[r] = p
                    return
            else:
                if lson[p] != NIL:
                    p = lson[p]
                else:
                    lson[p] = r
                    dad[r] = p
                    return
            i = 1
            cmp = 0
            while i < F:
                cmp = text[r + i] - text[p + i]
                if cmp:
                    break
                i += 1
            if i > match_length:
                match_position = p
                match_length = i
                if i >= F:
                    break
        dad[r] = dad[p]
        lson[r] = lson[p]
        rson[r] = rson[p]
        dad[lson[p]] = r
        dad[rson[p]] = r
        if rson[dad[p]] == p:
            rson[dad[p]] = r
        else:
            lson[dad[p]] = r
        dad[p] = NIL

    def delete_node(p: int) -> None:
        if dad[p] == NIL:
            return
        if rson[p] == NIL:
            q = lson[p]
        elif lson[p] == NIL:
            q = rson[p]
        else:
            q = lson[p]
            if rson[q] != NIL:
                while rson[q] != NIL:
                    q = rson[q]
                rson[dad[q]] = lson[q]
                dad[lson[q]] = dad[q]
                lson[q] = lson[p]
                dad[lson[p]] = q
            rson[q] = rson[p]
            dad[rson[p]] = q
        dad[q] = dad[p]
        if rson[dad[p]] == p:
            rson[dad[p]] = q
        else:
            lson[dad[p]] = q
        dad[p] = NIL

    out = bytearray()
    code = bytearray([0])
    mask = 1
    s = 0
    r = N - F
    pos = 0
    length = 0
    while length < F and pos < len(data):
        text[r + length] = data[pos]
        length += 1
        pos += 1
    if length == 0:
        return b""
    for i in range(1, F + 1):
        insert_node(r - i)
    insert_node(r)
    while True:
        if match_length > length:
            match_length = length
        if match_length <= THRESHOLD:
            match_length = 1
            code[0] |= mask
            code.append(text[r])
        else:
            code.append(match_position & 0xFF)
            code.append((match_position >> 4 & 0xF0) | (match_length - (THRESHOLD + 1)))
        mask = mask << 1 & 0xFF
        if mask == 0:
            out += code
            code = bytearray([0])
            mask = 1
        last = match_length
        i = 0
        while i < last and pos < len(data):
            c = data[pos]
            pos += 1
            delete_node(s)
            text[s] = c
            if s < F - 1:
                text[s + N] = c
            s = (s + 1) & (N - 1)
            r = (r + 1) & (N - 1)
            insert_node(r)
            i += 1
        while i < last:
            i += 1
            delete_node(s)
            s = (s + 1) & (N - 1)
            r = (r + 1) & (N - 1)
            length -= 1
            if length:
                insert_node(r)
        if length <= 0:
            break
    if len(code) > 1:
        out += code
    return bytes(out)
