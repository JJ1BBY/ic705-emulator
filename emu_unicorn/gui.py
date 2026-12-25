# SPDX-License-Identifier: GPL-2.0-only
"""A window for the emulator: the radio's front with its screen (click = touch), keys and knobs.

    .venv/Scripts/python -m emu_unicorn.gui [FIRMWARE] (--load SNAPSHOT | --eeprom IMAGE)

FIRMWARE is a radio's flash image or its update file (DAT); without one the window asks for it. Which
radio it is for is told from its contents, and the window takes that radio's body and emulator:
Firmware > Open... changes both while the window stays open. A file that is not understood is an error,
never taken for some radio.

One window for every radio. What a radio looks like and is called, and the window's own files for it, is in
emu_unicorn/gui_panels/<radio>.toml (drawn by emu_unicorn/gui_body.py); where its keys, knobs and screen go
in the machine is emu_unicorn/radio.py's; emu_unicorn/gui_firmware.py makes the machine from the files.

Mouse: press and hold a key or the screen as long as you like; long presses work. Knobs and
the main dial: dragging round them or the wheel turns them, a click pushes
them. Settings menu: the GPS model's time from this PC's clock and its
position from the Windows location service or typed by hand (kept in
work/emu_gui.json; the radio takes both from the GPS sentences; radios with a GPS), and keeping
the emulated radio's SET items between runs (its EEPROM image goes to
work/emu_gui_eeprom.bin when the machine is switched off, reset, changed or the window
closed, and is loaded at the next cold boot instead of --eeprom's file; each radio has its own
files, Board.settings and the others).
Speed: 1x holds the emulated clock to the PC's (where the PC is fast enough),
or fastest. "Long press" also makes one click on the screen a touch of 1 s. The emulation runs in a worker thread; all model changes are queued
and applied between slices.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from pathlib import Path

import numpy as np
from PIL import Image, ImageTk

from emu_unicorn import gui_firmware, radio, unicorn_select
from emu_unicorn.gui_body import LCD, Body, Panel, PanelError
from emu_unicorn.gui_firmware import FirmwareError, Source
from emu_unicorn.run import UnicornMachine
from tools.rza1h import display

W, H = LCD
SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)    # window pixels per pixel of the radio's screen
ROOM = (40, 240)                   # what the desktop, the title, the menu and the controls take of the PC's screen
NOTICE_ROOM = 44                   # and the notice about a slow Unicorn, when there is one
SLICE = 2_000_000                  # instructions between input/screen updates
P0_HZ = radio.P0_HZ                # bus.ticks per second
KNOB_HOLD_MS = 300                 # real ms a knob is held still before its push goes down
# the PC's position from the Windows location service (System.Device, Windows PowerShell)
PC_LOCATION = ("Add-Type -AssemblyName System.Device; $w = New-Object System.Device.Location.GeoCoordinateWatcher; "
               "$w.Start(); $n = 0; while (($w.Status -ne 'Ready') -and ($n -lt 100)) { Start-Sleep -Milliseconds 100; $n++ }; "
               "$c = $w.Position.Location; if ($c.IsUnknown) { exit 1 }; "
               "'{0} {1}' -f $c.Latitude.ToString([cultureinfo]::InvariantCulture), "
               "$c.Longitude.ToString([cultureinfo]::InvariantCulture)")
# Clicks on the screen and key presses are queued and given to the machine one after another by
# the worker (InputQueue), each pressed for at least HOLD and with GAP between two of them, so that
# none is lost and two quick clicks never run into one. Measured on the emulator (a module that
# logs every tap it gets): a touch is seen from 30 ms of emulated time (20 ms: never), and two
# touches need 60 ms between them (40 ms: one touch: the firmware keeps the touch state about 50 ms
# after the finger is up); front keys were seen with 30 ms between presses. Used with a margin:
TOUCH_HOLD, TOUCH_GAP = 0.060, 0.120   # emulated seconds
KEY_HOLD, KEY_GAP = 0.15, 0.060

DRAG_DEG = {"MAIN": 6.0}           # degrees of drag for one step of a dial (others: 20)


class Board:
    """A radio in this window: its panel's names joined to emu_unicorn/radio.py's keys and knobs, and the
    window's own files for it. A name on the panel that radio.py does not have is an error, unless the
    panel says the key is only drawn. A radio with something more has a class of its own
    (gui_firmware.BOARDS)."""

    def __init__(self, panel: Panel, spec):
        w = panel.data["window"]
        self.panel, self.spec = panel, spec
        self.name, self.label = panel.id, panel.name
        work = Path("work")
        self.eeprom_kept = work / f"{w['files']}_eeprom.bin"    # the emulated radio's settings, when kept
        self.flash_kept = work / f"{w['files']}_flash.bin"      # its flash, when kept (the opening picture is in it)
        self.sd_card = work / f"{w['files']}_sd.img"            # this window's own SD card image
        self.settings = work / f"{w['files']}.json"             # this window's own settings (work/ is not in Git)
        self.card_folder = w["card_folder"]
        self.opening_pictures = Path(w["opening_pictures"]) if "opening_pictures" in w else None    # None: no such menu
        self.long_press, self.quiet_boot = w["long_press"], w.get("quiet_boot", False)
        self.off_ends_in_reset = w.get("off_ends_in_reset", False)
        self.gps = "gps" in spec.caps                           # a GPS model: the Settings menu's GPS items
        self.usual = {k: Path(v) for k, v in w["images"].items()}      # used when an option does not name one
        drawn_only = set(w["drawn_only"])
        self.keys = {k["id"]: None if k["id"] in drawn_only else ("power", "POWER") if k["id"] == "POWER" else ("key", k["id"])
                     for k in panel.data["keys"]}
        self.pushes = {k: ("push", k) if k in spec.knob_push else None for k in panel.dials}
        self.outside = (w["outside"]["heading"], [(label, "key", name) for label, name in w["outside"]["keys"]])
        used = {v[1] for v in self.keys.values() if v and v[0] == "key"} | {name for _, _, name in self.outside[1]}
        wrong = [f"key {n}" for n in sorted(used - set(spec.keys))] + [f"key {n}" for n in sorted(drawn_only - set(self.keys))] \
            + [f"key {n} (drawn only, yet the machine has it)" for n in sorted(drawn_only & set(spec.keys))] \
            + [f"knob {n}" for n in sorted(panel.dials ^ set(spec.knobs))] \
            + [f"image {n}" for n in sorted(set(self.usual) ^ ({"eeprom"} | set(spec.needs)))]
        if wrong:
            raise PanelError(f"{panel.id}.toml and the {spec.title} of radio.py do not agree about: {', '.join(wrong)}")

    # -- making the machine (gui_firmware.Source) ---------------------------------
    def add_arguments(self, ap) -> None:
        ap.add_argument("--load", type=Path, help="start from a snapshot (fast)")
        ap.add_argument("--eeprom", type=Path, help="cold boot with this EEPROM image")
        ap.add_argument("--sd", type=Path, help="SD card image (created as a 4 GiB FAT32 card if missing)")
        for name in self.spec.needs:
            ap.add_argument(f"--{name}", type=Path, help=f"the {self.label}'s {name} image")

    def machine(self, flash: bytes) -> radio.Radio:
        return radio.Radio(self.spec, self.spec.make(flash, None))

    def attach(self, r, source) -> None:
        """What else the machine needs before its SD card (source: gui_firmware.Source)."""
        for name, put in self.spec.needs.items():
            put(r.m, source.image(name))

    def sub_switch(self, args):
        """(instructions after power-on, fn(m)) for something put in while it runs, or None."""
        return None

    # -- while it runs (the emulator's thread) ------------------------------------
    def press(self, r, kind, name) -> None:
        self._key(r, kind, name, True)

    def release(self, r, kind, name) -> None:
        self._key(r, kind, name, False)

    @staticmethod
    def _key(r, kind, name, down: bool) -> None:
        if kind == "power":
            r.power(down)
        elif kind == "push":
            r.knob_push(name, down)
        else:
            r.key(name, down)

    def turn(self, r, dial: str, steps: int) -> None:
        r.turn(dial, steps)

    def touch(self, r, x: int, y: int, down: bool) -> None:
        r.touch(x, y, down)

    def status_suffix(self, r) -> str:
        tx = r.tx_state()
        return ", switched off" if r.is_off() else f", transmit state {tx} (emulated only)" if tx else ""

    def lamps(self, r) -> dict:
        """The colours of the panel's lamps (None: dark)."""
        if r.is_off():
            return {}
        return {"power": "#30d040", "rx": "#e03030" if r.tx_state() else "#30d040"}

    def apply_gps(self, r, fix, pos, sync_time) -> None:
        g = r.m.bus.gps
        g.fix = fix
        if pos:
            g.lat, g.lon = float(pos[0]), float(pos[1])
        if sync_time:
            now = datetime.datetime.now(datetime.timezone.utc)
            g.date = (now.day, now.month, now.year % 100)
            g.start_seconds = now.hour * 3600 + now.minute * 60 + now.second - g.seconds


def slow_notice() -> str | None:
    """What the window says all the time while it runs on the Unicorn from PyPI, without our patches
    (emu_unicorn/unicorn_select.py): it is slower, and its floating point can go wrong, because the
    firmware's threads share those registers. None with the patched one, or one named by its folder."""
    if unicorn_select.kind != "pip":
        return None
    return ("Running on the slow version of Unicorn: calculations can be wrong. "
            "The patched one: emu_unicorn/unicorn-patches/README.md\n"
            "遅い版で動いています。計算が違うことがあります。")


def read_settings(board: Board) -> dict:
    """This window's settings for a radio ({} when none were saved)."""
    try:
        saved = json.loads(board.settings.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def frame(m: UnicornMachine) -> Image.Image | None:
    """The visible GR2 layer as an image (RGB565 only), or None. Only GR2: service,
    bootcheck and the tests blend GR3 over it themselves (display.overlay); the window uses
    shown()."""
    lay = display.layer(m.bus._get, "GR2")
    if not lay.configured or lay.fmt != 0:
        return None
    return Image.fromarray(_gr2(m, lay), "RGB")


def _gr2(m: UnicornMachine, lay) -> np.ndarray:
    raw = bytes(m.uc.mem_read(lay.base, lay.line_offset * lay.lines))
    a = np.frombuffer(raw, dtype="<u2").reshape(lay.lines, lay.line_offset // 2)[:, :lay.width]
    rgb = np.empty(a.shape + (3,), dtype=np.uint8)
    rgb[..., 0] = (a >> 11 & 31) * 255 // 31
    rgb[..., 1] = (a >> 5 & 63) * 255 // 63
    rgb[..., 2] = (a & 31) * 255 // 31
    return rgb


def shown(m: UnicornMachine) -> Image.Image | None:
    """What the radio's screen shows: GR2 with the modules' layer GR3 (the module list, the
    modules' own screens) blended over it as the controller does (2026-12-18: the window showed
    GR2 only, so the module list was invisible and held the touches)."""
    lay = display.layer(m.bus._get, "GR2")
    if not lay.configured or lay.fmt != 0:
        return None
    rgb = _gr2(m, lay)
    out = overlay_gr3(m, rgb)
    if out is None:                       # a case the quick way does not cover: the exact (slow) one
        return display.overlay(Image.fromarray(rgb, "RGB"), m.bus._get,
                               lambda ad, n: bytes(m.uc.mem_read(ad, n)))
    return Image.fromarray(out, "RGB")


def overlay_gr3(m: UnicornMachine, rgb: np.ndarray) -> np.ndarray | None:
    """tools.rza1h.display.overlay (GR3 over GR2) with numpy, fast enough for every frame of the
    window (2026-12-18: without GR3 the window showed neither the module list nor a module's
    screen, and the hidden list kept the touches). The same rules; None when the frame buffer is not
    read (display.overlay draws its stripes then)."""
    get = m.bus._get
    r = display.LAYERS["GR3"]
    sel = get(r + 0x20, 4) & 3
    if sel < 2:
        return rgb
    lay = display.layer(get, "GR3")
    if not lay.configured or lay.fmt not in display.CLUT_BITS:
        return rgb
    flm_rd, flm1 = get(r + 0x04, 4), get(r + 0x08, 4)
    if not flm_rd & 1 or (flm1 >> 8 & 3) != 1:
        return None
    loop = (get(r + 0x18, 4) & 0x7FF) + 1
    order = display.read_order(get(r + 0x1C, 4) >> 10 & 7)
    bits = display.CLUT_BITS[lay.fmt]
    ab2, ab3 = get(r + 0x24, 4), get(r + 0x28, 4)
    low = display.LAYERS["GR2"]
    lab2, lab3 = get(low + 0x24, 4), get(low + 0x28, 4)
    y0 = ((ab2 >> 16) & 0x7FF) - ((lab2 >> 16) & 0x7FF)
    x0 = ((ab3 >> 16) & 0x7FF) - ((lab3 >> 16) & 0x7FF)
    h, w = min(ab2 & 0x7FF, lay.lines), min(ab3 & 0x7FF, lay.width)
    if h <= 0 or w <= 0:
        return rgb
    vdc = getattr(getattr(get, "__self__", None), "vdc5", None)
    shown = vdc.shown_clut("GR3") if vdc is not None and hasattr(vdc, "shown_clut") else None
    if bits == 1:
        agbr = [get(r + 0x44, 4), get(r + 0x48, 4)]
        clut = [(c & 0xFF000000) | (c & 0xFF) << 16 | (c >> 16 & 0xFF) << 8 | (c >> 8 & 0xFF) for c in agbr]
    elif shown is not None:
        clut = list(shown[:1 << bits])
    else:
        clut = [get(display.CLUT_TABLES["GR3"] + 4 * i, 4) for i in range(1 << bits)]
    clut_a = np.array(clut, dtype=np.uint32)
    nbytes = ((w * bits + 7) // 8 + 7) & ~7
    nl = min(h, loop)
    block = np.frombuffer(bytes(m.uc.mem_read(lay.base, lay.line_offset * (nl - 1) + nbytes)), dtype=np.uint8)
    lines = np.stack([block[k * lay.line_offset:k * lay.line_offset + nbytes] for k in range(nl)])
    lines = lines.reshape(nl, -1, 8)[:, :, order].reshape(nl, -1)          # the read order in each 8 bytes
    if bits == 8:
        idx = lines[:, :w].astype(np.intp)
    else:
        b = np.unpackbits(lines, axis=1)[:, :w * bits].reshape(nl, w, bits)  # the top bit is the left pixel
        idx = (b * (1 << np.arange(bits - 1, -1, -1, dtype=np.uint8))).sum(axis=2).astype(np.intp)
    idx = idx[np.arange(h) % nl]
    c = clut_a[idx]
    alpha = (c >> 24 & 0xFF).astype(np.int32) if sel == 3 else np.full(c.shape, 255, np.int32)
    src = np.stack([(c >> 16 & 0xFF), (c >> 8 & 0xFF), (c & 0xFF)], axis=-1).astype(np.int32)
    out = rgb.copy()
    H, W = out.shape[:2]
    ys, xs = max(0, -y0), max(0, -x0)
    ye, xe = min(h, H - y0), min(w, W - x0)
    if ye <= ys or xe <= xs:
        return out
    a = alpha[ys:ye, xs:xe, None]
    dst = out[y0 + ys:y0 + ye, x0 + xs:x0 + xe].astype(np.int32)
    blend = (src[ys:ye, xs:xe] * a + dst * (255 - a)) // 255
    out[y0 + ys:y0 + ye, x0 + xs:x0 + xe] = np.where(a > 0, blend, dst).astype(np.uint8)
    return out


class Emulator(threading.Thread):
    def __init__(self, source: Source):
        super().__init__(daemon=True)
        self.source = source
        self.actions: queue.Queue = queue.Queue()
        self.frames: queue.Queue = queue.Queue(maxsize=1)
        self.running = threading.Event()
        self.stop = False
        self.go = threading.Event()     # cleared while a front is drawn (resting())
        self.go.set()
        self.r: radio.Radio | None = None
        self.lamps: dict = {}           # the panel's lamps, read by the emulator's thread
        self.status = "off"
        self.timed: list = []           # (bus tick, action), run between slices
        self.last_shown: bytes | None = None      # the picture the window has: the same one is not sent again
        self.boot_from: int | None = None         # Board.quiet_boot: the program boots since this step count
        self.switched = False           # Source.sub_switch is done
        self.use_settings(read_settings(source.board))

    @property
    def board(self) -> Board:
        return self.source.board

    @property
    def m(self):
        r = self.r
        return r.m if r is not None else None

    def takes_keys(self) -> bool:
        """False while the program boots, for a radio that reads key combinations then."""
        return self.boot_from is None or self.m.steps_done - self.boot_from >= self.board.spec.boot_steps

    def use_settings(self, saved: dict) -> None:
        self.realtime = saved.get("speed", "1x") != "max"       # hold the emulated clock to the PC's (1x), or run flat out
        self.keep_eeprom = bool(saved.get("keep_eeprom", False))    # the EEPROM image is written when the machine goes
        self.use_card = bool(saved.get("card", False))              # this window's card image is in the slot

    @contextlib.contextmanager
    def resting(self):
        """The machine stands still between two slices: drawing a front beside it took 7.3 s instead of
        0.8 s (thousands of short drawing calls, each waiting its turn for the interpreter)."""
        self.go.clear()
        try:
            yield
        finally:
            self.go.set()

    def do(self, fn) -> None:
        self.actions.put(fn)

    def at(self, tick: int, fn) -> None:
        """Run fn (in the worker) once the emulated clock reaches `tick`."""
        self.timed.append((tick, fn))

    def power_on(self) -> None:
        self._start(self.source.make(self.keep_eeprom, self.use_card))

    def wake(self) -> None:
        """POWER on a radio that is switched off and wakes by a reset (Board.off_ends_in_reset): a new machine with
        the settings, the flash and the card of the one that slept; its RAM is gone, as the radio's is."""
        old = self.r
        was, began = (old.eeprom_image(), old.flash_image()), getattr(old.m, "flash_at_start", None)
        del old
        self.power_off()                # first: the card's image is open in the old machine
        r = self.source.make(self.keep_eeprom, self.use_card, was)
        if began is not None:
            r.m.flash_at_start = began  # what save_eeprom() compares with
        self._start(r)

    def _start(self, r) -> None:
        self.r = r
        self.start_steps = r.m.steps_done
        self.boot_from = r.m.steps_done if self.board.quiet_boot and self.source.cold else None
        self.switched = False
        self.last_shown = None
        self.running.set()

    def change(self, source: Source) -> None:
        """Another firmware, of this radio or another: its machine takes the running one's place. When
        that machine cannot be made the exception goes to the caller and the old one runs on."""
        saved = read_settings(source.board)
        self.save_eeprom()              # first: the same radio's new machine starts from it
        r = source.make(bool(saved.get("keep_eeprom", False)), bool(saved.get("card", False)))
        self.keep_eeprom = False        # just saved
        self.power_off()
        self.source = source
        self.use_settings(saved)
        self._start(r)

    def save_eeprom(self) -> None:
        """The emulated EEPROM (where the firmware keeps the SET items) to a file
        of this window's own; --eeprom's file is never written."""
        if self.keep_eeprom and self.m is not None:
            image = self.r.eeprom_image()
            try:
                self.board.eeprom_kept.parent.mkdir(exist_ok=True)
                self.board.eeprom_kept.write_bytes(image)
                # the flash too, when the firmware wrote to it (the opening picture, 0xFC0000-0xFFFFFF)
                now = self.r.flash_image()
                if now != getattr(self.m, "flash_at_start", now):
                    self.source.keep_flash(now)
                    self.m.flash_at_start = now
            except OSError:
                pass

    def card_job(self, job, restart: bool = True) -> str:
        """Run job(fs) on this window's card image (made if missing) and return its note. With
        `restart` the machine is switched off first and on again afterwards with the card in:
        the firmware keeps parts of the card in RAM, so the card must not change under it."""
        from tools.rza1h.fat32 import Fat32
        from tools.rza1h.sdhi import open_image
        was_on = self.m is not None
        if restart:
            self.power_off()
        card = self.board.sd_card
        new = not card.exists()
        card.parent.mkdir(exist_ok=True)
        img = open_image(str(card), 4 * 1024 ** 3)
        try:
            note = job(Fat32.format(img) if new else Fat32.open(img))
            img.flush()
        finally:
            img.close()
        if restart:
            self.use_card = True
            if was_on:
                self.power_on()
        return note

    def load_pictures(self, folder: Path) -> str:
        """Copy the .bmp files of `folder` into <card folder>/OpeningPicture of this window's card image
        (made if missing), with the machine off, then power on with the card in. Returns a note."""
        from tools.rza1h.fat32 import Fat32
        from tools.rza1h.sdhi import open_image
        was_on = self.m is not None
        self.power_off()
        card = self.board.sd_card
        new = not card.exists()
        card.parent.mkdir(exist_ok=True)
        img = open_image(str(card), 4 * 1024 ** 3)
        fs = Fat32.format(img) if new else Fat32.open(img)
        added = skipped = 0
        for f in sorted(folder.glob("*.bmp")):
            try:
                fs.write_file(self.board.card_folder + "/OpeningPicture/" + f.name, f.read_bytes())
                added += 1
            except FileExistsError:
                skipped += 1
        img.flush()
        img.close()
        self.use_card = True
        if was_on:
            self.power_on()
        return f"card: {added} pictures copied" + (f", {skipped} already there" if skipped else "")

    def power_off(self) -> None:
        self.save_eeprom()
        self.running.clear()
        self.r = None
        self.lamps = {}
        self.timed.clear()              # releases still due belong to the machine that is gone
        self.status = "off"

    def run(self) -> None:
        last_frame, t0, s0 = 0.0, time.time(), 0
        pace = None                     # (wall time, bus tick) the 1x pace is counted from
        while not self.stop:
            self.go.wait()
            while not self.actions.empty():
                try:
                    self.actions.get()()
                except Exception as e:  # a file gone, a card that is full: say so, and keep the window alive
                    self.status = f"error: {e}"
                    traceback.print_exc()
            radio_, m = self.r, self.m
            if m is not None and self.timed:
                due = [t for t in self.timed if t[0] <= m.bus.ticks]
                self.timed = [t for t in self.timed if t[0] > m.bus.ticks]
                for _, fn in sorted(due, key=lambda t: t[0]):
                    fn()
            if not self.running.is_set() or m is None:
                time.sleep(0.05)
                pace = None
                continue
            ran = m.steps_done - self.start_steps
            if self.board.quiet_boot and radio_.is_off():
                self.boot_from = m.steps_done            # it boots from here when POWER wakes it
            later = self.source.sub_switch              # (instructions, fn(m)), at every power-on
            if later and not self.switched and ran >= later[0]:
                self.switched = True
                self.status = "switching to the real sub-CPU"
                later[1](m)
                pace = None
            r = radio_.run(SLICE)
            # records the machine keeps for analysis tools (compare.py), never read
            # here: every exception taken (about 31,000 a second, 4 MB) and every DMA transfer.
            # Unemptied they grew the window by 4 MB a second (2026-12-18: 4.5 GB in 12 minutes)
            m.exceptions.clear()
            tr = getattr(getattr(m.bus, "dmac", None), "transfers", None)
            if tr is not None:
                tr.clear()
            if self.realtime:
                wall = time.perf_counter()
                if pace is None or pace[2] is not m:
                    pace = (wall, m.bus.ticks, m)
                ahead = (m.bus.ticks - pace[1]) / P0_HZ - (wall - pace[0])
                if ahead > 0:
                    time.sleep(min(ahead, 0.1))
                elif ahead < -0.2:              # the PC cannot keep up here: no debt to run off later
                    pace = (wall, m.bus.ticks, m)
            else:
                pace = None
            if r["status"] != "step limit":
                self.status = f"stopped: {r['status']} at 0x{r['pc']:08x}"
                self.running.clear()
            now = time.time()
            if now - last_frame > 0.1:
                off = radio_.is_off()
                img = Image.new("RGB", LCD) if off else shown(m)     # switched off: the radio's screen is dark
                pixels = img.tobytes() if img is not None else None
                if pixels is not None and pixels != self.last_shown:
                    self.last_shown = pixels
                    try:
                        self.frames.get_nowait()
                    except queue.Empty:
                        pass
                    self.frames.put(img)
                rate = (m.steps_done - s0) / max(1e-6, now - t0) if s0 else 0
                t0, s0, last_frame = now, m.steps_done, now
                emu_s = m.bus.ticks / P0_HZ
                speed = rate / (P0_HZ * UnicornMachine.INSNS_PER_TICK)
                self.status = (f"{m.steps_done / 1e9:.2f} G instructions, emulated {emu_s:.1f} s, "
                               f"{rate / 1e6:.1f} M/s ({speed:.2f}x)"
                               + self.board.status_suffix(radio_))
                self.lamps = self.board.lamps(radio_)


class InputQueue:
    """Presses (keys or the touch screen) waiting to be given to the machine, run by the worker:
    one is down at a time; it goes up when the mouse is up and it has been down for `hold` (or
    the board's long press in long-press mode), and the next goes down `gap` later. Every press and release is
    kept in order: a click made while the emulation is slow (or busy) is late, never lost, and two
    quick clicks stay two. `down(r, kind, data)`, `up(r, kind, data)` and `move` act on the radio.
    The queue is for one board: another radio's machine, or a new one of the same radio, gets nothing
    that was meant for the last."""

    STEP = int(0.002 * P0_HZ)           # how often a waiting queue is looked at (bus ticks)

    def __init__(self, emu, board, hold: float, gap: float, down, up, move=None):
        self.emu, self.board, self.hold, self.gap = emu, board, hold, gap
        self.down_fn, self.up_fn, self.move_fn = down, up, move
        self.bus = None
        self.forget()

    def forget(self) -> None:
        self.q: list = []               # [kind, data, mouse up, long press]
        self.cur = None
        self.since = self.free_at = 0
        self.armed = False

    def machine(self):
        """The radio the presses are for, or None; whatever waited for an earlier machine is dropped."""
        r = self.emu.r if self.emu.board is self.board else None
        bus = r.m.bus if r is not None else None
        if bus is not self.bus:
            self.bus = bus
            self.forget()
        return r

    def _arm(self, r) -> None:
        if not self.armed:
            self.armed = True
            self.emu.at(r.m.bus.ticks + self.STEP, self._tick)

    def _tick(self) -> None:
        r = self.machine()
        self.armed = False
        if r is None:
            return
        now = r.m.bus.ticks
        if self.cur is not None:
            kind, data, up, long_press = self.cur
            if (up or long_press) and now >= self.since + int((self.board.long_press if long_press else self.hold) * P0_HZ):
                self.up_fn(r, kind, data)
                self.cur = None
                self.free_at = now + int(self.gap * P0_HZ)
        if self.cur is None and self.q and now >= self.free_at:
            self.cur = self.q.pop(0)
            self.since = now
            self.down_fn(r, *self.cur[:2])
        if self.cur is not None or self.q:
            self._arm(r)

    # called in the worker (through Emulator.do)
    def press(self, kind, data, long_press: bool = False) -> None:
        r = self.machine()
        if r is not None:
            self.q.append([kind, data, False, long_press])
            self._arm(r)

    def release(self) -> None:
        r = self.machine()
        for c in ([self.cur] if self.cur is not None else []) + self.q:   # the oldest still down
            if not c[2]:
                c[2] = True
                self._arm(r)
                break

    def move(self, data) -> None:
        """The finger moves (dragging): only while the press is the one down and nothing waits."""
        r = self.machine()
        if self.cur is not None and not self.cur[2] and not self.q and self.move_fn:
            self.cur[1] = data
            self.move_fn(r, self.cur[0], data)


def input_queues(emu, board) -> tuple[InputQueue, InputQueue]:
    """(the touch screen's, the keys')"""
    def touch(r, kind, xy):
        board.touch(r, *xy, True)
    return (InputQueue(emu, board, TOUCH_HOLD, TOUCH_GAP, touch, lambda r, kind, xy: board.touch(r, *xy, False), touch),
            InputQueue(emu, board, KEY_HOLD, KEY_GAP, board.press, board.release))


class Window:
    BG = "#202020"

    def __init__(self, root: tk.Tk, emu: Emulator, body: Body, scale: float | None = None):
        """scale: window pixels per pixel of the radio's screen, None = what fits this PC's screen."""
        self.root, self.emu, self.scale = root, emu, scale
        root.configure(bg=self.BG)
        self.btn = dict(bg="#3a3c40", fg="white", activebackground="#5a5d62", activeforeground="white",
                        relief="raised", bd=2, font=("Segoe UI", 8))
        self.inbox: queue.Queue = queue.Queue()     # calls for the window's thread, made by the others
        self.panel = self.outside = self.bar = self.board = None
        self.marks: dict = {}
        self.loading = False
        self.note = ""
        # above the radio, and nothing closes it: another radio, another size and a reset leave it there
        text = slow_notice()
        self.notice = tk.Label(root, text=text, bg="#f0b429", fg="#1a1a1a", font=("Yu Gothic UI", 9, "bold"),
                               justify="left", anchor="w", padx=10, pady=3) if text else None
        if self.notice is not None:
            self.notice.grid(row=0, column=0, sticky="we")
        ctl = tk.Frame(root, bg=self.BG)
        ctl.grid(row=3, column=0, sticky="we", padx=6, pady=4)
        tk.Button(ctl, text="Emulator on/off", command=self.toggle, width=14, **self.btn).pack(side="left", padx=2)
        tk.Button(ctl, text="Reset", command=self.reset, width=8, **self.btn).pack(side="left", padx=2)
        self.long = tk.BooleanVar(value=False)
        self.long_box = tk.Checkbutton(ctl, variable=self.long,
                                       bg=self.BG, fg="white", selectcolor="#3a3a3a", activebackground=self.BG,
                                       activeforeground="white")
        self.long_box.pack(side="left", padx=6)
        tk.Label(ctl, text="knobs: drag round or wheel = turn, click = push", bg=self.BG, fg="#808080").pack(side="left", padx=6)
        # the status line has its own row and asks for no width (width=1, stretched): its text
        # changes length all the time, and must never resize the window or move the panel
        self.status = tk.Label(root, text="", bg=self.BG, fg="#c0c0c0", anchor="w", width=1)
        self.status.grid(row=4, column=0, sticky="we", padx=10, pady=(0, 4))
        root.resizable(False, False)
        root.bind_all("<MouseWheel>", self.wheel)          # wherever the focus is
        self.ticks = 0
        self.show(emu.board, body)
        root.after(50, self.tick)

    # -- the radio in the window ----------------------------------------------------
    def show(self, board: Board, body: Body) -> None:
        """Put a radio's front in the window, in place of the one there."""
        angles = {i: k["angle"] for i, k in self.marks.items()} if board is self.board else {}   # another size only
        self.board, self.body = board, body
        for w in (self.panel, self.outside):
            if w is not None:
                w.destroy()
        self.touches, self.key_presses = input_queues(self.emu, board)
        self.root.title(f"{board.label} emulator")
        self.long_box.configure(text=f"Long press ({board.long_press:g} s emulated)")
        self.panel = c = tk.Canvas(self.root, width=body.size[0], height=body.size[1], bg=self.BG, highlightthickness=0)
        c.grid(row=1, column=0, padx=8, pady=8)
        self.pictures: dict = {}                           # Tk pictures in use, by what they show
        c.create_image(0, 0, anchor="nw", image=self.picture("front", body.image))
        self.lamp_items = {i: c.create_image(l.x, l.y, anchor="nw") for i, l in body.lamps.items()}
        self.lamp_shown: dict = {}
        self.marks = {}
        for k in sorted(body.knobs.values(), key=lambda k: -k.r):
            self.marks[k.id] = dict(item=c.create_image(0, 0, image=self.picture(("mark", k.id), k.mark)),
                                    angle=angles.get(k.id, -90.0))
            self.place_mark(k.id)
        self.down_item = c.create_image(0, 0, anchor="nw", state="hidden")
        self.held = None                                   # ("key", id) or ("knob", id) under the mouse button
        x, y, w, h = body.screen
        self.canvas = tk.Canvas(c, width=w, height=h, bg="black", highlightthickness=0)
        c.create_window(x, y, window=self.canvas, anchor="nw")
        self.image_id = self.canvas.create_image(0, 0, anchor="nw")
        self.photo = None
        self.canvas.bind("<ButtonPress-1>", self.touch)
        self.canvas.bind("<B1-Motion>", self.touch)
        self.canvas.bind("<ButtonRelease-1>", self.untouch)
        c.bind("<ButtonPress-1>", self.mouse_down)
        c.bind("<B1-Motion>", self.mouse_move)
        c.bind("<ButtonRelease-1>", self.mouse_up)
        # outside the radio: the board's own controls (a microphone's keys)
        self.outside = f = tk.Frame(self.root, bg=self.BG)
        f.grid(row=2, column=0, pady=2)
        heading, controls = board.outside
        tk.Label(f, text=heading, bg=self.BG, fg="#c0c0c0").pack(side="left", padx=4)
        for label, kind, data in controls:
            b = tk.Button(f, text=label, width=12, **self.btn)
            b.pack(side="left", padx=2)
            b.bind("<ButtonPress-1>", lambda e, k=kind, d=data: self.press(k, d))
            b.bind("<ButtonRelease-1>", lambda e, k=kind, d=data: self.release(k, d))
        self.build_menu()

    def picture(self, key, image: Image.Image) -> ImageTk.PhotoImage:
        if key not in self.pictures:
            self.pictures[key] = ImageTk.PhotoImage(image)
        return self.pictures[key]

    def hint(self, text: str) -> None:
        """A note that goes away by itself."""
        self.note = text

        def clear() -> None:
            if self.note == text:
                self.note = ""
        self.root.after(4000, clear)

    def set_lamp(self, name: str, colour: str | None) -> None:
        if name in self.lamp_items and self.lamp_shown.get(name, "") != colour:
            self.lamp_shown[name] = colour
            self.panel.itemconfigure(self.lamp_items[name],
                                     image=self.picture(("lamp", name, colour), self.body.lamps[name].image(colour)))

    # -- another firmware -------------------------------------------------------------
    def ask_firmware(self) -> None:
        path = ask_firmware_file(self.root)
        if path:
            self.open(Path(path))

    def open(self, path: Path) -> None:
        """Change to another firmware: the body and the machine change together, once the new machine is
        there. Anything wrong leaves the window as it is and says why."""
        if self.loading:
            self.note = "still loading the last one"
            return
        self.loading = True
        self.note = f"loading {path.name}..."
        screen = (self.root.winfo_screenwidth(), self.root.winfo_screenheight())

        def fail(e: Exception) -> None:
            self.loading = False
            self.note = "firmware not changed"
            messagebox.showerror("Firmware", str(e), parent=self.root)

        def work() -> None:                                # reading a DAT and drawing a body take a moment
            try:
                source = source_of(path)
                panel = source.board.panel
                with self.emu.resting():
                    body = Body(panel, self.scale or fitting_scale(panel, screen))
            except Exception as e:
                self.inbox.put(lambda e=e: fail(e))
                return

            def act() -> None:
                try:
                    self.emu.change(source)
                except Exception as e:
                    self.inbox.put(lambda e=e: fail(e))
                    return
                self.inbox.put(done)

            def done() -> None:
                self.loading = False
                self.note = f"{path.name}"
                self.show(source.board, body)
            self.emu.do(act)
        threading.Thread(target=work, daemon=True).start()

    def set_size(self) -> None:
        v = self.size.get()
        self.scale = None if v == "fit" else float(v)
        panel = self.body.panel
        screen = (self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        with self.emu.resting():
            self.show(self.board, Body(panel, self.scale or fitting_scale(panel, screen)))
        self.emu.last_shown = None                         # the new screen wants its picture

    # -- the mouse on the front ---------------------------------------------------------
    def mouse_down(self, e) -> None:
        self.held = hit = self.body.hit(e.x, e.y)
        if hit is None:
            return
        if hit[0] == "key" and self.board.keys[hit[1]] is None:
            self.held = None
            self.hint(f"{hit[1]}: drawn only (the emulator has no radio part and no transmit control)")
        elif hit[0] == "key":
            s = self.body.keys[hit[1]].pressed
            self.panel.itemconfigure(self.down_item, image=self.picture(("down", hit[1]), s.image), state="normal")
            self.panel.coords(self.down_item, s.x, s.y)
            self.press(*self.board.keys[hit[1]])
        else:
            self.knob_down(hit[1], e)

    def mouse_move(self, e) -> None:
        if self.held and self.held[0] == "knob":
            self.knob_move(self.held[1], e)

    def mouse_up(self, e) -> None:
        held, self.held = self.held, None
        if held is None:
            return
        if held[0] == "key":
            self.panel.itemconfigure(self.down_item, state="hidden")
            self.release(*self.board.keys[held[1]])
        else:
            self.knob_up(held[1])

    # -- knobs: dragging round one or the wheel turns it; a click pushes it (held still for
    # KNOB_HOLD_MS: pushed until let go)
    def place_mark(self, dial: str) -> None:
        k = self.marks[dial]
        self.panel.coords(k["item"], *self.body.knobs[dial].mark_xy(k["angle"]))

    def rotate(self, dial: str, steps: int) -> None:
        k = self.marks[dial]
        k["angle"] = (k["angle"] + steps * DRAG_DEG.get(dial, 20.0)) % 360
        self.place_mark(dial)
        self.turn(dial, steps)

    def knob_down(self, dial: str, e) -> None:
        k, at, push = self.marks[dial], self.body.knobs[dial], self.board.pushes[dial]
        k.update(last=math.degrees(math.atan2(e.y - at.y, e.x - at.x)), acc=0.0, moved=0.0, pushed=False)

        def hold():
            k["timer"] = None
            if k["moved"] < 4.0 and push is not None:
                k["pushed"] = True
                self.press(*push)
        k["timer"] = self.root.after(KNOB_HOLD_MS, hold)

    def knob_move(self, dial: str, e) -> None:
        k, at = self.marks[dial], self.body.knobs[dial]
        if k.get("pushed") or "last" not in k:
            return
        if (e.x - at.x) ** 2 + (e.y - at.y) ** 2 < 16:      # too near the centre for an angle
            return
        a = math.degrees(math.atan2(e.y - at.y, e.x - at.x))
        d = (a - k["last"] + 180) % 360 - 180               # + = clockwise on the screen = up
        k["last"] = a
        k["acc"] += d
        k["moved"] += abs(d)
        per = DRAG_DEG.get(dial, 20.0)
        steps = int(k["acc"] / per)
        if steps:
            k["acc"] -= steps * per
            self.rotate(dial, steps)

    def knob_up(self, dial: str) -> None:
        k, push = self.marks[dial], self.board.pushes[dial]
        if k.get("timer"):
            self.root.after_cancel(k["timer"])
            k["timer"] = None
        if k.get("pushed"):
            self.release(*push)
        elif k.get("moved", 0.0) < 4.0 and push is not None:   # a click: a short push
            self.press(*push)
            self.release(*push)
        k["pushed"] = False

    def wheel(self, e) -> None:
        hit = self.body.hit(self.root.winfo_pointerx() - self.panel.winfo_rootx(),
                            self.root.winfo_pointery() - self.panel.winfo_rooty())
        if hit and hit[0] == "knob":                        # a knob on another (a dual knob): the inner one
            self.rotate(hit[1], 1 if e.delta > 0 else -1)

    # -- settings: the PC's time and position, through the GPS model ----------
    def build_menu(self) -> None:
        saved = read_settings(self.board)
        self.sync_time = tk.BooleanVar(value=bool(saved.get("sync_time", False)))
        self.sync_pos = tk.BooleanVar(value=bool(saved.get("sync_pos", False)))
        self.gps_fix = tk.BooleanVar(value=bool(saved.get("gps_fix", True)))
        self.keep = tk.BooleanVar(value=bool(saved.get("keep_eeprom", False)))
        self.card = tk.BooleanVar(value=bool(saved.get("card", False)))
        self.speed = tk.StringVar(value="max" if saved.get("speed") == "max" else "1x")
        self.position = saved.get("position")              # [lat, lon] typed by hand, or None
        self.pc_position = None
        bar = tk.Menu(self.root)
        fw = tk.Menu(bar, tearoff=0)
        fw.add_command(label="Open... (a flash image or a DAT; the radio changes with it)", command=self.ask_firmware)
        bar.add_cascade(label="Firmware", menu=fw)
        m = tk.Menu(bar, tearoff=0)
        if self.board.gps:
            m.add_checkbutton(label="GPS time = this PC's clock (UTC)", variable=self.sync_time,
                              command=self.settings_changed)
            m.add_checkbutton(label="GPS position = this PC's location (Windows)", variable=self.sync_pos,
                              command=self.settings_changed)
            m.add_command(label="GPS position by hand...", command=self.ask_position)
            m.add_checkbutton(label="GPS has a fix", variable=self.gps_fix, command=self.settings_changed)
            m.add_separator()
        m.add_checkbutton(label="Keep the radio's SET items and flash between runs (files in work/)",
                          variable=self.keep, command=self.settings_changed)
        m.add_separator()
        m.add_checkbutton(label=f"SD card in the slot ({self.board.sd_card.as_posix()}; from the next power on)",
                          variable=self.card, command=self.settings_changed)
        if self.board.opening_pictures is not None:
            m.add_command(label="Copy opening pictures (.bmp) from a folder to the card...", command=self.ask_pictures)
        m.add_command(label="Copy a PC folder to the card... (the radio restarts)", command=self.ask_card_in)
        m.add_command(label="Copy the card to a PC folder...", command=self.ask_card_out)
        m.add_separator()
        m.add_radiobutton(label="Speed: 1x (the radio's own time)", variable=self.speed, value="1x",
                          command=self.settings_changed)
        m.add_radiobutton(label="Speed: fastest", variable=self.speed, value="max", command=self.settings_changed)
        bar.add_cascade(label="Settings", menu=m)
        view = tk.Menu(bar, tearoff=0)
        self.size = tk.StringVar(value="fit" if self.scale is None else str(self.scale))
        view.add_radiobutton(label="Size: what fits this screen", variable=self.size, value="fit", command=self.set_size)
        for v in SCALES:
            view.add_radiobutton(label=f"Size: {v:g}x", variable=self.size, value=str(v), command=self.set_size)
        bar.add_cascade(label="View", menu=view)
        self.root.configure(menu=bar)
        if self.bar is not None:
            self.bar.destroy()
        self.bar = bar
        if self.board.gps and self.sync_pos.get():
            self.find_pc_position()

    def settings_changed(self) -> None:
        try:
            self.board.settings.parent.mkdir(exist_ok=True)
            self.board.settings.write_text(json.dumps({"sync_time": self.sync_time.get(), "sync_pos": self.sync_pos.get(),
                                            "gps_fix": self.gps_fix.get(), "position": self.position,
                                            "keep_eeprom": self.keep.get(), "speed": self.speed.get(),
                                            "card": self.card.get()}), encoding="utf-8")
        except OSError:
            pass
        self.emu.keep_eeprom = self.keep.get()
        self.emu.use_card = self.card.get()
        self.emu.realtime = self.speed.get() != "max"
        if self.board.gps and self.sync_pos.get() and self.pc_position is None:
            self.find_pc_position()
        self.apply_gps()

    def ask_pictures(self) -> None:
        """Opening pictures (manual 13: 480 x 272, 24-bit .bmp in IC-705/OpeningPicture of the card):
        copy a folder's .bmp files to this window's card. The picture is then chosen on the radio, in
        its SD card settings (the instruction manual says how); once it is written press Reset (the
        emulated radio does not restart by itself)."""
        start = self.board.opening_pictures
        folder = filedialog.askdirectory(title="Folder with opening pictures (.bmp, 480 x 272, 24-bit)",
                                         initialdir=str(start) if start.exists() else None)
        if not folder:
            return
        self.note = "copying pictures to the card..."
        self.card.set(True)
        self.keep.set(True)             # the picture goes into the flash: without this a Reset would lose it
        self.settings_changed()

        def act():
            try:
                self.note = self.emu.load_pictures(Path(folder)) + \
                    "; now choose one in the radio's SD card settings, then Reset"
            except Exception as e:      # a full card, a name the card cannot hold, a file that is not there
                self.note = f"card: {e}"
        self.emu.do(act)

    def ask_card_in(self) -> None:
        """A PC folder, with everything in it, to the card. The folder keeps its name inside the
        card's radio folder, IC-705 for example (pick ...\\IC-705\\Voice to fill IC-705/Voice); a folder
        that is itself called so becomes the card's. Files of the same name are replaced."""
        from tools.rza1h.fat32 import copy_in
        home = self.board.card_folder
        folder = filedialog.askdirectory(title=f"PC folder to copy to the card (into {home}, or as {home})")
        if not folder:
            return
        src = Path(folder)
        where = "" if src.name.upper() == home.upper() else home
        self.note = "copying to the card..."
        self.card.set(True)
        self.settings_changed()

        def job(fs):
            done, _ = copy_in(fs, src, where)
            return f"card: {done} files copied to {(where + '/' + src.name).strip('/')}"

        def act():
            try:
                self.note = self.emu.card_job(job)
            except Exception as e:
                self.note = f"card: {e}"
        self.emu.do(act)

    def ask_card_out(self) -> None:
        """Everything on the card to a PC folder (what the radio saved: settings, screen captures,
        logs). The machine keeps running: a file the firmware is writing at this moment can come
        out incomplete."""
        from tools.rza1h.fat32 import copy_out
        if not self.board.sd_card.exists():
            self.note = "no card image yet"
            return
        folder = filedialog.askdirectory(title="PC folder to copy the card's files to")
        if not folder:
            return
        self.note = "copying from the card..."

        def act():
            try:
                self.note = self.emu.card_job(lambda fs: f"card: {copy_out(fs, '', folder)} files copied to {folder}",
                                              restart=False)
            except Exception as e:
                self.note = f"card: {e}"
        self.emu.do(act)

    def ask_position(self) -> None:
        s = simpledialog.askstring("GPS position", "latitude, longitude in degrees (+ = N, E), e.g. 35.0, 135.0",
                                   parent=self.root)
        if not s:
            return
        try:
            lat, lon = (float(v) for v in s.replace(",", " ").split())
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except ValueError:
            self.note = "position not understood"
            return
        self.position = [lat, lon]
        self.sync_pos.set(False)
        self.settings_changed()

    def find_pc_position(self) -> None:
        """Ask Windows for the PC's position (a worker thread; nothing leaves the PC)."""
        self.note = "asking Windows for the position..."

        def work():
            try:
                r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", PC_LOCATION], capture_output=True,
                                   text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                lat, lon = (float(v) for v in r.stdout.split())
                self.pc_position, self.note = (lat, lon), "position from Windows"
            except (OSError, ValueError, subprocess.SubprocessError):
                self.note = "Windows gave no position (location service off?)"
        threading.Thread(target=work, daemon=True).start()

    def apply_gps(self) -> None:
        """Put the chosen time, position and fix into the GPS model (the radio
        sets its clock and position from the GPS sentences by itself)."""
        sync_time, fix = self.sync_time.get(), self.gps_fix.get()
        pos = self.pc_position if self.sync_pos.get() else self.position

        if not self.board.gps:
            return

        board = self.board

        def act():
            r = self.emu.r
            if r is None or self.emu.board is not board:
                return
            board.apply_gps(r, fix, pos, sync_time)
        self.emu.do(act)

    def turn(self, dial: str, steps: int) -> None:
        board = self.board

        def act():
            r = self.emu.r
            if r is None or self.emu.board is not board:
                return
            board.turn(r, dial, steps)
        self.emu.do(act)

    # -- input ---------------------------------------------------------------
    def press(self, kind, data) -> None:
        """Mouse down on a key or a knob's push: queued (InputQueue); down for at least KEY_HOLD
        of emulated time, or the board's long press in long-press mode."""
        q, long_press = self.key_presses, self.long.get()   # read Tk state here, not in the worker

        def act():
            r = self.emu.r
            if kind == "power" and self.board.off_ends_in_reset and r is not None and r.is_off():
                self.emu.wake()
            elif kind == "power" or r is None or self.emu.takes_keys():
                q.press(kind, data, long_press)
            else:
                self.inbox.put(lambda: self.hint("keys work once it has booted"))
        self.emu.do(act)

    def release(self, kind, data) -> None:
        """Mouse up: the key goes up once it has been down for KEY_HOLD (InputQueue)."""
        self.emu.do(self.key_presses.release)

    def touch(self, e) -> None:
        """Mouse down on the screen: a touch, queued (at least TOUCH_HOLD, TOUCH_GAP after the last
        one; the board's long press in long-press mode); dragging moves the finger of the touch that is down."""
        x = min(W - 1, max(0, int(e.x / self.body.scale)))
        y = min(H - 1, max(0, int(e.y / self.body.scale)))
        q = self.touches
        if e.type == tk.EventType.ButtonPress:
            long_press = self.long.get()
            self.emu.do(lambda: q.press("touch", (x, y), long_press))
        else:
            self.emu.do(lambda: q.move((x, y)))

    def untouch(self, e) -> None:
        self.emu.do(self.touches.release)

    def toggle(self) -> None:
        self.emu.do(self.emu.power_off if self.emu.m else self.emu.power_on)

    def reset(self) -> None:
        self.emu.do(lambda: (self.emu.power_off(), self.emu.power_on()))

    # -- display -------------------------------------------------------------
    def tick(self) -> None:
        while not self.inbox.empty():
            self.inbox.get()()
        try:
            img = self.emu.frames.get_nowait()
        except queue.Empty:
            img = None
        on = self.emu.m is not None and self.emu.board is self.board
        if img is not None and on:
            size = self.body.screen[2:]
            if size != img.size:                            # whole steps stay sharp, others are smoothed
                img = img.resize(size, Image.NEAREST if size[0] % W == 0 else Image.BICUBIC)
            self.photo = ImageTk.PhotoImage(img)
            self.canvas.itemconfigure(self.image_id, image=self.photo)
        elif not on and self.photo is not None:
            self.photo = None
            self.canvas.itemconfigure(self.image_id, image="")
        lamps = self.emu.lamps if on else {}
        for name in self.lamp_items:
            self.set_lamp(name, lamps.get(name))
        self.ticks += 1
        if self.ticks % 20 == 0 and self.board.gps:     # about once a second: emulated time is not real time
            self.apply_gps()
        text = self.emu.status + (f"  [{self.note}]" if self.note else "")
        if text != self.status.cget("text"):
            self.status.configure(text=text)
        self.root.after(50, self.tick)


def fitting_scale(panel: Panel, screen: tuple[int, int]) -> float:
    """The largest size at which the whole radio fits the PC's screen."""
    bw, bh = panel.data["body"]["size"]
    per_mm = W / panel.data["screen"]["size"][0]
    high = screen[1] - ROOM[1] - (NOTICE_ROOM if slow_notice() else 0)
    fits = [v for v in SCALES if bw * per_mm * v <= screen[0] - ROOM[0] and bh * per_mm * v <= high]
    return max(fits, default=SCALES[0])


def ask_firmware_file(parent) -> str:
    return filedialog.askopenfilename(parent=parent, title="A radio's firmware: its flash image or its DAT",
                                      filetypes=[("Firmware", "*.dat *.bin"), ("All files", "*.*")])


def source_of(path: Path, argv: list[str] | None = None) -> Source:
    """A firmware with its radio's options (argv: from the command line; none for one chosen in the window)."""
    fw = gui_firmware.open_firmware(path)
    board = gui_firmware.board_of(fw.radio)
    ap = parser()
    board.add_arguments(ap)
    a = ap.parse_args(argv if argv is not None else [str(path)])
    if a.radio not in (None, fw.radio):
        raise FirmwareError(f"--radio {a.radio}, but {Path(path).name} is the {board.label}'s firmware")
    return Source(board, fw, a)


def parser(**kw) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0], **kw)
    ap.add_argument("flash", type=Path, nargs="?", metavar="FIRMWARE", help="flash image or DAT (asked for when left out)")
    ap.add_argument("--scale", type=float, default=SCALES[0],
                    help="window pixels per pixel of the radio's screen (default: %(default)g; View > Size changes it)")
    ap.add_argument("--radio", help="not needed; when given, a firmware for another radio is refused")
    return ap


def window(root: tk.Tk, argv: list[str]) -> tuple[Emulator, Window]:
    """The window for a command line that names a firmware, its emulator not yet started
    (emu.start(); emu.do(emu.power_on))."""
    a = every_option().parse_args(argv)
    source = source_of(a.flash, argv)
    panel = source.board.panel
    body = Body(panel, a.scale or fitting_scale(panel, (root.winfo_screenwidth(), root.winfo_screenheight())))
    emu = Emulator(source)
    return emu, Window(root, emu, body, a.scale)


def every_option() -> argparse.ArgumentParser:
    """Every radio's options together, to find the firmware among them before its radio is known."""
    ap = parser(conflict_handler="resolve")
    for name in radio.SPECS:
        gui_firmware.board_of(name).add_arguments(ap)
    return ap


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = every_option().parse_args(argv)
    root = tk.Tk()
    root.withdraw()
    if a.flash is None:
        chosen = ask_firmware_file(root)
        if not chosen:
            return 1
        argv.insert(0, chosen)
    try:
        emu, _ = window(root, argv)
    except (OSError, ValueError) as e:                 # FirmwareError and PanelError are ValueErrors
        print(f"emu_unicorn.gui: {e}", file=sys.stderr)
        messagebox.showerror("Firmware", str(e), parent=root)
        return 2
    emu.start()
    emu.do(emu.power_on)
    root.deiconify()
    root.mainloop()
    emu.do(emu.save_eeprom)                            # the window was closed
    time.sleep(0.3)
    emu.stop = True
    emu.join(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
