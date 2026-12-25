# SPDX-License-Identifier: GPL-2.0-only
"""What the emulator window runs: a firmware file, the radio it is for (told from its contents, never
assumed), and the files that go with it.

    fw = open_firmware(path)            # Firmware(radio, path, flash, extras); FirmwareError if it is not understood
    source = Source(board, fw, args)    # with the EEPROM image, a snapshot, an SD card ...
    r = source.make(keep, use_card)     # a radio (emu_unicorn/radio.py) with a new machine, ready to run

A file is a 16 MiB flash image, or an update file (DAT) where this copy of the program has the tool that
reads that radio's (tools/ic*dat)."""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from tools.rza1h.radio_detect import FLASH_SIZE, radio_of

# a radio whose window has something the others do not: the module with its Board
BOARDS = {"ic705": "emu_unicorn.gui_ic705"}
# Where the firmware itself writes in the flash while it runs (the opening picture) begins here at the
# earliest: below it a kept flash must be the chosen firmware's own.
KEPT_FROM = 0xFC0000


class FirmwareError(ValueError):
    """The file cannot be run: not a radio's firmware, a radio without an emulator, or a file missing."""


@dataclass
class Firmware:
    radio: str
    path: Path
    flash: bytes
    extras: dict = field(default_factory=dict)         # images only the DAT holds: {"spi4": bytes}

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.flash).hexdigest()


@functools.lru_cache(maxsize=None)
def board_of(name: str):
    """The radio's Board (emu_unicorn/gui.py), one for each radio."""
    from emu_unicorn import gui, radio
    from emu_unicorn.gui_body import Panel
    panel = Panel.load(name)
    if name not in list(radio.SPECS):
        raise FirmwareError(f"this is the {panel.name}'s firmware; there is no emulator for it yet")
    cls = importlib.import_module(BOARDS[name]).BOARD if name in BOARDS else gui.Board
    return cls(panel, radio.SPECS[name])


# How a file says which radio it is for. A flash image: its shape (tools/rza1h/radio_detect.py). A DAT:
# the lengths and the MD5s in it fit that radio's layout.


@functools.lru_cache(maxsize=None)
def dat_tools() -> dict:
    """{radio id: the module that reads its DAT}, for every tools/ic*dat/format.py this copy has. Found by
    the files present, so a copy without a radio's DAT tool simply has fewer (the public one has only some).
    Each such module declares RADIO and emulator_images(data) -> (flash image, extras by Spec.needs name).
    A module that is present but fails to import is a real error, not a missing tool."""
    import tools
    found: dict = {}
    for sub in sorted(Path(tools.__file__).parent.iterdir()):
        if not re.fullmatch(r"ic\d+dat", sub.name) or not (sub / "format.py").is_file():
            continue
        mod = importlib.import_module(f"tools.{sub.name}.format")
        if not hasattr(mod, "RADIO") or not hasattr(mod, "emulator_images"):
            raise FirmwareError(f"tools/{sub.name}/format.py has no RADIO or emulator_images")
        if mod.RADIO in found:
            raise FirmwareError(f"two DAT tools name the radio {mod.RADIO!r}")
        found[mod.RADIO] = mod
    return found


def unpack_dat(name: str, data: bytes) -> tuple[bytes, dict]:
    """The flash image in a DAT, and the other images it holds by Spec.needs name."""
    return dat_tools()[name].emulator_images(data)


def detect(data: bytes) -> tuple[str, str]:
    """(radio id, "flash" or "dat"); FirmwareError for anything else: no radio is ever assumed."""
    if len(data) == FLASH_SIZE:
        radio = radio_of(data)
        if radio is None:
            raise FirmwareError("the size of a flash image, but not one of a radio known here")
        return radio, "flash"
    tools_by_radio = dat_tools()
    matched = []
    for radio, mod in tools_by_radio.items():
        try:
            if not mod.check(data):
                matched.append(radio)
        except (ValueError, IndexError, struct.error):   # too short for that layout
            pass
    if len(matched) == 1:
        return matched[0], "dat"
    if len(matched) > 1:
        raise FirmwareError("this file is read as a DAT of more than one radio: "
                            + ", ".join(r.upper().replace("IC", "IC-") for r in matched))
    readable = ", ".join(r.upper().replace("IC", "IC-") for r in sorted(tools_by_radio))
    raise FirmwareError("not the firmware of a radio known here (a flash image or a DAT)"
                        + (f"; this copy of the program reads the DATs of {readable}: choose the flash image "
                           "made from one if your radio is not among them" if readable else ""))


def open_firmware(path: Path) -> Firmware:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise FirmwareError(f"{path}: {e.strerror or e}") from None
    try:
        radio, kind = detect(data)
    except FirmwareError as e:
        raise FirmwareError(f"{path.name}: {e}") from None
    board_of(radio)                                    # an error for a radio without an emulator
    if kind == "flash":
        return Firmware(radio, path, data)
    try:
        flash, extras = unpack_dat(radio, data)
    except ValueError as e:
        raise FirmwareError(f"{path.name}: {e}") from None
    return Firmware(radio, path, flash, extras)


@dataclass
class Source:
    """A firmware with everything a machine is made from. args: the board's own options
    (Board.add_arguments); a file an option does not name is the board's usual one (Board.usual)."""
    board: object
    firmware: Firmware
    args: object

    def __post_init__(self):
        a, b = self.args, self.board
        for name, usual in b.usual.items():            # e.g. the EEPROM image, the second SPI flash
            if getattr(a, name) is None and name not in self.firmware.extras and not (name == "eeprom" and a.load):
                setattr(a, name, usual)
        for name in ("load", *b.usual):
            p = getattr(a, name, None)
            if p is not None and not Path(p).is_file():
                raise FirmwareError(f"{p} is missing (the {b.label}'s {'snapshot' if name == 'load' else name + ' image'}; "
                                    f"--{name} names another)")
        self.cold = not a.load
        self.sub_switch = b.sub_switch(a)

    def image(self, name: str) -> bytes | None:
        if name in self.firmware.extras and getattr(self.args, name, None) is None:
            return self.firmware.extras[name]
        p = getattr(self.args, name, None)
        return Path(p).read_bytes() if p is not None else None

    # -- the flash kept from the last run ---------------------------------------------
    def kept_flash(self) -> bytes | None:
        """The flash the last run left, when it began as this firmware: another firmware's must not
        run in the chosen one's place."""
        p = self.board.flash_kept
        if not p.exists() or p.stat().st_size != len(self.firmware.flash):
            return None
        data = p.read_bytes()
        try:
            same = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))["made_from"] == self.firmware.sha256
        except (OSError, ValueError, KeyError, TypeError):   # kept before the note was written: look at it
            same = data[:KEPT_FROM] == self.firmware.flash[:KEPT_FROM]
        return data if same else None

    def keep_flash(self, data: bytes) -> None:
        self.board.flash_kept.write_bytes(data)
        self.board.flash_kept.with_suffix(".json").write_text(json.dumps({"made_from": self.firmware.sha256}),
                                                              encoding="utf-8")

    # -- the machine -------------------------------------------------------------------
    def make(self, keep: bool, use_card: bool, was: tuple[bytes, bytes] | None = None):
        """A radio with a new machine, at the snapshot or at a cold boot. keep: with the settings and the flash the
        last run left; use_card: with this window's SD card in; was: (settings, flash) of a radio that was switched
        off and wakes, always a cold boot."""
        from emu_unicorn.run import insert_sd
        if was is not None and not self.cold:
            return Source(self.board, self.firmware, argparse.Namespace(**{**vars(self.args), "load": None})).make(
                keep, use_card, was)
        a, b, spec = self.args, self.board, self.board.spec
        image = was[1] if was is not None else (self.kept_flash() if keep and self.cold else None) or self.firmware.flash
        r = b.machine(image)
        r.m.flash_at_start = image
        if not self.cold:
            r.m.load_snapshot(Path(a.load))
        elif was is not None:
            spec.eeprom.load(r.m, was[0])
        elif keep and b.eeprom_kept.exists():
            spec.eeprom.load(r.m, b.eeprom_kept.read_bytes())
        elif a.eeprom:
            spec.eeprom.load(r.m, Path(a.eeprom).read_bytes())
        if spec.prepare:
            spec.prepare(r.m)
        b.attach(r, self)
        if a.sd:
            insert_sd(r.m, Path(a.sd))
        elif use_card and b.sd_card.exists():
            insert_sd(r.m, b.sd_card)
        if self.cold:
            r.power_on()
        return r
