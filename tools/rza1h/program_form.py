"""What a partner chip must answer is read from the user's own program, by the form of the place that uses it.

Some chips around the RZ/A1H tell the program their version, and the program wants the one it was released with. No
such text is kept here: it is found in the program that runs, by how the code uses it (which fields of its ARM
instructions refer to what; the ARM Architecture Reference Manual gives the encodings). A place that is not found
exactly once is an error, never a guess."""
from __future__ import annotations

import re

import numpy as np

PROGRAM = 0x20005000             # where the main program lies in RAM (IC-705 and IC-9700)
PROGRAM_SPAN = 0x00480000        # more than the longest one

LONG_VERSION = rb"\d\.\d\d-[A-Z0-9]\d\d\0"
SHORT_VERSION = rb"\d\.\d\d\0"


class FormError(ValueError):
    pass


class Form:
    """A program and the fields of its words, read as ARM instructions."""

    def __init__(self, program: bytes, radio: str):
        self.program, self.radio = program, radio
        w = self.words = np.frombuffer(program[:len(program) // 4 * 4], "<u4").astype(np.int64)
        f = lambda hi, lo: (w >> lo) & ((1 << (hi - lo + 1)) - 1)                                   # noqa: E731
        always = f(31, 28) == 14
        # loads and stores with an immediate offset that is added first and not written back
        move = always & (f(27, 25) == 2) & (f(24, 24) == 1) & (f(21, 21) == 0)
        load, byte = f(20, 20) == 1, f(22, 22) == 1
        self.base, self.reg = f(19, 16), f(15, 12)
        self.offset = np.where(f(23, 23) == 1, f(11, 0), -f(11, 0))
        self.load, self.load_byte = move & load & ~byte, move & load & byte
        self.store, self.store_byte = move & ~load & ~byte, move & ~load & byte
        self.literal = self.load & (self.base == 15)
        self.compare_0 = always & (f(27, 25) == 1) & (f(24, 20) == 0x15) & (f(11, 0) == 0)          # a register with 0
        self.branch_ne = (f(31, 28) == 1) & (f(27, 24) == 10)
        # an address made from the program counter: where it points (an offset in the program; -1 = not one)
        turn, value = f(11, 8) * 2, f(7, 0)
        value = ((value >> turn) | (value << (32 - turn))) & 0xFFFFFFFF
        here = np.arange(len(w), dtype=np.int64) * 4 + 8
        self.points_to = np.where(always & (f(27, 20) == 0x28) & (self.base == 15), here + value, -1)

    def only(self, what: str, places: list[int]) -> int:
        if len(places) != 1:
            raise FormError(f"{len(places)} places in the program look like {what}: not an {self.radio} program that "
                            "this emulator knows")
        return int(places[0])

    def word(self, o: int) -> int:
        return int.from_bytes(self.program[o:o + 4], "little")

    def used(self, o: int) -> bool:
        """Code up to 4 KB before points at it."""
        return bool((self.points_to[max(0, o - 4096) // 4:o // 4] == o).any())

    def long_versions(self) -> list[int]:
        """The version texts of eight characters (d.dd-xxx) the code uses."""
        return [m.start() for m in re.finditer(LONG_VERSION, self.program) if m.start() % 4 == 0 and self.used(m.start())]

    def is_short_version(self, o: int) -> bool:
        return re.fullmatch(SHORT_VERSION, self.program[o:o + 5]) is not None and self.used(o)

    def version_row(self) -> int:
        """Where the start-up check keeps its texts, one after another: a mark ("no version"), then at +12 the SUB
        CPU's, and at +24 and +32 two short ones."""
        texts = self.long_versions()
        return self.only("the row of version texts", [o for o in texts if o + 12 in texts and self.is_short_version(o + 24)
                                                      and self.is_short_version(o + 32)])


def ic705_versions(program: bytes) -> dict[str, str]:
    """{part: text} of the IC-705's start-up check: "sub" (d.dd-xxx), "dsp", "dv" and "fpga" (d.dd; "fpga" is also
    wanted of the second DSP part)."""
    f = Form(program, "IC-705")
    row = f.version_row()
    text = lambda o, n: program[o:o + n].decode("ascii")                                            # noqa: E731
    third = row + 40 if f.is_short_version(row + 40) else row + 24          # equal texts are kept once (1.10)
    return {"sub": text(row + 12, 8), "dsp": text(row + 24, 4), "dv": text(row + 32, 4), "fpga": text(third, 4)}


def ic9700_places(program: bytes) -> dict[str, int]:
    """{part: address} in the IC-9700's program: the version texts of the front CPU, the SUB CPU, the DV DSP and the
    FPGA, the four characters the FPGA must name itself with, and the SUB CPU's three destination bytes."""
    f = Form(program, "IC-9700")
    row = f.version_row()
    text = lambda o: program[o:o + 8]                                                               # noqa: E731
    texts = f.long_versions()
    marks = {text(o) for o in texts if text(o).startswith(b"0.00-")} | {text(row)}
    front = f.only("the front CPU's version text", [o for o in texts if o != row + 12 and text(o) not in marks])
    return {"front": PROGRAM + front, "sub": PROGRAM + row + 12, "dv": PROGRAM + row + 24, "fpga": PROGRAM + row + 32,
            "fpga_id": PROGRAM + _taken_apart_and_compared(f), "destination": _default_destination(f)}


def _taken_apart_and_compared(f: Form) -> int:
    """The text of four characters that a word is compared with after its bytes were stored one by one on the stack."""
    found = []
    for k in np.nonzero(f.points_to >= 0)[0]:
        o = int(f.points_to[k])
        if not re.fullmatch(rb"[ -~]{4}\0", f.program[o:o + 5]):
            continue
        before = slice(max(0, k - 12), k)
        on_stack = f.store_byte[before] & (f.base[before] == 13)
        if f.offset[before][on_stack].tolist() == [0, 1, 2, 3]:
            found.append(o)
    return f.only("the check of the FPGA's name", found)


def _default_destination(f: Form) -> int:
    """A byte is read; when it is 0, a word from a fixed address is stored 3 bytes into a table: that address."""
    n = len(f.words) - 6
    at = lambda a, k: a[k:k + n]                                                                    # noqa: E731
    places = np.nonzero(at(f.load_byte, 0) & at(f.compare_0, 1) & (at(f.base, 1) == at(f.reg, 0)) & at(f.branch_ne, 2)
                        & at(f.literal, 3) & at(f.literal, 4) & at(f.load, 5) & (at(f.base, 5) == at(f.reg, 3))
                        & at(f.store, 6) & (at(f.base, 6) == at(f.reg, 4)) & (at(f.reg, 6) == at(f.reg, 5))
                        & (at(f.offset, 6) == 3))[0]
    k = f.only("the use of the destination", places) + 3
    return f.word(4 * k + 8 + int(f.offset[k]))
