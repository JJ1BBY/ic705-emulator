# SPDX-License-Identifier: GPL-2.0-only
"""The IC-705's panel for the emulator window (emu_unicorn/gui.py): its keys and knobs, where each
one goes in the emulated machine, and how the machine is made.

Key names follow the IC-705 instruction manual (front panel, "各部の名称と
機能"); which sub-CPU key bit or A/D band each one is was found by pressing
them in the emulator (notes/emulator.md item 69, notes/keys.md 2 and 6).
The right column is in the manual's order (keys 12 to 18). XFC is named by
elimination (its code has no press action). There is
no PTT: nothing here transmits, and transmit controls are left out on
purpose.

The window is laid out like the radio's front panel (manual 2-1).
Real sub-CPU (opt-in): --subcpu puts the sub-CPU firmware (a flash image you
prepared, work/subcpu_flash.bin by default; README) on the panel link instead of the inferred model, so
the keys go through its A/D key ladders. A cold boot then boots both. With
--load a snapshot made with the sub (python -m emu_unicorn.sublink ...) brings the sub back, even without --subcpu; a snapshot
made with the inferred model gets the real sub-CPU in the model's place
(sublink.switch_in: quick, but the start-up exchange was the model's).
--subcpu --sub-switch does the same on a cold boot: the inferred model boots
the main and the real sub-CPU takes its place at the main screen (5.1e9
instructions, or the number given; again at every power-on).
"""

from __future__ import annotations

import datetime
import sys
import tkinter as tk
from pathlib import Path

from emu_unicorn import gui as G
from emu_unicorn.dials import Dials
from emu_unicorn.run import UnicornMachine, attach_spi_flash, eeprom_image, insert_sd, load_eeprom

LADDER_IDLE = 1023                 # A/D channels 4-6: key ladders, no key pressed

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


class Ic705(G.Board):
    name = "ic705"
    title = "IC-705 emulator"
    caption = "IC-705 (emulator)"
    card_folder = "IC-705"
    opening_pictures = Path("E:/IC-705/OpeningPicture")
    gps = True
    drag_deg = {"MAIN": 6.0}           # degrees of drag for one step (other knobs: 20)

    # -- the panel -------------------------------------------------------------
    def build(self, win, scale: int) -> None:
        sw, sh = G.W * scale, G.H * scale
        lw, rw, dw, top, row = 112, 104, 210, 34, 46       # left column, right column, dial area, rows
        x_scr, x_right, x_dial = lw, lw + sw + 8, lw + sw + 8 + rw
        pw, ph = x_dial + dw, top + max(sh, 272) + row + 18
        c = win.start_panel(pw, ph, x_scr, top, self.caption)
        # left column: twin PBT, power lamp, POWER, VOX/BK-IN, CALL/DR, AF/RF-SQL
        cx, bottom_y = lw // 2 - 2, top + max(sh, 272)
        win.knob(cx, top + 30, 26, *KNOB_PBT)
        win.lamp_power = c.create_oval(cx - 5, top + 78, cx + 5, top + 88, fill="#303030", outline="#101010")
        win.keys(LEFT, cx, top + 112, 0, 34, 92, 26)
        win.knob(cx, bottom_y - 44, 26, *KNOB_AF)
        # right of the screen: MULTI, RIT, XFC, M.PAD, SCAN
        rx = x_right + rw // 2
        win.knob(rx, top + 30, 26, *KNOB_MULTI)
        win.keys(RIGHT, rx, top + 98, 0, 34, 88, 26)
        # under the screen: MENU .. EXIT, then AUTOTUNE/RX>CS and SPEECH/LOCK
        by = bottom_y + 12 + row // 2
        win.keys(BOTTOM, x_scr + sw // 10, by, sw // 5, 0, min(sw // 5 - 8, 110), 28)
        win.keys(BOTTOM_RIGHT, x_right + 46, by, 96, 0, 88, 36)
        # lamps and the main dial
        dx, dy, dr = x_dial + dw // 2, top + 150, 78
        win.lamp_rx = c.create_oval(dx - 44, top + 20, dx - 34, top + 30, fill="#303030", outline="#101010")
        c.create_text(dx - 28, top + 25, text="TX/RX", fill="#9a9da3", anchor="w", font=("Segoe UI", 7))
        c.create_oval(dx + 22, top + 20, dx + 32, top + 30, fill="#303030", outline="#101010")
        c.create_text(dx + 38, top + 25, text="CHARGING", fill="#9a9da3", anchor="w", font=("Segoe UI", 7))
        win.knob(dx, dy, dr, "MAIN DIAL", "MAIN", None)

    def extra_rows(self, win, root) -> None:
        """Outside the radio: the microphone's keys (row 1 of the window)."""
        mic = tk.Frame(root, bg="#202020")
        mic.grid(row=1, column=0, pady=2)
        tk.Label(mic, text="HM-243:", bg="#202020", fg="#c0c0c0").pack(side="left", padx=4)
        for label, kind, data in MIC:
            b = tk.Button(mic, text=label, width=10, **win.btn)
            b.pack(side="left", padx=2)
            win.bind_key(b, kind, data)

    # -- input -----------------------------------------------------------------
    def prepare(self, m) -> None:
        for ch in (4, 5, 6):
            m.bus.adc.values[ch] = LADDER_IDLE

    def release_power(self, m) -> None:
        m.bus.ports.inputs[3] |= 1 << 9          # the user lets go of POWER

    def press(self, m, kind, data) -> None:
        if kind == "key":
            m.bus.panel.press_key(*data)
        elif kind == "adc":
            m.bus.adc.values[data[0]] = data[1]
        elif kind == "power":
            m.bus.ports.inputs[3] &= ~(1 << 9)      # P3_9 low = POWER pressed

    def release(self, m, kind, data) -> None:
        if kind == "key":
            m.bus.panel.release_keys()
        elif kind == "adc":
            m.bus.adc.values[data[0]] = LADDER_IDLE
        elif kind == "power":
            m.bus.ports.inputs[3] |= 1 << 9

    def turn(self, emu, m, dial: str, steps: int) -> None:
        d = getattr(emu, "dial_state", None)
        if d is None or d.m is not m:                  # a new machine: the dials at rest
            d = emu.dial_state = Dials(
                m, lambda seconds: m.run(int(seconds * G.P0_HZ) * UnicornMachine.INSNS_PER_TICK))
        d.dial(dial, steps, 0.0)

    def touch(self, m, x: int, y: int) -> None:
        m.bus.touch.touch(x, y)

    def untouch(self, m) -> None:
        m.bus.touch.release()

    def status_suffix(self, m) -> str:
        return ", real sub-CPU" if type(m.bus.panel).__name__ == "SubCpuLink" else ""

    def eeprom_image(self, m) -> bytes:
        return eeprom_image(m)

    def apply_gps(self, m, fix, pos, sync_time) -> None:
        g = m.bus.gps
        g.fix = fix
        if pos:
            g.lat, g.lon = float(pos[0]), float(pos[1])
        if sync_time:
            now = datetime.datetime.now(datetime.timezone.utc)
            g.date = (now.day, now.month, now.year % 100)
            g.start_seconds = now.hour * 3600 + now.minute * 60 + now.second - g.seconds

    # -- the machine -------------------------------------------------------------
    def add_arguments(self, ap) -> None:
        ap.add_argument("--load", type=Path, help="start from a snapshot (fast)")
        ap.add_argument("--eeprom", type=Path, help="cold boot with this EEPROM image")
        ap.add_argument("--spi4", type=Path, help="part_a image for the SPI flash on RSPI4")
        ap.add_argument("--sd", type=Path, help="SD card image (created as a 4 GiB FAT32 card if missing)")
        ap.add_argument("--subcpu", nargs="?", const="", default=None, metavar="IMAGE",
                        help="the real sub-CPU on the panel link (its 64 KiB flash image, default work/subcpu_flash.bin)")
        ap.add_argument("--sub-switch", nargs="?", type=float, const=0, default=None, metavar="INSTRUCTIONS",
                        help="with --subcpu and a cold boot: boot with the inferred model and put the real "
                             "sub-CPU in its place after this many instructions (default: at the main screen, "
                             "5.1e9); much quicker than booting with the sub")
        ap.add_argument("--sub-letter", default="J",
                        help="version letter the main is given with --subcpu ('J', default; 'none' = as sent)")

    def emulator(self, a) -> "G.Emulator":
        sub_image = None
        if a.subcpu is not None:
            from emu_unicorn import sublink
            sub_image = sublink.sub_flash(a.subcpu or None)
        flash = a.flash.read_bytes()
        spi4 = a.spi4.read_bytes() if a.spi4 else None
        board = self

        emu_ref: list = []

        def make_machine() -> UnicornMachine:
            image = flash
            if not a.load and emu_ref and emu_ref[0].keep_eeprom and board.flash_kept.exists() \
                    and board.flash_kept.stat().st_size == len(flash):
                image = board.flash_kept.read_bytes()            # with what the firmware wrote in the last run
            m = UnicornMachine(image)
            m.flash_at_start = image
            if a.load:
                m.load_snapshot(a.load)
                m.bus.ports.inputs[3] |= 1 << 9            # POWER already let go
            elif emu_ref and emu_ref[0].keep_eeprom and board.eeprom_kept.exists():
                load_eeprom(m, board.eeprom_kept.read_bytes())       # the settings kept from the last run
            elif a.eeprom:
                load_eeprom(m, a.eeprom.read_bytes())
            if spi4:
                attach_spi_flash(m, spi4)
            if a.sd:
                insert_sd(m, a.sd)
            elif emu_ref and emu_ref[0].use_card and board.sd_card.exists():
                insert_sd(m, board.sd_card)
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
        emu = G.Emulator(self, make_machine, release_power_at=0 if a.load else 600_000_000)
        emu_ref.append(emu)
        if sub_image is not None and a.sub_switch is not None and not a.load:
            from emu_unicorn import sublink
            letter = None if a.sub_letter.lower() == "none" else a.sub_letter
            at = int(a.sub_switch) or sublink.BOOT_STEPS
            emu.sub_switch = (at, lambda m: sublink.switch_in(m, sub_image, version_letter=letter))
        return emu


BOARD = Ic705()
