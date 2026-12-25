"""Made-up programs for the tests of tools/rza1h/program_form.py and of the boards that use it: a few ARM instructions
assembled here from the encodings (not a radio's), in the forms the finder looks for, and texts of no real radio."""
from __future__ import annotations

from tools.rza1h.program_form import PROGRAM

ALWAYS, NE = 14, 1


def load(rd: int, rn: int, offset: int, byte: bool = False) -> int:
    return ALWAYS << 28 | 0b010 << 25 | 1 << 24 | (offset >= 0) << 23 | byte << 22 | 1 << 20 | rn << 16 | rd << 12 | abs(offset)


def store(rd: int, rn: int, offset: int, byte: bool = False) -> int:
    return load(rd, rn, offset, byte) & ~(1 << 20)


def compare(rn: int, value: int) -> int:
    return ALWAYS << 28 | 1 << 25 | 0x15 << 20 | rn << 16 | value


def branch(condition: int, words: int) -> int:
    return condition << 28 | 0b101 << 25 | words & 0xFFFFFF


def address(rd: int, here: int, target: int) -> int:
    """rd = target, from the program counter; the distance must fit the encoding."""
    distance = target - here - 8
    for turn in range(16):
        value = (distance << 2 * turn | distance >> (32 - 2 * turn)) & 0xFFFFFFFF
        if distance >= 0 and value < 256:
            return ALWAYS << 28 | 0x28 << 20 | 15 << 16 | rd << 12 | turn << 8 | value
    raise ValueError(f"{distance:#x} does not fit")


class Program:
    def __init__(self, size: int = 0x8000):
        self.data = bytearray(size)

    def put(self, at: int, *what) -> None:
        for x in what:
            x = x if isinstance(x, bytes) else x.to_bytes(4, "little")
            self.data[at:at + len(x)] = x
            at += len(x)

    def text(self, at: int, text: bytes, user: int) -> None:
        """A text and, at `user`, the code that points at it."""
        self.put(at, text + b"\0")
        self.put(user, address(1, user, at))


IC705_TEXTS = {"sub": "9.87-X00", "dsp": "7.65", "dv": "6.54", "fpga": "5.43"}
IC9700_TEXTS = {"front": b"9.12-000", "sub": b"8.34-X00", "dv": b"7.56", "fpga": b"6.78", "fpga_id": b"Test"}
IC9700_PLACES = {"front": 0x1000, "sub": 0x200C, "dv": 0x2018, "fpga": 0x2020, "fpga_id": 0x3040, "destination": 0x5000}


def ic705(texts: dict[str, str] = IC705_TEXTS, row: int = 0x2000) -> bytes:
    p = Program()
    for n, (at, t) in enumerate(((0, "0.07-000"), (12, texts["sub"]), (24, texts["dsp"]), (32, texts["dv"]),
                                 (40, texts.get("fpga")))):
        if t:
            p.text(row + at, t.encode(), row - 0x40 + 4 * n)
    p.text(0x3000, b"0.00-000", 0x2FC0)                             # another one, not in a row
    return bytes(p.data)


def ic9700(texts: dict[str, bytes] = IC9700_TEXTS) -> bytes:
    p, at = Program(), IC9700_PLACES
    p.text(at["sub"] - 12, b"0.00-000", 0x1FC0)
    for n, part in enumerate(("sub", "dv", "fpga")):
        p.text(at[part], texts[part], 0x1FC4 + 4 * n)
    p.text(at["front"], texts["front"], 0x0FC0)
    # a word is stored on the stack byte by byte and compared with the FPGA's name
    p.put(0x3000, *(x for n in range(4) for x in (store(5, 13, n, byte=True), 0)))
    p.text(at["fpga_id"], texts["fpga_id"], 0x3020)
    # a byte that is 0: the word at the destination goes to +3 of a table
    p.put(0x4000, load(6, 7, 0x123, byte=True), compare(6, 0), branch(NE, 4), load(2, 15, 0x20 - 0x14),
          load(3, 15, 0x24 - 0x18), load(2, 2, 0), store(2, 3, 3))
    p.put(0x4020, PROGRAM + at["destination"], PROGRAM + 0x6000)
    p.put(at["destination"], b"\x11\x22\x33\x44")
    return bytes(p.data)
