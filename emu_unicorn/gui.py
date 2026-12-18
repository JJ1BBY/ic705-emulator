# SPDX-License-Identifier: GPL-2.0-only
"""A window for the emulator: the screen (click = touch) and the radio's
physical keys.

    .venv/Scripts/python -m emu_unicorn.gui work/705J140.flash.bin --spi4 work/705J140/part_a.img
        (--load work/snap.bin | --eeprom work/eeprom_after_init.bin)

Key names follow the IC-705 instruction manual (front panel, "各部の名称と
機能"); which sub-CPU key bit or A/D band each one is was found by pressing
them in the emulator (notes/emulator.md item 69, notes/keys.md 2 and 6).
The right column is in the manual's order (keys 12 to 18). XFC is named by
elimination (its code has no press action). There is
no PTT: nothing here transmits, and transmit controls are left out on
purpose.

The window is laid out like the radio's front panel (manual 2-1). Mouse: press
and hold a key or the screen as long as you like; long presses work. Knobs and
the main dial: dragging round them or the wheel turns them, a click pushes
them. Settings menu: the GPS model's time from this PC's clock and its
position from the Windows location service or typed by hand (kept in
work/emu_gui.json; the radio takes both from the GPS sentences), and keeping
the emulated radio's SET items between runs (its EEPROM image goes to
work/emu_gui_eeprom.bin when the machine is switched off, reset or the window
closed, and is loaded at the next cold boot instead of --eeprom's file).
Real sub-CPU (opt-in): --subcpu puts the sub-CPU firmware (a flash image you
prepared, work/subcpu_flash.bin by default; README) on the panel link instead of the inferred model, so
the keys go through its A/D key ladders. A cold boot then boots both. With
--load a snapshot made with the sub (python -m emu_unicorn.sublink ...) brings the sub back, even without --subcpu; a snapshot
made with the inferred model gets the real sub-CPU in the model's place
(sublink.switch_in: quick, but the start-up exchange was the model's).
--subcpu --sub-switch does the same on a cold boot: the inferred model boots
the main and the real sub-CPU takes its place at the main screen (5.1e9
instructions, or the number given; again at every power-on).
Speed: 1x holds the emulated clock to the PC's (where the PC is fast enough),
or fastest. "Long press" also makes one click on the screen a touch of 1 s. The emulation runs in a worker thread; all model changes are queued
and applied between slices.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, simpledialog
from pathlib import Path

import numpy as np
from PIL import Image, ImageTk

from emu_unicorn.dials import Dials
from emu_unicorn.run import UnicornMachine, attach_spi_flash, eeprom_image, insert_sd, load_eeprom
from tools.rza1h import display

W, H = 480, 272
SLICE = 2_000_000                  # instructions between input/screen updates
P0_HZ = 32_000_000                 # bus.ticks per second (notes: P0 = 32 MHz)
LADDER_IDLE = 1023                 # A/D channels 4-6: key ladders, no key pressed
MIN_PRESS = 0.15                   # emulated seconds a click keeps a key down (debounce)
KNOB_HOLD_MS = 300                 # real ms a knob is held still before its push goes down
DRAG_DEG = {"MAIN": 6.0}           # degrees of drag for one step (other knobs: 20)
EEPROM_KEPT = Path("work/emu_gui_eeprom.bin")   # the emulated radio's settings, when kept
FLASH_KEPT = Path("work/emu_gui_flash.bin")     # the emulated flash, when kept (the opening picture is in it)
SD_CARD = Path("work/emu_gui_sd.img")           # this window's own SD card image (made by the Settings menu)
SETTINGS = Path("work/emu_gui.json")   # this window's own settings (work/ is not in Git)
# the PC's position from the Windows location service (System.Device, Windows PowerShell)
PC_LOCATION = ("Add-Type -AssemblyName System.Device; $w = New-Object System.Device.Location.GeoCoordinateWatcher; "
               "$w.Start(); $n = 0; while (($w.Status -ne 'Ready') -and ($n -lt 100)) { Start-Sleep -Milliseconds 100; $n++ }; "
               "$c = $w.Position.Location; if ($c.IsUnknown) { exit 1 }; "
               "'{0} {1}' -f $c.Latitude.ToString([cultureinfo]::InvariantCulture), "
               "$c.Longitude.ToString([cultureinfo]::InvariantCulture)")
LONG_PRESS = 1.0                   # emulated seconds for the "long press" mode (manual: about 1 s)
# Clicks on the screen and key presses are queued and given to the machine one after another by
# the worker (InputQueue), each pressed for at least HOLD and with GAP between two of them, so that
# none is lost and two quick clicks never run into one. Measured on the emulator (a module that
# logs every tap it gets): a touch is seen from 30 ms of emulated time (20 ms: never), and two
# touches need 60 ms between them (40 ms: one touch: the firmware keeps the touch state about 50 ms
# after the finger is up); front keys were seen with 30 ms between presses. Used with a margin:
TOUCH_HOLD, TOUCH_GAP = 0.060, 0.120   # emulated seconds
KEY_HOLD, KEY_GAP = MIN_PRESS, 0.060

# (label, kind, data). kind "key": (row, bit) in the sub-CPU status table
# bytes 51-52; "adc": (channel, value) while held; "power": P3_9 low while held.
# The groups follow the front panel in the manual (2-1, keys 1 to 18): the left
# column, the column right of the screen, the row under the screen (with keys 17
# and 18 at its right end), and the main dial at the right. Positions are from
# where the manual's figure puts its numbers, not measured on a radio.
LEFT = [("POWER", "power", None), ("VOX/BK-IN", "key", (0, 6)), ("CALL/DR", "key", (0, 5))]
RIGHT = [("RIT/ΔTX", "key", (0, 2)), ("XFC", "key", (1, 7)), ("M.PAD", "key", (1, 6)),
         ("SCAN", "key", (1, 5))]
BOTTOM = [("MENU", "key", (0, 3)), ("FUNCTION", "key", (0, 7)), ("M.SCOPE", "key", (1, 0)),
          ("QUICK", "key", (1, 1)), ("EXIT", "key", (1, 2))]
BOTTOM_RIGHT = [("AUTOTUNE\nRX>CS", "key", (1, 4)), ("SPEECH\nLOCK", "key", (1, 3))]
MIC = [("MIC ▲", "adc", (6, 380)), ("MIC ▼", "adc", (6, 512)),
       ("MIC A", "adc", (6, 200)), ("MIC B", "adc", (6, 100))]
# knobs: (label, dial name, the key of its push)
KNOB_PBT = ("TWIN PBT", "PBT", (0, 0))
KNOB_AF = ("AF/RF-SQL", "AF", (0, 4))
KNOB_MULTI = ("MULTI", "MULTI", (0, 1))


def frame(m: UnicornMachine) -> Image.Image | None:
    """The visible GR2 layer as an image (RGB565 only) with the GR3 layer (where modules draw:
    lists, panels, games) blended over it as the VDC5 shows it, or None. The blend is
    display.overlay_np (numpy): display.overlay does each pixel in Python, a few hundred ms a frame,
    which slowed the emulation to a few percent of 1x."""
    lay = display.layer(m.bus._get, "GR2")
    if not lay.configured or lay.fmt != 0:
        return None
    raw = bytes(m.uc.mem_read(lay.base, lay.line_offset * lay.lines))
    a = np.frombuffer(raw, dtype="<u2").reshape(lay.lines, lay.line_offset // 2)[:, :lay.width]
    rgb = np.empty(a.shape + (3,), dtype=np.uint8)
    rgb[..., 0] = (a >> 11 & 31) * 255 // 31
    rgb[..., 1] = (a >> 5 & 63) * 255 // 63
    rgb[..., 2] = (a & 31) * 255 // 31
    img = Image.fromarray(rgb, "RGB")
    try:
        return display.overlay_np(img, m.bus._get, lambda addr, n: bytes(m.uc.mem_read(addr, n)))
    except Exception:                   # a layer set up oddly must not stop the window
        return img


class Emulator(threading.Thread):
    def __init__(self, make_machine, release_power_at: int):
        super().__init__(daemon=True)
        self.make_machine = make_machine
        self.release_power_at = release_power_at
        self.actions: queue.Queue = queue.Queue()
        self.frames: queue.Queue = queue.Queue(maxsize=1)
        self.running = threading.Event()
        self.stop = False
        self.m: UnicornMachine | None = None
        self.status = "off"
        self.timed: list = []           # (bus tick, action), run between slices
        self.realtime = True            # Settings: hold the emulated clock to the PC's (1x), or run flat out
        self.keep_eeprom = False        # Settings: the EEPROM image is written when the machine goes
        self.use_card = False           # Settings: this window's card image is in the slot
        # --sub-switch: (instructions after power-on, fn(m)): the real sub-CPU takes the inferred
        # model's place once the machine has run that far (at every power-on)
        self.sub_switch: tuple[int, object] | None = None
        self.switched = False

    def do(self, fn) -> None:
        self.actions.put(fn)

    def at(self, tick: int, fn) -> None:
        """Run fn (in the worker) once the emulated clock reaches `tick`."""
        self.timed.append((tick, fn))

    def power_on(self) -> None:
        self.m = self.make_machine()
        for ch in (4, 5, 6):
            self.m.bus.adc.values[ch] = LADDER_IDLE
        self.start_steps = self.m.steps_done
        self.switched = False
        self.running.set()

    def save_eeprom(self) -> None:
        """The emulated EEPROM (where the firmware keeps the SET items) to a file
        of this window's own; --eeprom's file is never written."""
        if self.keep_eeprom and self.m is not None:
            try:
                EEPROM_KEPT.parent.mkdir(exist_ok=True)
                EEPROM_KEPT.write_bytes(eeprom_image(self.m))
                # the flash too, when the firmware wrote to it (the opening picture, 0xFC0000-0xFFFFFF)
                from tools.rza1h import machine as M
                now = bytes(self.m.uc.mem_read(M.FLASH_BASE, M.FLASH_SIZE))
                if now != getattr(self.m, "flash_at_start", now):
                    FLASH_KEPT.write_bytes(now)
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
        new = not SD_CARD.exists()
        SD_CARD.parent.mkdir(exist_ok=True)
        img = open_image(str(SD_CARD), 4 * 1024 ** 3)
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
        """Copy the .bmp files of `folder` into IC-705/OpeningPicture of this window's card image
        (made if missing), with the machine off, then power on with the card in. Returns a note."""
        from tools.rza1h.fat32 import Fat32
        from tools.rza1h.sdhi import open_image
        was_on = self.m is not None
        self.power_off()
        new = not SD_CARD.exists()
        SD_CARD.parent.mkdir(exist_ok=True)
        img = open_image(str(SD_CARD), 4 * 1024 ** 3)
        fs = Fat32.format(img) if new else Fat32.open(img)
        added = skipped = 0
        for f in sorted(folder.glob("*.bmp")):
            try:
                fs.write_file("IC-705/OpeningPicture/" + f.name, f.read_bytes())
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
        self.m = None
        self.status = "off"

    def run(self) -> None:
        last_frame, t0, s0 = 0.0, time.time(), 0
        pace = None                     # (wall time, bus tick) the 1x pace is counted from
        while not self.stop:
            while not self.actions.empty():
                self.actions.get()()
            m = self.m
            if m is not None and self.timed:
                due = [t for t in self.timed if t[0] <= m.bus.ticks]
                self.timed = [t for t in self.timed if t[0] > m.bus.ticks]
                for _, fn in sorted(due, key=lambda t: t[0]):
                    fn()
            if not self.running.is_set() or m is None:
                time.sleep(0.05)
                pace = None
                continue
            if self.release_power_at and m.steps_done - self.start_steps >= self.release_power_at:
                m.bus.ports.inputs[3] |= 1 << 9          # the user lets go of POWER
                self.release_power_at = 0
            if self.sub_switch and not self.switched and m.steps_done - self.start_steps >= self.sub_switch[0]:
                self.switched = True
                self.status = "switching to the real sub-CPU"
                self.sub_switch[1](m)
                pace = None
            r = m.run(SLICE)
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
                img = frame(m)
                if img is not None:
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
                               + (", real sub-CPU" if type(m.bus.panel).__name__ == "SubCpuLink" else ""))


class InputQueue:
    """Presses (keys or the touch screen) waiting to be given to the machine, run by the worker:
    one is down at a time; it goes up when the mouse is up and it has been down for `hold` (or
    LONG_PRESS in long-press mode), and the next goes down `gap` later. Every press and release is
    kept in order: a click made while the emulation is slow (or busy) is late, never lost, and two
    quick clicks stay two. `down(m, item)`, `move(m, item)` and `up(m, item)` act on the machine;
    an item is [kind, data, mouse up, long press]."""

    STEP = int(0.002 * P0_HZ)           # how often a waiting queue is looked at (bus ticks)

    def __init__(self, emu, hold: float, gap: float, down, up, move=None):
        self.emu, self.hold, self.gap = emu, hold, gap
        self.down_fn, self.up_fn, self.move_fn = down, up, move
        self.q: list = []
        self.cur = None
        self.since = self.free_at = 0
        self.armed = False

    def _arm(self) -> None:
        m = self.emu.m
        if m is not None and not self.armed:
            self.armed = True
            self.emu.at(m.bus.ticks + self.STEP, self._tick)

    def _tick(self) -> None:
        self.armed = False
        m = self.emu.m
        if m is None:                   # switched off: nothing is held any more
            self.q, self.cur = [], None
            return
        now = m.bus.ticks
        if self.cur is not None:
            c = self.cur
            hold = LONG_PRESS if c[3] else self.hold
            if (c[2] or c[3]) and now >= self.since + int(hold * P0_HZ):
                self.up_fn(m, c)
                self.cur = None
                self.free_at = now + int(self.gap * P0_HZ)
        if self.cur is None and self.q and now >= self.free_at:
            self.cur = self.q.pop(0)
            self.since = now
            self.down_fn(m, self.cur)
        if self.cur is not None or self.q:
            self._arm()

    # called in the worker (through Emulator.do)
    def press(self, kind, data, long_mode: bool = False) -> None:
        self.q.append([kind, data, False, long_mode])
        self._arm()

    def release(self) -> None:
        for c in ([self.cur] if self.cur is not None else []) + self.q:   # the oldest still down
            if not c[2]:
                c[2] = True
                break
        self._arm()

    def move(self, data) -> None:
        """The finger moves (dragging): only while the press is the one down and nothing waits."""
        if self.cur is not None and not self.cur[2] and not self.q and self.move_fn:
            self.cur[1] = data
            self.move_fn(self.emu.m, self.cur)


def _touch_down(m, item) -> None:
    m.bus.touch.touch(*item[1])


def _touch_up(m, item) -> None:
    m.bus.touch.release()


def _key_down(m, item) -> None:
    kind, data = item[0], item[1]
    if kind == "key":
        m.bus.panel.press_key(*data)
    elif kind == "adc":
        m.bus.adc.values[data[0]] = data[1]
    elif kind == "power":
        m.bus.ports.inputs[3] &= ~(1 << 9)      # P3_9 low = POWER pressed


def _key_up(m, item) -> None:
    kind, data = item[0], item[1]
    if kind == "key":
        m.bus.panel.release_keys()
    elif kind == "adc":
        m.bus.adc.values[data[0]] = LADDER_IDLE
    elif kind == "power":
        m.bus.ports.inputs[3] |= 1 << 9


class Window:
    BODY, EDGE, KEY, KNOB = "#2b2d30", "#4a4d52", "#3a3c40", "#17181a"

    def __init__(self, root: tk.Tk, emu: Emulator, scale: int):
        self.root, self.emu, self.scale = root, emu, scale
        root.title("IC-705 emulator")
        root.configure(bg="#202020")
        sw, sh = W * scale, H * scale
        lw, rw, dw, top, row = 112, 104, 210, 34, 46       # left column, right column, dial area, rows
        x_scr, x_right, x_dial = lw, lw + sw + 8, lw + sw + 8 + rw
        pw, ph = x_dial + dw, top + max(sh, 272) + row + 18
        self.panel = c = tk.Canvas(root, width=pw, height=ph, bg="#202020", highlightthickness=0)
        c.grid(row=0, column=0, padx=8, pady=8, sticky="nw")
        c.create_rectangle(2, 2, pw - 2, ph - 2, fill=self.BODY, outline=self.EDGE, width=2)
        c.create_text(x_scr + 4, 16, text="IC-705 (emulator)", fill="#9a9da3", anchor="w", font=("Segoe UI", 9))
        self.btn = dict(bg=self.KEY, fg="white", activebackground="#5a5d62", activeforeground="white",
                        relief="raised", bd=2, font=("Segoe UI", 8))
        # the screen
        c.create_rectangle(x_scr - 3, top - 3, x_scr + sw + 3, top + sh + 3, fill="black", outline="#101010", width=2)
        self.canvas = tk.Canvas(c, width=sw, height=sh, bg="black", highlightthickness=0)
        c.create_window(x_scr, top, window=self.canvas, anchor="nw")
        self.image_id = self.canvas.create_image(0, 0, anchor="nw")
        self.canvas.bind("<ButtonPress-1>", self.touch)
        self.canvas.bind("<B1-Motion>", self.touch)
        self.canvas.bind("<ButtonRelease-1>", self.untouch)
        self.knobs: dict = {}
        self.key_tags: list = []
        # left column: twin PBT, power lamp, POWER, VOX/BK-IN, CALL/DR, AF/RF-SQL
        cx, bottom_y = lw // 2 - 2, top + max(sh, 272)
        self.knob(cx, top + 30, 26, *KNOB_PBT)
        self.lamp_power = c.create_oval(cx - 5, top + 78, cx + 5, top + 88, fill="#303030", outline="#101010")
        self.keys(LEFT, cx, top + 112, 0, 34, 92, 26)
        self.knob(cx, bottom_y - 44, 26, *KNOB_AF)
        # right of the screen: MULTI, RIT, XFC, M.PAD, SCAN
        rx = x_right + rw // 2
        self.knob(rx, top + 30, 26, *KNOB_MULTI)
        self.keys(RIGHT, rx, top + 98, 0, 34, 88, 26)
        # under the screen: MENU .. EXIT, then AUTOTUNE/RX>CS and SPEECH/LOCK
        by = bottom_y + 12 + row // 2
        self.keys(BOTTOM, x_scr + sw // 10, by, sw // 5, 0, min(sw // 5 - 8, 110), 28)
        self.keys(BOTTOM_RIGHT, x_right + 46, by, 96, 0, 88, 36)
        # lamps and the main dial
        dx, dy, dr = x_dial + dw // 2, top + 150, 78
        self.lamp_rx = c.create_oval(dx - 44, top + 20, dx - 34, top + 30, fill="#303030", outline="#101010")
        c.create_text(dx - 28, top + 25, text="TX/RX", fill="#9a9da3", anchor="w", font=("Segoe UI", 7))
        c.create_oval(dx + 22, top + 20, dx + 32, top + 30, fill="#303030", outline="#101010")
        c.create_text(dx + 38, top + 25, text="CHARGING", fill="#9a9da3", anchor="w", font=("Segoe UI", 7))
        self.knob(dx, dy, dr, "MAIN DIAL", "MAIN", None)
        # outside the radio: the microphone's keys and the emulator's own controls
        mic = tk.Frame(root, bg="#202020")
        mic.grid(row=1, column=0, pady=2)
        tk.Label(mic, text="HM-243:", bg="#202020", fg="#c0c0c0").pack(side="left", padx=4)
        for label, kind, data in MIC:
            b = tk.Button(mic, text=label, width=10, **self.btn)
            b.pack(side="left", padx=2)
            self.bind_key(b, kind, data)
        ctl = tk.Frame(root, bg="#202020")
        ctl.grid(row=2, column=0, sticky="we", padx=6, pady=4)
        tk.Button(ctl, text="Emulator on/off", command=self.toggle, width=14, **self.btn).pack(side="left", padx=2)
        tk.Button(ctl, text="Reset", command=self.reset, width=8, **self.btn).pack(side="left", padx=2)
        self.long = tk.BooleanVar(value=False)
        tk.Checkbutton(ctl, text=f"Long press ({LONG_PRESS:.0f} s emulated)", variable=self.long,
                       bg="#202020", fg="white", selectcolor="#3a3a3a", activebackground="#202020",
                       activeforeground="white").pack(side="left", padx=6)
        tk.Label(ctl, text="knobs: drag round or wheel = turn, click = push", bg="#202020", fg="#808080").pack(side="left", padx=6)
        self.touches = InputQueue(emu, TOUCH_HOLD, TOUCH_GAP, _touch_down, _touch_up, _touch_down)
        self.keys = InputQueue(emu, KEY_HOLD, KEY_GAP, _key_down, _key_up)
        # the status line has its own row and asks for no width (width=1, stretched): its text
        # changes length all the time, and must never resize the window or move the panel
        self.status = tk.Label(root, text="", bg="#202020", fg="#c0c0c0", anchor="w", width=1)
        self.status.grid(row=3, column=0, sticky="we", padx=10, pady=(0, 4))
        root.resizable(False, False)
        self.photo = None
        self.ticks = 0
        self.build_menu()
        root.after(50, self.tick)

    # -- parts ---------------------------------------------------------------
    def bind_key(self, w, kind, data, tag=None) -> None:
        bind = (lambda ev, fn: self.panel.tag_bind(tag, ev, fn)) if tag else w.bind
        bind("<ButtonPress-1>", lambda e: self.press(kind, data))
        bind("<ButtonRelease-1>", lambda e: self.release(kind, data))

    def keys(self, keys, x, y, dx, dy, w, h) -> None:
        """Keys drawn on the panel (not Tk buttons: those move their text when
        pressed). A pressed key only changes colour."""
        c = self.panel
        for i, (label, kind, data) in enumerate(keys):
            kx, ky, tag = x + i * dx, y + i * dy, f"key_{len(self.key_tags)}"
            self.key_tags.append(tag)
            fill = "#5a2a2a" if kind == "power" else self.KEY
            box = c.create_rectangle(kx - w // 2, ky - h // 2, kx + w // 2, ky + h // 2, fill=fill,
                                     outline="#6a6d72", width=1, tags=tag)
            c.create_text(kx, ky, text=label, fill="white", font=("Segoe UI", 8), justify="center", tags=tag)

            def down(e, kind=kind, data=data, box=box):
                c.itemconfigure(box, fill="#7a7d82")
                self.press(kind, data)

            def up(e, kind=kind, data=data, box=box, fill=fill):
                c.itemconfigure(box, fill=fill)
                self.release(kind, data)
            c.tag_bind(tag, "<ButtonPress-1>", down)
            c.tag_bind(tag, "<ButtonRelease-1>", up)

    def knob(self, x, y, r, label, dial, push) -> None:
        """A knob drawn on the panel: dragging round it or the wheel turns it; a
        click pushes it (held still for KNOB_HOLD_MS: pushed until let go)."""
        c, tag = self.panel, "knob_" + dial
        c.create_oval(x - r, y - r, x + r, y + r, fill=self.KNOB, outline="#5a5d62", width=2, tags=tag)
        c.create_oval(x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72, fill="#222427", outline="#34363a", tags=tag)
        mark = c.create_oval(0, 0, 0, 0, fill="#c8cace", outline="", tags=tag)
        c.create_text(x, y + r + 9, text=label, fill="#c8cace", font=("Segoe UI", 7))
        k = self.knobs[dial] = dict(x=x, y=y, r=r, dial=dial, push=push, mark=mark, angle=-90.0)
        self.place_mark(k)
        c.tag_bind(tag, "<ButtonPress-1>", lambda e: self.knob_down(k, e))
        c.tag_bind(tag, "<B1-Motion>", lambda e: self.knob_move(k, e))
        c.tag_bind(tag, "<ButtonRelease-1>", lambda e: self.knob_up(k))
        self.root.bind_all("<MouseWheel>", self.wheel)     # wherever the focus is

    def place_mark(self, k) -> None:
        a, d, s = math.radians(k["angle"]), k["r"] * 0.52, max(2.0, k["r"] * 0.09)
        mx, my = k["x"] + d * math.cos(a), k["y"] + d * math.sin(a)
        self.panel.coords(k["mark"], mx - s, my - s, mx + s, my + s)

    def rotate(self, k, steps: int) -> None:
        k["angle"] = (k["angle"] + steps * DRAG_DEG.get(k["dial"], 20.0)) % 360
        self.place_mark(k)
        self.turn(k["dial"], steps)

    def knob_down(self, k, e) -> None:
        k.update(last=math.degrees(math.atan2(e.y - k["y"], e.x - k["x"])), acc=0.0, moved=0.0, pushed=False)

        def hold():
            k["timer"] = None
            if k["moved"] < 4.0 and k["push"] is not None:
                k["pushed"] = True
                self.press("key", k["push"])
        k["timer"] = self.root.after(KNOB_HOLD_MS, hold)

    def knob_move(self, k, e) -> None:
        if k.get("pushed") or "last" not in k:
            return
        if (e.x - k["x"]) ** 2 + (e.y - k["y"]) ** 2 < 16:   # too near the centre for an angle
            return
        a = math.degrees(math.atan2(e.y - k["y"], e.x - k["x"]))
        d = (a - k["last"] + 180) % 360 - 180               # + = clockwise on the screen = up
        k["last"] = a
        k["acc"] += d
        k["moved"] += abs(d)
        per = DRAG_DEG.get(k["dial"], 20.0)
        steps = int(k["acc"] / per)
        if steps:
            k["acc"] -= steps * per
            self.rotate(k, steps)

    def knob_up(self, k) -> None:
        if k.get("timer"):
            self.root.after_cancel(k["timer"])
            k["timer"] = None
        if k.get("pushed"):
            self.release("key", k["push"])
        elif k.get("moved", 0.0) < 4.0 and k["push"] is not None:   # a click: a short push
            self.press("key", k["push"])
            self.release("key", k["push"])
        k["pushed"] = False

    def wheel(self, e) -> None:
        px = self.root.winfo_pointerx() - self.panel.winfo_rootx()
        py = self.root.winfo_pointery() - self.panel.winfo_rooty()
        for k in self.knobs.values():
            if (px - k["x"]) ** 2 + (py - k["y"]) ** 2 <= k["r"] ** 2:
                self.rotate(k, 1 if e.delta > 0 else -1)

    # -- settings: the PC's time and position, through the GPS model ----------
    def build_menu(self) -> None:
        try:
            saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.sync_time = tk.BooleanVar(value=bool(saved.get("sync_time", False)))
        self.sync_pos = tk.BooleanVar(value=bool(saved.get("sync_pos", False)))
        self.gps_fix = tk.BooleanVar(value=bool(saved.get("gps_fix", True)))
        self.keep = tk.BooleanVar(value=bool(saved.get("keep_eeprom", False)))
        self.card = tk.BooleanVar(value=bool(saved.get("card", False)))
        self.speed = tk.StringVar(value="max" if saved.get("speed") == "max" else "1x")
        self.position = saved.get("position")              # [lat, lon] typed by hand, or None
        self.pc_position = None
        self.note = ""
        bar = tk.Menu(self.root)
        m = tk.Menu(bar, tearoff=0)
        m.add_checkbutton(label="GPS time = this PC's clock (UTC)", variable=self.sync_time, command=self.settings_changed)
        m.add_checkbutton(label="GPS position = this PC's location (Windows)", variable=self.sync_pos,
                          command=self.settings_changed)
        m.add_command(label="GPS position by hand...", command=self.ask_position)
        m.add_checkbutton(label="GPS has a fix", variable=self.gps_fix, command=self.settings_changed)
        m.add_separator()
        m.add_checkbutton(label="Keep the radio's SET items and flash between runs (files in work/)",
                          variable=self.keep, command=self.settings_changed)
        m.add_separator()
        m.add_checkbutton(label="SD card in the slot (work/emu_gui_sd.img; from the next power on)",
                          variable=self.card, command=self.settings_changed)
        m.add_command(label="Copy opening pictures (.bmp) from a folder to the card...", command=self.ask_pictures)
        m.add_command(label="Copy a PC folder to the card... (the radio restarts)", command=self.ask_card_in)
        m.add_command(label="Copy the card to a PC folder...", command=self.ask_card_out)
        m.add_separator()
        m.add_radiobutton(label="Speed: 1x (the radio's own time)", variable=self.speed, value="1x",
                          command=self.settings_changed)
        m.add_radiobutton(label="Speed: fastest", variable=self.speed, value="max", command=self.settings_changed)
        bar.add_cascade(label="Settings", menu=m)
        self.root.configure(menu=bar)
        if self.sync_pos.get():
            self.find_pc_position()

    def settings_changed(self) -> None:
        try:
            SETTINGS.parent.mkdir(exist_ok=True)
            SETTINGS.write_text(json.dumps({"sync_time": self.sync_time.get(), "sync_pos": self.sync_pos.get(),
                                            "gps_fix": self.gps_fix.get(), "position": self.position,
                                            "keep_eeprom": self.keep.get(), "speed": self.speed.get(),
                                            "card": self.card.get()}), encoding="utf-8")
        except OSError:
            pass
        self.emu.keep_eeprom = self.keep.get()
        self.emu.use_card = self.card.get()
        self.emu.realtime = self.speed.get() != "max"
        if self.sync_pos.get() and self.pc_position is None:
            self.find_pc_position()
        self.apply_gps()

    def ask_pictures(self) -> None:
        """Opening pictures (manual 13: 480 x 272, 24-bit .bmp in IC-705/OpeningPicture of the card):
        copy a folder's .bmp files to this window's card. The picture is then chosen on the radio:
        SET > SDカード > オープニング画像, the file, [SET], はい; after "書込中..." press Reset (the
        emulated radio does not restart by itself)."""
        start = Path("E:/IC-705/OpeningPicture")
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
                    "; SET > SDカード > オープニング画像, then Reset"
            except Exception as e:      # a full card, a name the card cannot hold, a file that is not there
                self.note = f"card: {e}"
        self.emu.do(act)

    def ask_card_in(self) -> None:
        """A PC folder, with everything in it, to the card. The folder keeps its name inside the
        card's IC-705 folder (pick ...\\IC-705\\Voice to fill IC-705/Voice); a folder that is itself
        called IC-705 becomes the card's IC-705. Files of the same name are replaced."""
        from tools.rza1h.fat32 import copy_in
        folder = filedialog.askdirectory(title="PC folder to copy to the card (into IC-705, or as IC-705)")
        if not folder:
            return
        src = Path(folder)
        where = "" if src.name.upper() == "IC-705" else "IC-705"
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
        if not SD_CARD.exists():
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

        def act():
            m = self.emu.m
            if m is None:
                return
            g = m.bus.gps
            g.fix = fix
            if pos:
                g.lat, g.lon = float(pos[0]), float(pos[1])
            if sync_time:
                now = datetime.datetime.now(datetime.timezone.utc)
                g.date = (now.day, now.month, now.year % 100)
                g.start_seconds = now.hour * 3600 + now.minute * 60 + now.second - g.seconds
        self.emu.do(act)

    def turn(self, dial: str, steps: int) -> None:
        def act():
            m = self.emu.m
            if m is None:
                return
            d = getattr(self.emu, "dial_state", None)
            if d is None or d.m is not m:                  # a new machine: the dials at rest
                d = self.emu.dial_state = Dials(
                    m, lambda seconds: m.run(int(seconds * P0_HZ) * UnicornMachine.INSNS_PER_TICK))
            d.dial(dial, steps, 0.0)
        self.emu.do(act)

    # -- input ---------------------------------------------------------------
    def press(self, kind, data) -> None:
        """Mouse down on a key or a knob's push: queued (InputQueue); down for at least KEY_HOLD
        of emulated time, or LONG_PRESS in long-press mode."""
        long_mode = self.long.get()                     # read Tk state here, not in the worker
        self.emu.do(lambda: self.keys.press(kind, data, long_mode))

    def release(self, kind, data) -> None:
        """Mouse up: the key goes up once it has been down for KEY_HOLD (InputQueue)."""
        self.emu.do(self.keys.release)

    def touch(self, e) -> None:
        """Mouse down on the screen: a touch, queued (at least TOUCH_HOLD, TOUCH_GAP after the last
        one; LONG_PRESS in long-press mode); dragging moves the finger of the touch that is down."""
        x = min(W - 1, max(0, e.x // self.scale))
        y = min(H - 1, max(0, e.y // self.scale))
        if e.type == tk.EventType.ButtonPress:
            long_mode = self.long.get()
            self.emu.do(lambda: self.touches.press("touch", (x, y), long_mode))
        else:
            self.emu.do(lambda: self.touches.move((x, y)))

    def untouch(self, e) -> None:
        self.emu.do(self.touches.release)

    def toggle(self) -> None:
        self.emu.do(self.emu.power_off if self.emu.m else self.emu.power_on)

    def reset(self) -> None:
        self.emu.do(lambda: (self.emu.power_off(), self.emu.power_on()))

    # -- display -------------------------------------------------------------
    def tick(self) -> None:
        try:
            img = self.emu.frames.get_nowait()
        except queue.Empty:
            img = None
        if img is not None:
            if self.scale != 1:
                img = img.resize((W * self.scale, H * self.scale), Image.NEAREST)
            self.photo = ImageTk.PhotoImage(img)
            self.canvas.itemconfigure(self.image_id, image=self.photo)
        elif self.emu.m is None:
            self.canvas.itemconfigure(self.image_id, image="")
        on = self.emu.m is not None
        self.panel.itemconfigure(self.lamp_power, fill="#30d040" if on else "#303030")
        self.panel.itemconfigure(self.lamp_rx, fill="#30d040" if on and self.emu.running.is_set() else "#303030")
        self.ticks += 1
        if self.ticks % 20 == 0:                        # about once a second: emulated time is not real time
            self.apply_gps()
        self.status.configure(text=self.emu.status + (f"  [{self.note}]" if self.note else ""))
        self.root.after(50, self.tick)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("flash", type=Path)
    ap.add_argument("--load", type=Path, help="start from a snapshot (fast)")
    ap.add_argument("--eeprom", type=Path, help="cold boot with this EEPROM image")
    ap.add_argument("--spi4", type=Path, help="part_a image for the SPI flash on RSPI4")
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--sd", type=Path, help="SD card image (created as a 4 GiB FAT32 card if missing)")
    ap.add_argument("--subcpu", nargs="?", const="", default=None, metavar="IMAGE",
                    help="the real sub-CPU on the panel link (its 64 KiB flash image, default work/subcpu_flash.bin)")
    ap.add_argument("--sub-switch", nargs="?", type=float, const=0, default=None, metavar="INSTRUCTIONS",
                    help="with --subcpu and a cold boot: boot with the inferred model and put the real "
                         "sub-CPU in its place after this many instructions (default: at the main screen, "
                         "5.1e9); much quicker than booting with the sub")
    ap.add_argument("--sub-letter", default="J",
                    help="version letter the main is given with --subcpu ('J', default; 'none' = as sent)")
    a = ap.parse_args(argv)
    sub_image = None
    if a.subcpu is not None:
        from emu_unicorn import sublink
        sub_image = sublink.sub_flash(a.subcpu or None)
    flash = a.flash.read_bytes()
    spi4 = a.spi4.read_bytes() if a.spi4 else None

    emu_ref: list = []

    def make_machine() -> UnicornMachine:
        image = flash
        if not a.load and emu_ref and emu_ref[0].keep_eeprom and FLASH_KEPT.exists() \
                and FLASH_KEPT.stat().st_size == len(flash):
            image = FLASH_KEPT.read_bytes()            # with what the firmware wrote in the last run
        m = UnicornMachine(image)
        m.flash_at_start = image
        if a.load:
            m.load_snapshot(a.load)
            m.bus.ports.inputs[3] |= 1 << 9            # POWER already let go
        elif emu_ref and emu_ref[0].keep_eeprom and EEPROM_KEPT.exists():
            load_eeprom(m, EEPROM_KEPT.read_bytes())       # the settings kept from the last run
        elif a.eeprom:
            load_eeprom(m, a.eeprom.read_bytes())
        if spi4:
            attach_spi_flash(m, spi4)
        if a.sd:
            insert_sd(m, a.sd)
        elif emu_ref and emu_ref[0].use_card and SD_CARD.exists():
            insert_sd(m, SD_CARD)
        if sub_image is not None:
            from emu_unicorn import sublink
            letter = None if a.sub_letter.lower() == "none" else a.sub_letter
            if a.load:
                if not sublink.has_sub(m):           # made with the inferred model: switch it in here
                    print(f"--subcpu: {a.load} was made with the inferred model; the real sub-CPU takes "
                          "its place now (sublink.switch_in)", file=sys.stderr)
                    sublink.switch_in(m, sub_image, version_letter=letter)
            elif a.sub_switch is None:
                sublink.attach(m, sub_image, version_letter=letter)
        return m

    # cold boot: hold POWER (P3_9 low, as at reset) for about 1.5 s of emulated time
    emu = Emulator(make_machine, release_power_at=0 if a.load else 600_000_000)
    emu_ref.append(emu)
    if sub_image is not None and a.sub_switch is not None and not a.load:
        from emu_unicorn import sublink
        letter = None if a.sub_letter.lower() == "none" else a.sub_letter
        at = int(a.sub_switch) or sublink.BOOT_STEPS
        emu.sub_switch = (at, lambda m: sublink.switch_in(m, sub_image, version_letter=letter))
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        emu.keep_eeprom = bool(saved.get("keep_eeprom", False))
        emu.use_card = bool(saved.get("card", False))
        emu.realtime = saved.get("speed", "1x") != "max"
    except (OSError, ValueError):
        pass
    emu.start()
    emu.do(emu.power_on)
    root = tk.Tk()
    Window(root, emu, a.scale)
    root.mainloop()
    emu.do(emu.save_eeprom)                            # the window was closed
    time.sleep(0.3)
    emu.stop = True
    emu.join(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
