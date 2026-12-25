# SPDX-License-Identifier: GPL-2.0-only
"""One way in to every emulated radio: the same names for making the machine, its power key, keys, touch
panel and knobs, whichever radio's firmware is in it.

    from emu_unicorn import radio
    r = radio.open("work/ic7300/7300_143.flash.bin", eeprom="work/ic7300/eeprom_after_init3.bin")
    r.power_on(); r.run(2_400_000_000)
    r.key("MENU", True); r.run_for(0.15); r.key("MENU", False)
    r.touch(100, 14, True); r.turn("MAIN", 5); r.tx_state(); r.eeprom_image()

What differs between the radios is in their `Spec` (the table SPECS at the end): which part of the machine a
key, a knob or the panel goes to, and the values. The code above the table never asks which radio it is.
The radio is told from the flash image itself (detect); an image it does not know is an error, never taken
for another radio's.

Key and knob names are the front panel's, from the instruction manuals. There is no key here that starts a
transmission; there is no radio behind the emulated program, and nothing here goes out of the PC.
"""

from __future__ import annotations

import builtins
import hashlib
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

P0_HZ = 32_000_000                 # bus.ticks a second of emulated time


# --- where a control goes in the machine ------------------------------------------------------------------
class PanelKey:
    """A key in the status table of the sub-CPU's link (tools/rza1h/peers.py PanelLink): (row, bit)."""

    def __init__(self, row: int, bit: int):
        self.data = (row, bit)

    def set(self, r: "Radio", down: bool) -> None:
        if down:
            r.m.bus.panel.press_key(*self.data)
        else:
            r.m.bus.panel.release_keys()


class FrontKey:
    """A key in the front unit's status table (tools/rza1h/board7300.py FrontLink): (byte, bit), 1 = pressed."""

    def __init__(self, byte: int, bit: int):
        self.data = (byte, bit)

    def set(self, r: "Radio", down: bool) -> None:
        byte, bit = self.data
        v = r.m.bus.front.table[byte]
        front_set(r.m, {byte: v | (1 << bit) if down else v & ~(1 << bit)})


class LadderKey:
    """A key on a resistor ladder of an A/D channel: the value read while it is held."""

    def __init__(self, channel: int, value: int):
        self.channel, self.value = channel, value

    def set(self, r: "Radio", down: bool) -> None:
        r.m.bus.adc.values[self.channel] = self.value if down else r.spec.ladder_idle


class PinKey:
    """A key on a port pin, low while pressed."""

    def __init__(self, port: int, bit: int):
        self.port, self.bit = port, bit

    def set(self, r: "Radio", down: bool) -> None:
        inputs = r.m.bus.ports.inputs
        if down:
            inputs[self.port] &= ~(1 << self.bit)
        else:
            inputs[self.port] |= 1 << self.bit


class WakeKey:
    """The power key of a bus with power_key() (a pin and its interrupt): held until it is let go."""
    HOLD = 1 << 60

    def set(self, r: "Radio", down: bool) -> None:
        if down:
            r.m.standby_press = None         # power_on()'s, if the program started without sleeping first
            r.m.bus.power_key(hold_ticks=self.HOLD)
        else:
            r.m.bus.power_key_release()


class Key705(PinKey):
    """The IC-705's POWER: P8_7 (seen on the real radio). Letting go
    also lifts P3_9, which the port model has low at reset.

    Switching off needs an answer from a part that is not modelled: the wireless LAN module. The program waits until
    its commands to the module are done and until the module's driver has stopped, and the driver has been waiting
    for the module since the start. AbsentWlan gives both answers, only while the program is switching off."""

    def set(self, r: "Radio", down: bool) -> None:
        if down and r.m.asleep:
            warnings.warn("the IC-705 leaves its switched-off state by a reset, which is not modelled: start the "
                          "emulated radio again", stacklevel=3)
        super().set(r, down)
        if down:
            r.watch = AbsentWlan(r.m)
        else:
            r.m.bus.ports.inputs[3] |= 1 << 9


class AbsentWlan:
    """The wireless LAN module's part in switching off (stock 1.40). The addresses are read
    from the program itself, at the functions that wait, and only when those are the ones known."""
    DONE = 0x20115F68                    # are the commands done? one in progress, two queues (first, last)
    DONE_CODE, DONE_LITERALS = "ae301dcfb8c54e5f", (0x2011625C, 0x20116268, 0x2011626C)
    STOP = 0x2024E5E8                    # stop the driver; +1: stopping, +2: the radio is being switched off
    STOP_CODE, STOP_LITERAL = "b127edcec4a55bdd", 0x2024E974        # (*_CODE: a hash of the first 16 bytes there)

    def __init__(self, m):
        word = lambda a: int.from_bytes(m.uc.mem_read(a, 4), "little")                              # noqa: E731
        same = lambda a, code: hashlib.sha256(m.uc.mem_read(a, 16)).hexdigest()[:16] == code        # noqa: E731
        self.known = same(self.DONE, self.DONE_CODE) and same(self.STOP, self.STOP_CODE)
        if self.known:
            self.command, *self.queues = (word(a) for a in self.DONE_LITERALS)
            self.driver = word(self.STOP_LITERAL)

    def __call__(self, r: "Radio") -> bool:
        """After every piece of a run; True when there is nothing more to do."""
        if not self.known:
            warnings.warn("this version of the program is not known: it will not finish switching off "
                          "(the wireless LAN module is not modelled)", stacklevel=3)
            return True
        uc = r.m.uc
        off = uc.mem_read(self.driver + 2, 1)[0]
        if off:
            uc.mem_write(self.command + 2, b"\0")
            for q in self.queues:
                uc.mem_write(q + 1, bytes(uc.mem_read(q, 1)))
            uc.mem_write(self.driver + 1, b"\0")
        return r.m.asleep or not off and bool(r.m.bus.ports.inputs[8] & 1 << 7)      # (a short press)


class EncoderCount:
    """A dial counted by the chip: a 16-bit counter register."""

    def __init__(self, addr: int):
        self.addr = addr

    def turn(self, r: "Radio", steps: int) -> None:
        b = r.m.bus
        b._put(self.addr, 2, (b._get(self.addr, 2) + steps) & 0xFFFF)


class Quadrature:
    """A dial on two port pins, A at `bit` and B at bit + 1 (both high at rest; A changes first going up);
    `per`: pin changes for one step. Turning runs the machine, STEP_S of emulated time for each change."""
    CYCLE = ((1, 1), (0, 1), (0, 0), (1, 0))
    STEP_S = 0.02

    def __init__(self, port: int, bit: int, per: int):
        self.port, self.bit, self.per = port, bit, per

    def turn(self, r: "Radio", steps: int) -> None:
        quadrature_turn(r.m.bus.ports, self, r.dial_phase, steps, r.run_for)


def quadrature_turn(ports, q: Quadrature, phase: dict, steps: int, run_for: Callable[[float], object]) -> None:
    lo, mask, k = 1 << q.bit, 3 << q.bit, (q.port, q.bit)
    if k not in phase:                                   # at rest: both high
        phase[k] = 0
        ports.inputs[q.port] |= mask
        run_for(q.STEP_S)
    for _ in range(abs(steps) * q.per):
        phase[k] = (phase[k] + (1 if steps > 0 else -1)) % 4
        a, b = q.CYCLE[phase[k]]
        ports.inputs[q.port] = (ports.inputs[q.port] & ~mask) | (a * lo) | (b * lo * 2)
        run_for(q.STEP_S)


class FrontCount:
    """A knob counted in the front unit's status table: `size` bytes, high byte first, going round."""

    def __init__(self, byte: int, size: int = 1):
        self.byte, self.size = byte, size

    def turn(self, r: "Radio", steps: int) -> None:
        t, n = r.m.bus.front.table, self.size
        v = (int.from_bytes(bytes(t[self.byte:self.byte + n]), "big") + steps) & ((1 << 8 * n) - 1)
        front_set(r.m, {self.byte + i: b for i, b in enumerate(v.to_bytes(n, "big"))})


class FrontLevel:
    """A knob that is a position in the front unit's status table: 0-255, `step` for one step."""

    def __init__(self, byte: int, step: int = 16):
        self.byte, self.step = byte, step

    def turn(self, r: "Radio", steps: int) -> None:
        v = r.m.bus.front.table[self.byte] + steps * self.step
        front_set(r.m, {self.byte: max(0, min(255, v))})


class AdcTouch:
    """A resistive panel behind the A/D chip model `bus.touch` (tools/rza1h/peers.py TouchAdcPeer)."""

    def set(self, r: "Radio", x: int, y: int, down: bool) -> None:
        if down:
            r.m.bus.touch.touch(x, y)
        else:
            r.m.bus.touch.release()


class FrontTouch:
    """The panel in the front unit's status table: a state byte (0 = touched), then X and Y, high byte first."""

    def __init__(self, state: int, xy: int):
        self.state, self.xy = state, xy

    def set(self, r: "Radio", x: int, y: int, down: bool) -> None:
        front_set(r.m, {self.state: 0 if down else 1, self.xy: x >> 8, self.xy + 1: x,
                        self.xy + 2: y >> 8, self.xy + 3: y})


def front_set(m, changes: dict[int, int]) -> None:
    """Change bytes of the front unit's status table and send the whole table to the program."""
    f = m.bus.front
    for k, v in changes.items():
        f.table[k] = v & 0xFF
    f.send(b"\x00" + bytes(f.table))


class Eeprom:
    """The settings memory: I2C targets `devs`, `size` bytes each, on the target set of `targets(bus)`."""

    def __init__(self, targets: Callable, devs: range | tuple, size: int = 0x10000):
        self.targets, self.devs, self.size = targets, tuple(devs), size

    @property
    def total(self) -> int:
        return len(self.devs) * self.size

    def load(self, m, image: bytes) -> None:
        if len(image) != self.total:
            raise ValueError(f"the EEPROM image must be {self.total} bytes, not {len(image)}")
        t = self.targets(m.bus)
        for i, dev in enumerate(self.devs):
            t.pointer_bytes[dev] = 2
            t.memory[dev] = bytearray(image[i * self.size:(i + 1) * self.size])

    def image(self, m) -> bytes:
        t = self.targets(m.bus)
        return b"".join(bytes(t._mem(dev)) for dev in self.devs)


# --- a radio ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Spec:
    name: str
    title: str
    make: Callable                      # (flash image, c) -> the machine
    eeprom: Eeprom
    keys: dict                          # name -> a control above
    knobs: dict
    knob_push: dict                     # knob name -> the key pressed by pushing it
    touch: object
    power_key: object
    power_on: Callable                  # (Radio): what the user does with POWER at a cold boot
    boot_steps: int                     # instructions from reset to the main screen
    ladder_idle: int = 1023
    prepare: Callable | None = None     # (machine): inputs at rest, before a cold boot
    tx_state: tuple | None = None       # (RAM address, mask) of the program's transmit state (0 = receive)
    off_state: tuple | str | None = None      # switched off: (RAM address, value), or "asleep" (in standby)
    caps: frozenset = frozenset()
    needs: dict = field(default_factory=dict)      # extra image -> fn(machine, bytes); a cold boot needs them all


class Radio:
    """An emulated radio: `m` is its machine, `spec` its values."""

    def __init__(self, spec: Spec, m):
        self.spec, self.m = spec, m
        self.name, self.title, self.caps = spec.name, spec.title, spec.caps
        self.dial_phase: dict = {}
        self.release_at: int | None = None               # POWER held at a cold boot: let go at this step count
        self.watch: Callable | None = None               # called with the radio every WATCH steps until it says True

    WATCH = 2_000_000

    # time
    @property
    def ticks(self) -> int:
        return self.m.bus.ticks

    def run(self, steps: int) -> dict:
        """Run `steps` instructions. A key held by power_on() is let go on the way. A program that waits
        with the same registers for a while ("stalled") is run on while the machine's time goes on."""
        done = 0
        while True:
            n = steps - done
            at = self.release_at
            if at is not None:
                n = min(n, max(0, at - self.m.steps_done))
            if self.watch is not None:
                n = min(n, self.WATCH)
            if n:
                k = self.m.bus.ticks
                r = self.m.run(n)
                done += r["steps"]
                if self.watch is not None and self.watch(self):
                    self.watch = None
                if r["status"].startswith("stalled") and self.m.bus.ticks > k and done < steps:
                    continue
                if r["status"] != "step limit":
                    return dict(r, steps=done)
            if at is not None and self.m.steps_done >= at:
                self.release_at = None
                self.power(False)
            if done >= steps:
                return {"status": "step limit", "steps": done, "total": self.m.steps_done, "pc": self.m.pc(),
                        "thumb": self.m.thumb()}

    def run_for(self, seconds: float) -> dict:
        return self.run(int(seconds * P0_HZ) * self.m.INSNS_PER_TICK)

    # the front panel
    def _of(self, table: dict, what: str, name: str):
        try:
            return table[name]
        except KeyError:
            raise KeyError(f"the {self.title} has no {what} {name!r} (it has: {', '.join(table)})") from None

    def key(self, name: str, down: bool) -> None:
        self._of(self.spec.keys, "key", name).set(self, down)

    def knob_push(self, name: str, down: bool) -> None:
        self._of(self.spec.knob_push, "knob that can be pushed", name).set(self, down)

    def turn(self, name: str, steps: int) -> None:
        self._of(self.spec.knobs, "knob", name).turn(self, steps)

    def touch(self, x: int, y: int, down: bool = True) -> None:
        self.spec.touch.set(self, x, y, down)

    def power(self, down: bool) -> None:
        """The POWER key, pressed or let go."""
        self.spec.power_key.set(self, down)

    def power_on(self) -> None:
        """At a cold boot: press POWER the way this radio needs it (it is let go by itself)."""
        self.spec.power_on(self)

    # state
    def is_off(self) -> bool | None:
        """The program is in its switched-off state (None: not known for this radio)."""
        if self.spec.off_state is None:
            return None
        if self.spec.off_state == "asleep":
            return self.m.asleep
        addr, value = self.spec.off_state
        return self.m.uc.mem_read(addr, 1)[0] == value

    def tx_state(self) -> int | None:
        """The program's transmit state, 0 = receive (None: not known for this radio). Read only."""
        if self.spec.tx_state is None:
            return None
        addr, mask = self.spec.tx_state
        return self.m.uc.mem_read(addr, 1)[0] & mask

    def eeprom_image(self) -> bytes:
        return self.spec.eeprom.image(self.m)

    def flash_image(self) -> bytes:
        from tools.rza1h import machine as M
        return bytes(self.m.uc.mem_read(M.FLASH_BASE, M.FLASH_SIZE))


def detect(flash: bytes) -> str:
    """The name of the radio a flash image belongs to; ValueError when it is none of SPECS."""
    from tools.rza1h.radio_detect import radio_of
    name = radio_of(flash)
    if name in _Specs.MAKERS:
        return name
    raise ValueError("this flash image is not of a radio the emulator knows "
                     f"({', '.join(s.title for s in SPECS.values())})")


def image_of(path, name: str) -> bytes:
    """The flash image in a file, for a tool that runs only the radio `name`: ValueError when it is another's."""
    image = Path(path).read_bytes()
    found = detect(image)
    if found != name:
        raise ValueError(f"{path} is an image of the {SPECS[found].title}; this tool runs only the {SPECS[name].title}")
    return image


def _bytes(x) -> bytes:
    return x if isinstance(x, (bytes, bytearray)) else Path(x).read_bytes()


def open(flash, name: str | None = None, *, eeprom=None, sd=None, snapshot=None, extra: dict | None = None,
         c: bool | None = None) -> Radio:
    """A new machine from a flash image (a path or bytes). name: only checked against the image. Either
    `snapshot` (a file of save_snapshot, of the same radio) or a cold boot: `eeprom` (an image; None = blank)
    and `extra`, every image the radio's spec needs (Spec.needs). sd: an SD card image file."""
    image = _bytes(flash)
    found = detect(image)
    if name is not None and name != found:
        raise ValueError(f"the flash image is of the {SPECS[found].title}, not of {name}")
    spec, extra = SPECS[found], dict(extra or {})
    unknown = set(extra) - set(spec.needs)
    if unknown:
        raise ValueError(f"the {spec.title} takes no {', '.join(sorted(unknown))}")
    m = spec.make(image, c)
    r = Radio(spec, m)
    if snapshot is not None:
        m.load_snapshot(Path(snapshot))
    else:
        missing = set(spec.needs) - set(extra)
        if missing:
            raise ValueError(f"a cold boot of the {spec.title} needs {', '.join(sorted(missing))}")
        if eeprom is not None:
            spec.eeprom.load(m, _bytes(eeprom))
        if spec.prepare:
            spec.prepare(m)
    for k, v in extra.items():
        spec.needs[k](m, _bytes(v))
    if sd is not None:
        from emu_unicorn.run import insert_sd
        insert_sd(m, Path(sd))
    return r


def power_at_standby(r: Radio) -> None:
    """Press POWER (0.3 s) when the program first goes to sleep, switched off, in its standby loop."""
    r.m.standby_press = (None,)


# --- the radios' values ---------------------------------------------------------------------------------------
def _ic705() -> Spec:
    from emu_unicorn.run import UnicornMachine, attach_spi_flash
    from tools.rza1h.peers import eeprom_match_bands

    def prepare(m) -> None:
        eeprom_match_bands(m.bus.i2c_bus0)
        for ch in (4, 5, 6):                             # the key ladders
            m.bus.adc.values[ch] = 1023

    def power_on(r: Radio) -> None:
        """POWER (P8_7) wakes the chip from deep standby, a reset, and is still held then: let go after 600 M
        instructions (1.5 s). P3_9 is high, as on the real radio. Woken by P3_9, as
        the bus model has it, the program goes back to sleep when its settings say it was switched off."""
        r.m.bus._put(0xFCFF1808, 2, 1 << 10)             # DSFR, what ended the standby: P8_7
        r.m.bus.ports.inputs[3] |= 1 << 9
        r.m.bus.ports.inputs[8] &= ~(1 << 7)
        r.release_at = r.m.steps_done + 600_000_000
    K = PanelKey
    push = {"PBT": K(0, 0), "MULTI": K(0, 1), "AF": K(0, 4)}
    return Spec(
        name="ic705", title="IC-705",
        make=lambda flash, c: UnicornMachine(flash, c=c),
        eeprom=Eeprom(lambda bus: bus.i2c_bus0, range(0x50, 0x54)),
        keys={"VOX/BK-IN": K(0, 6), "CALL/DR": K(0, 5), "RIT": K(0, 2), "XFC": K(1, 7), "M.PAD": K(1, 6),
              "SCAN": K(1, 5), "MENU": K(0, 3), "FUNCTION": K(0, 7), "M.SCOPE": K(1, 0), "QUICK": K(1, 1),
              "EXIT": K(1, 2), "AUTOTUNE": K(1, 4), "SPEECH/LOCK": K(1, 3),
              "MIC UP": LadderKey(6, 380), "MIC DN": LadderKey(6, 512), "MIC A": LadderKey(6, 200),
              "MIC B": LadderKey(6, 100)},
        knobs={"MAIN": EncoderCount(0xFCFF0386), "MULTI": Quadrature(8, 10, 4), "AF": Quadrature(8, 8, 2),
               "PBT": Quadrature(8, 0, 2)},
        knob_push=push, touch=AdcTouch(), power_key=Key705(8, 7), power_on=power_on, prepare=prepare,
        boot_steps=5_100_000_000, off_state="asleep", caps=frozenset({"gps", "dv", "wlan", "bluetooth"}),
        needs={"spi4": attach_spi_flash})                # part_a, the serial flash on RSPI channel 4


def _ic7300() -> Spec:
    from emu_unicorn import run7300
    K = FrontKey
    return Spec(
        name="ic7300", title="IC-7300",
        make=lambda flash, c: run7300.machine(flash, c=c),
        eeprom=Eeprom(lambda bus: bus.riic[2].targets, (0x50,)),
        # EXIT and AUTO TUNE by elimination [G]
        # (TRANSMIT and TUNER, 13.0 and 13.1, are not offered: the window only draws them)
        keys={"VOX/BK-IN": K(13, 2), "MENU": K(13, 3),
              "FUNCTION": K(13, 4), "M.SCOPE": K(13, 5), "QUICK": K(13, 6), "XFC": K(13, 7),
              "P.AMP/ATT": K(14, 0), "NOTCH": K(14, 1), "NB": K(14, 2), "NR": K(14, 3), "EXIT": K(14, 4),
              "AUTO TUNE": K(14, 5), "SPEECH/LOCK": K(14, 6), "MPAD": K(14, 7), "A/B": K(15, 0),
              "V/M": K(15, 1), "UP": K(15, 2), "DOWN": K(15, 3), "RIT": K(15, 4), "⊿TX": K(15, 5),
              "CLEAR": K(15, 6), "SPLIT": K(15, 7), "MIC DN": K(17, 6), "MIC UP": K(17, 7)},
        knobs={"MAIN": FrontCount(24, 2), "PBT_IN": FrontCount(27), "PBT_OUT": FrontCount(28),
               "MULTI": FrontCount(29), "AF": FrontLevel(30), "RF_SQL": FrontLevel(31)},
        knob_push={"MULTI": K(16, 2), "PBT_IN": K(16, 3)},
        touch=FrontTouch(19, 20), power_key=WakeKey(),
        power_on=power_at_standby,
        boot_steps=2_400_000_000, tx_state=(0x203903F0, 0xFF), off_state=(0x2039030F, 2))


def _ic9700() -> Spec:
    from emu_unicorn import board_run
    from tools.rza1h.board9700 import Bus9700
    K = FrontKey
    return Spec(
        name="ic9700", title="IC-9700",
        make=lambda flash, c: board_run.machine(flash, Bus9700, c),
        eeprom=Eeprom(lambda bus: bus.riic[0].targets, range(0x50, 0x54)),
        # TRANSMIT (13.0) and 16.0 are not offered
        keys={"CALL/DR": K(13, 1), "VOX": K(13, 2), "MENU": K(13, 3), "FUNCTION": K(13, 4), "M.SCOPE": K(13, 5),
              "QUICK": K(13, 6), "XFC": K(13, 7), "P.AMP": K(14, 0), "NOTCH": K(14, 1), "NB": K(14, 2), "NR": K(14, 3),
              "EXIT": K(14, 4), "SPEECH": K(14, 5), "AUTOTUNE": K(14, 6), "MPAD": K(14, 7), "SCAN": K(15, 0),
              "TONE": K(15, 1), "A/B": K(15, 2), "V/M": K(15, 3), "SPLIT": K(15, 4), "RIT": K(15, 5), "KHZ": K(15, 6),
              "PBT": K(15, 7), "MIC DN": K(17, 6), "MIC UP": K(17, 7)},
        knobs={"MAIN": FrontCount(24, 2), "MULTI": FrontCount(27), "MAIN_AF": FrontLevel(28), "MAIN_RF_SQL": FrontLevel(29),
               "SUB_AF": FrontLevel(30), "SUB_RF_SQL": FrontLevel(31)},
        knob_push={"MULTI": K(16, 2), "MAIN_AF": K(16, 3), "SUB_AF": K(16, 4)},
        touch=FrontTouch(19, 20), power_key=WakeKey(), power_on=power_at_standby,
        # the lamps the program asks of the front CPU (its image at 0x20479FFC, byte 1): bit 2 = the red one
        tx_state=(0x20479FFD, 1 << 2), boot_steps=3_000_000_000, off_state="asleep", caps=frozenset({"dv", "lan", "sub_receiver", "gps_jack"}))


class _Specs(dict):
    """The specs by name, made on first use (each imports its radio's machine)."""
    MAKERS = {"ic705": _ic705, "ic7300": _ic7300, "ic9700": _ic9700}

    def __missing__(self, k):
        self[k] = s = self.MAKERS[k]()
        return s

    def _all(self):
        for k in self.MAKERS:
            self[k]
        return self

    def __iter__(self):
        return builtins.iter(self.MAKERS)

    def items(self):
        self._all()
        return dict.items(self)

    def values(self):
        self._all()
        return dict.values(self)


SPECS = _Specs()
