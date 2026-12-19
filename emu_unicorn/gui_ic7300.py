# SPDX-License-Identifier: GPL-2.0-only
"""The IC-7300's panel for the emulator window (emu_unicorn/gui.py): its keys and knobs, where each
one goes in the emulated machine (emu_unicorn/run7300.py), and how the machine is made.

    .venv/Scripts/python -m emu_unicorn.gui work/ic7300/7300_143.flash.bin
        (--load work/ic7300/snap.bin | --eeprom work/ic7300/eeprom_after_init.bin)
    .venv/Scripts/python -m emu_unicorn.gui firmware/7300_143.dat ...   (the DAT itself)

Names are the ones the IC-7300 instruction manual gives the front panel (chapter 1, the names and
functions of the parts). The panel is drawn with plain shapes; nothing is taken from the manual's
figures or from photographs. Where each part sits follows the order of the manual's numbers round
the panel, not a measured radio.

Where each key is in the front unit's status table (bytes 13-17, 1 = pressed) was found by pressing
each bit in the emulator and watching the screen; [?] marks the ones not seen working. Knobs: bytes
24-25 the main dial's count, 27-28 TWIN PBT, 29 MULTI, 30 AF [?], 31 RF/SQL.

TRANSMIT and TUNER are drawn and do nothing: the emulator has no radio part and no transmit control.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from emu_unicorn import gui as G
from emu_unicorn import run7300
from emu_unicorn.run import insert_sd

EEPROM_DEV = 0x50                  # RIIC2 (tools/rza1h/board7300.py)
HOLD_FOREVER = 1 << 60             # POWER held until the mouse lets go

# (label, kind, data). kind "key": (byte, bit) of the front unit's table; "power": the power key
# (P1_7 and IRQ7); "inactive": drawn only.
LEFT = [("POWER", "power", None), ("TRANSMIT", "inactive", None), ("TUNER", "inactive", None),
        ("VOX/BK-IN", "key", (13, 2))]
BOTTOM = [("MENU", "key", (13, 3)), ("FUNCTION", "key", (13, 4)), ("M.SCOPE", "key", (13, 5)),
          ("QUICK", "key", (13, 6)), ("EXIT", "key", (14, 4)), ("AUTO TUNE", "key", (14, 5)),
          ("SPEECH/LOCK", "key", (14, 6))]
ROW_A_LEFT = [("NB", "key", (14, 2)), ("P.AMP/ATT", "key", (14, 0))]
ROW_A_RIGHT = [("NOTCH", "key", (14, 1)), ("NR", "key", (14, 3))]
ROW_B = [("XFC", "key", (13, 7))]
ROW_B_RIGHT = [("SPLIT", "key", (15, 7)), ("RIT", "key", (15, 4))]
ROW_C = [("⊿TX", "key", (15, 5))]
RIGHT = [("A/B", "key", (15, 0)), ("CLEAR", "key", (15, 6)), ("V/M", "key", (15, 1)),
         ("MPAD", "key", (14, 7)), ("▲", "key", (15, 2)), ("▼", "key", (15, 3))]
# outside the radio: the 1 kHz down / up bits, taken to be a microphone's keys [?]
MIC = [("MIC DN [?]", "key", (17, 6)), ("MIC UP [?]", "key", (17, 7))]

# knobs: dial name -> (table byte, kind); "count" goes round (8 bits), "level" stops at 0 and 255
DIALS = {"PBT_IN": (27, "count"), "PBT_OUT": (28, "count"), "MULTI": (29, "count"),
         "AF": (30, "level"), "RF_SQL": (31, "level")}
LEVEL_STEP = 16                    # one step of the AF or RF/SQL knob


class Ic7300(G.Board):
    name = "ic7300"
    title = "IC-7300 emulator"
    caption = "IC-7300 (emulator)"
    eeprom_kept = Path("work/emu_gui7300_eeprom.bin")
    flash_kept = Path("work/emu_gui7300_flash.bin")
    sd_card = Path("work/emu_gui7300_sd.img")
    settings = Path("work/emu_gui7300.json")
    card_folder = "IC-7300"
    drag_deg = {"MAIN": 6.0}

    def __init__(self):
        self.last_touch = (0, 0)

    # -- the panel -------------------------------------------------------------
    def build(self, win, scale: int) -> None:
        sw, sh = G.W * scale, G.H * scale
        lw, rw, top, row = 124, 350, 34, 64
        x_scr = lw
        x0 = lw + sw + 14                                  # the part right of the screen
        pw, ph = x0 + rw, top + max(sh, 420) + row
        c = win.start_panel(pw, ph, x_scr, top, self.caption)
        kw, kh = 64, 26
        # left of the screen: POWER, TRANSMIT, TUNER, VOX/BK-IN, the jacks, AF RF/SQL
        cx = lw // 2
        win.keys(LEFT, cx, top + 20, 0, 40, 100, 28)
        for i, name in enumerate(("PHONES", "MIC")):
            jy = top + 200 + i * 56
            c.create_oval(cx - 12, jy - 12, cx + 12, jy + 12, fill="#18191b", outline="#5a5d62", width=2)
            c.create_oval(cx - 4, jy - 4, cx + 4, jy + 4, fill="#000000", outline="")
            c.create_text(cx, jy + 22, text=f"[{name}]", fill="#9a9da3", font=("Segoe UI", 7))
        ky = top + max(sh, 420) - 40
        win.knob(cx, ky, 30, "AF RF/SQL", "RF_SQL", None)             # outer ring
        win.knob(cx, ky, 13, "", "AF", None)                         # inner knob
        # under the screen: the SD card slot, MENU .. EXIT, AUTO TUNE, SPEECH/LOCK
        by = top + sh + row // 2 + 2
        sd = 70 if scale > 1 else 44                       # the slot's length
        c.create_rectangle(x_scr + 4, by - 5, x_scr + 4 + sd, by + 5, fill="#101112", outline="#5a5d62")
        c.create_text(x_scr + 4 + sd // 2, by + 16, text="[SD CARD]", fill="#9a9da3", font=("Segoe UI", 7))
        step = (sw - sd - 14) // len(BOTTOM)
        narrow = step < 80
        win.keys([(label.replace(" ", "\n").replace("/", "/\n") if narrow and len(label) > 6 else label, k, d)
                  for label, k, d in BOTTOM],
                 x_scr + sd + 14 + step // 2, by, step, 0, min(step - 6, 104), 34 if narrow else 28,
                 font_size=7 if narrow else 8)
        # right of the screen, top: NB, P.AMP/ATT, TWIN PBT, NOTCH, NR
        ya, yb, yc = top + 30, top + 96, top + 150
        win.keys(ROW_A_LEFT, x0 + 36, ya, 70, 0, kw, kh)
        win.knob(x0 + 175, ya + 2, 28, "TWIN PBT", "PBT_OUT", None)  # outer ring
        win.knob(x0 + 175, ya + 2, 12, "", "PBT_IN", (16, 3))        # inner knob; its push is CLR
        win.keys(ROW_A_RIGHT, x0 + 244, ya, 70, 0, kw, kh)
        # the TX/RX lamp, XFC, MULTI, SPLIT, RIT, then ⊿TX
        win.lamp_rx = c.create_oval(x0 + 20, yb - 22, x0 + 30, yb - 12, fill="#303030", outline="#101010")
        c.create_text(x0 + 36, yb - 17, text="TX/RX", fill="#9a9da3", anchor="w", font=("Segoe UI", 7))
        win.keys(ROW_B, x0 + 106, yb, 0, 0, kw, kh)
        win.knob(x0 + 175, yb + 4, 24, "MULTI", "MULTI", (16, 2))
        win.keys(ROW_B_RIGHT, x0 + 244, yb, 70, 0, kw, kh)
        win.keys(ROW_C, x0 + 244, yc, 0, 0, kw, kh)
        # the main dial, and the keys right of it: A/B, CLEAR, V/M, MPAD, ▲, ▼
        win.keys(RIGHT, x0 + 314, yc, 0, 40, kw - 8, kh)
        win.knob(x0 + 134, top + 330, 104, "MAIN DIAL", "MAIN", None)

    def extra_rows(self, win, root) -> None:
        """Outside the radio: the two bits that move the frequency 1 kHz (a microphone's keys [?])."""
        mic = tk.Frame(root, bg="#202020")
        mic.grid(row=1, column=0, pady=2)
        tk.Label(mic, text="microphone [?]:", bg="#202020", fg="#c0c0c0").pack(side="left", padx=4)
        for label, kind, data in MIC:
            b = tk.Button(mic, text=label, width=12, **win.btn)
            b.pack(side="left", padx=2)
            win.bind_key(b, kind, data)

    # -- input -----------------------------------------------------------------
    @staticmethod
    def _bit(m, data, on: bool) -> None:
        byte, bit = data
        v = m.bus.front.table[byte]
        run7300.front_set(m, {byte: v | (1 << bit) if on else v & ~(1 << bit)})

    def press(self, m, kind, data) -> None:
        if kind == "key":
            self._bit(m, data, True)
        elif kind == "power":
            m.bus.power_key(hold_ticks=HOLD_FOREVER)    # switched off, its IRQ7 wakes the standby WFI

    def release(self, m, kind, data) -> None:
        if kind == "key":
            self._bit(m, data, False)
        elif kind == "power":
            from tools.rza1h.board7300 import POWER_BIT, POWER_PORT
            m.bus.ports.inputs[POWER_PORT] |= 1 << POWER_BIT
            m.bus.power_release_at = None

    def turn(self, emu, m, dial: str, steps: int) -> None:
        if dial == "MAIN":
            run7300.dial(m, steps)
            return
        byte, how = DIALS[dial]
        v = m.bus.front.table[byte]
        if how == "count":
            v = (v + steps) & 0xFF
        else:
            v = max(0, min(255, v + steps * LEVEL_STEP))
        run7300.front_set(m, {byte: v})

    def touch(self, m, x: int, y: int) -> None:
        self.last_touch = (x, y)
        run7300.touch(m, x, y, True)

    def untouch(self, m) -> None:
        run7300.touch(m, *self.last_touch, down=False)

    def goes_on(self, r: dict) -> bool:
        """While the program switches the radio off it waits on the other boards (the standby
        handshake), and a run can end as "stalled"; the bus's time goes on with the next run, and so
        does the program (seen with POWER held 1.5 s)."""
        return r["status"] == "stalled"

    def eeprom_image(self, m) -> bytes:
        return bytes(m.bus.riic[2].targets.memory.get(EEPROM_DEV, b""))

    # -- the machine -------------------------------------------------------------
    def add_arguments(self, ap) -> None:
        ap.add_argument("--load", type=Path, help="start from a snapshot (fast)")
        ap.add_argument("--eeprom", type=Path, help="cold boot with this EEPROM image (RIIC2 0x50)")
        ap.add_argument("--sd", type=Path, help="SD card image (created as a 4 GiB FAT32 card if missing)")

    def emulator(self, a) -> "G.Emulator":
        flash = run7300.flash_from(a.flash)
        board = self
        emu_ref: list = []

        def make_machine():
            image = flash
            if not a.load and emu_ref and emu_ref[0].keep_eeprom and board.flash_kept.exists() \
                    and board.flash_kept.stat().st_size == len(flash):
                image = board.flash_kept.read_bytes()
            m = run7300.machine(image)
            m.flash_at_start = image
            mem = m.bus.riic[2].targets.memory
            if a.load:
                m.load_snapshot(a.load)
            elif emu_ref and emu_ref[0].keep_eeprom and board.eeprom_kept.exists():
                mem[EEPROM_DEV] = bytearray(board.eeprom_kept.read_bytes())
            elif a.eeprom:
                mem[EEPROM_DEV] = bytearray(a.eeprom.read_bytes())
            if not a.load:
                run7300.power_on_at_standby(m)       # POWER pressed when the program first waits for it
            if a.sd:
                insert_sd(m, a.sd)
            elif emu_ref and emu_ref[0].use_card and board.sd_card.exists():
                insert_sd(m, board.sd_card)
            return m

        emu = G.Emulator(self, make_machine, release_power_at=0)
        emu_ref.append(emu)
        return emu


BOARD = Ic7300()
