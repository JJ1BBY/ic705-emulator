# SPDX-License-Identifier: GPL-2.0-only
"""The emulator window checked on the real machines, in under a minute a command. What can be checked with
made-up images is in emu_unicorn/test_gui_panels.py; this needs the radios' own images under work/, and a
missing one is an error, never a skipped check.

    .venv/Scripts/python -m emu_unicorn.gui_check switch [--dat FILE ...] [--out DIR]
        one window: every radio's firmware in turn, each from a cold boot to its main screen; the body, the
        machine and the screen change together, and a file that is no firmware changes nothing
        (--dat: these update files in place of the flash images of the radios they are for)
    .venv/Scripts/python -m emu_unicorn.gui_check menu --radio ic9700 [--out DIR]
        one radio: its controls, no key while it boots (where the panel says so), POWER off and on, Reset, and
        every item of the Settings and View menus
    .venv/Scripts/python -m emu_unicorn.gui_check front --radio ic9700 [--out DIR]
        one radio: mouse events on the front as Tk gives them. Every key short and long, every knob dragged round
        and pushed, touches, the microphone's keys: what the machine is given, for how long, and that it runs on
        and never transmits; then the window at 2x and 1x again

The menus' own commands are called (what a click runs); the folder dialogs are answered here. The window's
files (kept settings, SD card) go to a new temporary folder, so nobody's own are touched. --out keeps a
picture of each step: it shows the firmware's screen, so it does not go into Git.
Exit code 0 when everything was as it should be.
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import math
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image, ImageTk

from emu_unicorn import gui, gui_firmware, radio, unicorn_select

FLASH = {"ic705": Path("work/705J140.flash.bin"), "ic7300": Path("work/ic7300/7300_143.flash.bin"),
         "ic9700": Path("work/ic9700/9700_150.flash.bin")}      # the flash image each check starts from
SAME = 400                         # pixels of the screen that may differ and it is still the same one (the clock)
BUSY = 8                           # every wait below is for a PC with nothing else to do; a busy one gets so many times it


class Check:
    def __init__(self, out: Path | None):
        self.out, self.bad, self.t0 = out, 0, time.perf_counter()
        self.errors: list[str] = []
        self.root = tk.Tk()
        self.emu = self.win = None

    def say(self, ok: bool, what: str) -> None:
        self.bad += not ok
        print(f"[{time.perf_counter() - self.t0:5.1f}] {'ok  ' if ok else 'BAD '} {what}", flush=True)

    # -- the window ------------------------------------------------------------------
    def start(self, path: Path, *more: str) -> None:
        self.emu, self.win = gui.window(self.root, [str(path), *more])
        self.say(self.win.body.screen[2:] == gui.LCD, "the window opens at 1x")
        self.notice("at the start")
        self.fast()
        self.emu.start()
        self.emu.do(self.emu.power_on)

    def notice(self, when: str) -> None:
        """The notice about a slow Unicorn: there, whole and beside the radio's body, exactly when it runs on one."""
        slow, n = unicorn_select.kind == "pip", self.win.notice
        self.root.update()
        if n is None or not slow:
            self.say(n is None and not slow, f"{when}: no notice, Unicorn is the {unicorn_select.kind} one")
            return
        body, root = self.win.panel, self.root
        whole = n.winfo_ismapped() and n.winfo_width() >= n.winfo_reqwidth() and n.winfo_height() >= n.winfo_reqheight()
        apart = n.winfo_rooty() + n.winfo_height() <= body.winfo_rooty()
        inside = n.winfo_rooty() >= root.winfo_rooty() and n.winfo_rootx() + n.winfo_width() <= root.winfo_rootx() + root.winfo_width()
        self.say(bool(whole and apart and inside), f"{when}: the notice about the slow Unicorn is there, above the radio "
                 f"({n.winfo_width()} x {n.winfo_height()}, needs {n.winfo_reqwidth()})")

    def fast(self) -> None:
        self.emu.realtime = False

    def pump(self, seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            self.root.update()
            time.sleep(0.005)

    def until(self, test, limit: float = 25.0) -> bool:
        end = time.perf_counter() + limit * BUSY
        while time.perf_counter() < end:
            self.root.update()
            time.sleep(0.005)
            if test():
                return True
        return False

    def run_for(self, seconds: float) -> None:
        """So many emulated seconds, and the window's next look at the machine."""
        m, end = self.emu.m, self.emu.m.bus.ticks + seconds * gui.P0_HZ
        self.until(lambda: self.emu.m is not m or m.bus.ticks >= end)
        self.pump(0.35)

    def booted(self) -> bool:
        spec = self.win.board.spec
        ok = self.until(lambda: self.emu.r is not None and self.emu.m.steps_done >= spec.boot_steps + 300_000_000
                        and self.emu.takes_keys(), 40)
        self.pump(0.3)
        return ok

    def screen(self) -> np.ndarray:
        """The radio's screen as the window has it (scale 1); dark when there is none."""
        if self.win.photo is None:
            return np.zeros((gui.H, gui.W, 3), int)
        im = ImageTk.getimage(self.win.photo).convert("RGB")
        return np.asarray(im if im.size == gui.LCD else im.resize(gui.LCD, Image.NEAREST)).astype(int)

    def differs(self, a: np.ndarray) -> int:
        return int((np.abs(self.screen() - a).sum(axis=2) > 60).sum())

    def picture(self, name: str) -> None:
        if self.out is not None:
            w = self.win
            w.body.still(Image.fromarray(self.screen().astype(np.uint8)), self.emu.lamps,
                         angles={i: k["angle"] for i, k in w.marks.items()}).save(self.out / f"{name}.png")

    def click(self, name: str) -> None:
        b = self.win.body
        x, y = ((b.keys[name].box[0] + b.keys[name].box[2]) / 2, (b.keys[name].box[1] + b.keys[name].box[3]) / 2) \
            if name in b.keys else (b.knobs[name].x, b.knobs[name].y)
        e = SimpleNamespace(x=x, y=y)
        self.win.mouse_down(e)
        self.pump(0.02)
        self.win.mouse_up(e)

    # -- the mouse as Tk gives it, and what the machine was given --------------------
    def mouse(self, widget, what: str, x: float, y: float) -> None:
        widget.event_generate({"down": "<ButtonPress-1>", "move": "<B1-Motion>", "up": "<ButtonRelease-1>"}[what],
                              x=round(x), y=round(y))

    @contextlib.contextmanager
    def given(self):
        """What the machine is given meanwhile: [emulated seconds, what, its name or place, down or steps]."""
        got: list = []

        def spy(name, plain):
            def fn(r, *a):
                got.append((r.m.bus.ticks / gui.P0_HZ, name, a[:-1] if name != "touch" else a[:2], a[-1]))
                return plain(r, *a)
            return fn
        with contextlib.ExitStack() as st:
            for n in ("key", "knob_push", "turn", "touch"):
                st.enter_context(mock.patch.object(radio.Radio, n, spy(n, getattr(radio.Radio, n))))
            yield got

    def press_once(self, widget, x, y, what: str, name, long_press: bool, after: float = 0.4) -> str:
        """Mouse down and up at once; "" when the machine got that key down and up, held as long as it should be,
        and runs on without transmitting; else what is wrong. A short press lasts as long as the mouse is down, if
        that is longer than the shortest one: flat out the machine's clock runs several times as fast as the PC's,
        so a mouse-up that a busy PC brings 0.05 s late is 0.25 s to the machine. So the end of the press is
        counted from when the mouse-up reached the machine's thread."""
        b = self.win.board
        self.win.long.set(long_press)
        hold = b.long_press if long_press else gui.TOUCH_HOLD if what == "touch" else gui.KEY_HOLD
        ups: list = []
        plain = gui.InputQueue.release

        def release(q):
            ups.append(self.emu.m.bus.ticks / gui.P0_HZ)
            return plain(q)
        with self.given() as got, mock.patch.object(gui.InputQueue, "release", release):
            self.mouse(widget, "down", x, y)
            self.pump(0.02)
            self.mouse(widget, "up", x, y)
            done = self.until(lambda: any(g[1] == what and g[3] is False for g in got), 15)
            self.run_for(after)
        self.win.long.set(False)
        want = [(what, name, True), (what, name, False)]
        if not done or [g[1:] for g in got] != want:
            return f"the machine got {[g[1:] for g in got]}"
        held = got[1][0] - got[0][0]
        due = hold if long_press else max(hold, ups[0] - got[0][0])
        if not hold <= held <= due + 0.1:
            return f"held {held:.3f} s, not {due:.3f}"
        return self.trouble()

    def trouble(self) -> str:
        r = self.emu.r
        return self.emu.status if not self.emu.running.is_set() or "error" in self.emu.status else \
            "it transmits" if r.tx_state() else ""

    def item(self, menu: str, label: str) -> None:
        """Choose a menu's item by the beginning of its label."""
        bar = self.win.bar
        m = bar.nametowidget(bar.entrycget(menu, "menu"))
        found = [i for i in range(m.index("end") + 1) if m.type(i) != "separator" and m.entrycget(i, "label").startswith(label)]
        if len(found) != 1:
            raise SystemExit(f"menu {menu}: {len(found)} items begin with {label!r}")
        m.invoke(found[0])

    def main_screen(self, name: str) -> None:
        lit = self.differs(np.zeros((gui.H, gui.W, 3), int))
        self.say(lit > 5000, f"{name}: a screen is there ({lit} pixels lit)")

    def controls(self, name: str) -> None:
        home = self.screen()
        self.win.rotate("MAIN", 20)
        self.run_for(0.8)
        self.say(self.differs(home) > 50, f"{name}: the main dial changes the screen ({self.differs(home)} pixels)")
        home = self.screen()
        self.click("MENU")
        self.run_for(1.2)
        self.say(self.differs(home) > 20000, f"{name}: MENU opens ({self.differs(home)} pixels)")
        self.click("EXIT")
        self.run_for(1.2)
        self.say(self.differs(home) < SAME, f"{name}: EXIT goes back ({self.differs(home)} pixels differ)")

    def finish(self) -> int:
        if self.emu is not None:
            self.emu.stop = True
            self.emu.join(timeout=10)
            self.emu.r = None
        self.root.destroy()
        self.emu = self.win = None
        gc.collect()                                       # the machines hold the card's image file open
        print(f"{'all as it should be' if not self.bad else f'{self.bad} BAD'}, {time.perf_counter() - self.t0:.0f} s")
        return 1 if self.bad else 0


def switch(c: Check, a) -> None:
    need(a.dat)
    files = {n: FLASH[n] for n in radio.SPECS} | {gui_firmware.open_firmware(p).radio: p for p in a.dat}
    need(files.values(), *(gui_firmware.board_of(n) for n in files))
    names = list(files)
    c.start(files[names[0]])
    for i, n in enumerate((*names, names[0])):             # and back to the first
        if i:
            old, body = c.emu.m, c.win.body
            c.win.open(files[n])
            c.until(lambda: not c.win.loading)
            c.fast()
            c.say(c.emu.m is not old and c.win.body is not body, f"{n}: a new machine and a new body")
            c.notice(n)
        c.say(c.win.board.name == c.win.body.panel.id == c.emu.board.name == n
              and c.root.title().startswith(c.win.board.label) and not c.errors, f"{n}: the window is this radio's")
        c.say(c.booted(), f"{n}: booted")
        c.main_screen(n)
        c.controls(n)
        c.picture(f"switch_{i + 1}_{n}")
    old, body = c.emu.m, c.win.body
    c.win.open(Path(__file__))
    c.until(lambda: not c.win.loading)
    c.say(len(c.errors) == 1 and c.emu.m is old and c.win.body is body and c.emu.running.is_set(),
          f"a file that is no firmware: an error, and the radio runs on ({c.errors})")


def menu(c: Check, a) -> None:
    n = a.radio
    flash = FLASH[n]
    b = gui_firmware.board_of(n)
    need([flash], b)
    c.start(flash)
    c.until(lambda: c.emu.r is not None)
    if b.quiet_boot:
        pressed = []
        with mock.patch.object(radio.Radio, "key", lambda r, k, down: pressed.append(k)):
            c.click("MENU")
            c.pump(0.4)
        c.say(not pressed and "booted" in c.win.note, f"no key while it boots ({c.win.note!r})")
    c.say(c.booted(), "booted")
    c.main_screen(n)
    c.controls(n)
    for k in (k for k, v in b.keys.items() if v is None):
        home = c.screen()
        c.click(k)
        c.run_for(0.5)
        c.say(c.differs(home) < SAME and "drawn only" in c.win.note, f"{k} does nothing")
    # keep the settings: they are written when the machine goes
    c.item("Settings", "Keep the radio's SET items")
    c.item("Settings", "Speed: fastest")
    if c.emu.r.is_off() is not None:                       # POWER held, then pressed again
        home = c.screen()
        c.win.long.set(True)
        c.click("POWER")
        c.say(c.until(lambda: c.emu.r.is_off(), 15), "POWER held switches it off")
        c.pump(0.4)
        c.say(c.differs(home * 0) == 0 and not c.emu.lamps, "switched off: the screen and the lamps are dark")
        c.win.long.set(False)
        c.run_for(1.0)
        c.click("POWER")
        woke = c.until(lambda: c.emu.r is not None and not c.emu.r.is_off() and c.emu.takes_keys(), 25)
        if woke and not b.quiet_boot:
            c.run_for(b.spec.boot_steps / 12 / gui.P0_HZ)
        c.pump(0.4)
        c.say(woke and c.differs(home) < SAME, f"POWER switches it on again, the same screen ({c.differs(home)} pixels differ)")
    else:
        home = c.screen()
    old = c.emu.m
    c.win.reset()
    c.until(lambda: c.emu.m is not None and c.emu.m is not old)
    c.say(b.eeprom_kept.stat().st_size == b.spec.eeprom.total, "Reset: the settings were written")
    c.say(c.booted() and c.differs(home) < SAME, f"Reset: it boots with them, the frequency too ({c.differs(home)} pixels differ)")
    # the SD card: a folder in (the radio restarts with the card), everything out
    pc = b.sd_card.parent
    (pc / "Notes").mkdir()
    (pc / "Notes" / "hello.txt").write_text("hello", encoding="ascii")
    old = c.emu.m
    with mock.patch.object(gui.filedialog, "askdirectory", return_value=str(pc / "Notes")):
        c.item("Settings", "Copy a PC folder to the card")
    c.say(c.until(lambda: "files copied" in c.win.note or "card:" in c.win.note) and c.emu.m is not old
          and c.emu.m.bus.sdhi.card is not None, f"a PC folder to the card, and the radio starts again with it ({c.win.note!r})")
    (pc / "out").mkdir()
    with mock.patch.object(gui.filedialog, "askdirectory", return_value=str(pc / "out")):
        c.item("Settings", "Copy the card to a PC folder")
    c.until(lambda: "out" in c.win.note)
    got = sorted(p.relative_to(pc / "out").as_posix() for p in (pc / "out").rglob("*.txt"))
    c.say(got == [f"{b.card_folder}/Notes/hello.txt"], f"the card to a PC folder ({got})")
    if b.gps:
        gps(c)
    c.say(c.booted(), "booted with the card in")
    c.main_screen(n)
    c.item("Settings", "Speed: 1x")
    c.say(c.emu.realtime, "Speed: 1x")
    c.item("View", "Size: 1.5x")
    c.until(lambda: c.win.photo is not None, 5)
    c.say(c.win.body.screen[2:] == (720, 408), "View > Size: 1.5x")
    c.notice("after the reset, at 1.5x")
    c.main_screen(n)
    saved = gui.read_settings(b)
    c.say(saved.get("keep_eeprom") and saved.get("card") and saved.get("speed") == "1x", f"the choices are saved ({saved})")
    c.picture(f"menu_{n}")


# a touch that opens a list on the main screen (the mode's name)
MODE_NAME = {"ic705": (60, 20), "ic7300": (100, 14), "ic9700": (40, 40)}
LOCKS = ("SPEECH/LOCK", "SPEECH")      # held: the dial's lock, so it comes last


def front(c: Check, a) -> None:
    n = a.radio
    flash = FLASH[n]
    b = gui_firmware.board_of(n)
    need([flash], b)
    c.start(flash)
    c.say(c.booted(), "booted")
    c.main_screen(n)
    c.picture(f"front_{n}_00_main")
    touches(c, n, "1x")
    for dial in b.panel.dials:
        knob(c, dial)
    w, shots = c.win, 0
    keys = sorted((k for k, v in b.keys.items() if v is not None and v[0] == "key"), key=lambda k: k in LOCKS)
    for long_press in (False, True):
        still = []
        for k in keys:
            x0, y0, x1, y1 = w.body.keys[k].box
            home = c.screen()
            bad = c.press_once(w.panel, (x0 + x1) / 2, (y0 + y1) / 2, "key", (b.keys[k][1],), long_press)
            changed = c.differs(home)
            if bad:
                c.say(False, f"{k} {'long' if long_press else 'short'}: {bad}")
            if changed < 50:
                still.append(k)
            shots += 1
            c.picture(f"front_{n}_{shots:02d}_{'long' if long_press else 'short'}_{''.join(x if x.isalnum() else '-' for x in k)}")
            c.click("EXIT")
            c.run_for(0.5)
        c.say(not c.trouble(), f"{len(keys)} keys {'long' if long_press else 'short'}, each given to the machine; "
                               f"no change on the screen: {', '.join(still) or 'none'}")
    for label, kind, name in b.outside[1]:
        button = next(x for x in w.outside.winfo_children() if x.winfo_class() == "Button" and x.cget("text") == label)
        bad = c.press_once(button, 5, 5, "key", (name,), False)
        c.say(not bad, f"{label}: {bad or 'given to the machine'}")
    # another start, for a main screen; twice the size, and back
    old = c.emu.m
    c.win.reset()
    c.until(lambda: c.emu.m is not None and c.emu.m is not old)
    c.say(c.booted(), "Reset: booted")
    home = c.screen()
    for label, scale in (("2x", 2), ("1x", 1)):
        c.item("View", f"Size: {label}")
        c.until(lambda: c.win.photo is not None, 5)
        c.pump(0.3)
        c.say(w.body.screen[2:] == (480 * scale, 272 * scale) and c.differs(home) < SAME,
              f"View > Size: {label}, the same screen ({c.differs(home)} pixels differ)")
        c.picture(f"front_{n}_size_{label}")
        touches(c, n, label)
        c.controls(f"{n} at {label}")
        home = c.screen()


def touches(c: Check, n: str, size: str) -> None:
    s = c.win.body.scale
    for long_press in (False, True):
        home = c.screen()
        x, y = MODE_NAME[n]
        bad = c.press_once(c.win.canvas, x * s, y * s, "touch", (x, y), long_press, 0.8)
        c.say(not bad and (long_press or c.differs(home) > 2000),
              f"{'long' if long_press else 'short'} touch at {size}: {bad or f'{c.differs(home)} pixels change'}")
        c.picture(f"touch_{n}_{size}_{'long' if long_press else 'short'}")
        c.click("EXIT")
        c.run_for(0.8)


def knob(c: Check, dial: str) -> None:
    w, k = c.win, c.win.body.knobs[dial]
    at = next((r for r in (k.r * f for f in (0.5, 0.7, 0.85, 0.95)) if w.body.hit(k.x + r, k.y) == ("knob", dial)), None)
    if at is None:
        c.say(False, f"{dial}: no place to take hold of it")
        return
    for turn in (1, -1):                                   # a quarter round and back
        with c.given() as got:
            c.mouse(w.panel, "down", k.x + at, k.y)
            for i in range(1, 19):
                t = math.radians(5 * i * turn)
                c.mouse(w.panel, "move", k.x + at * math.cos(t), k.y + at * math.sin(t))
                c.pump(0.01)
            c.mouse(w.panel, "up", k.x, k.y + at * turn)
            c.run_for(0.5)
        steps = sum(g[3] for g in got if g[1:3] == ("turn", (dial,)))
        want = 90 / gui.DRAG_DEG.get(dial, 20.0)
        c.say(len(got) > 0 and all(g[1:3] == ("turn", (dial,)) for g in got) and abs(steps * turn - want) <= 1.5
              and not c.trouble(), f"{dial} dragged {90 * turn:+d} degrees: {steps:+d} steps {c.trouble()}")
    if w.board.pushes[dial] is not None:
        for long_press in (False, True):
            bad = c.press_once(w.panel, k.x + at, k.y, "knob_push", (dial,), long_press)
            c.say(not bad, f"{dial} pushed {'long' if long_press else 'short'}: {bad or 'given to the machine'}")
            c.click("EXIT")
            c.run_for(0.5)


def gps(c: Check) -> None:
    g = c.emu.m.bus.gps
    with mock.patch.object(gui.simpledialog, "askstring", return_value="12.5, -34.25"):
        c.item("Settings", "GPS position by hand")
    c.until(lambda: (g.lat, g.lon) == (12.5, -34.25), 5)
    c.say((g.lat, g.lon) == (12.5, -34.25), f"GPS position by hand ({g.lat}, {g.lon})")
    with mock.patch.object(gui.simpledialog, "askstring", return_value="north"):
        c.item("Settings", "GPS position by hand")
    c.say("not understood" in c.win.note and (g.lat, g.lon) == (12.5, -34.25), "a position that is none is refused")
    had = g.fix
    c.item("Settings", "GPS has a fix")
    c.until(lambda: g.fix != had, 5)
    c.say(g.fix != had, f"GPS fix {had} -> {g.fix}")
    c.item("Settings", "GPS has a fix")
    c.item("Settings", "GPS time = this PC's clock")
    now = time.gmtime()
    c.until(lambda: g.date == (now.tm_mday, now.tm_mon, now.tm_year % 100), 5)
    c.say(g.date == (now.tm_mday, now.tm_mon, now.tm_year % 100), f"GPS time from the PC ({g.date})")


def need(files, *boards) -> None:
    missing = [str(p) for p in (*files, *(p for b in boards for p in b.usual.values())) if not Path(p).is_file()]
    if missing:
        raise SystemExit("missing, and this check needs them: " + ", ".join(missing))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("switch", help="every radio in turn in one window")
    p.add_argument("--dat", type=Path, nargs="+", default=[], metavar="FILE", help="update files to use for their radios")
    p.set_defaults(func=switch)
    q = sub.add_parser("menu", help="one radio's controls and menus")
    q.add_argument("--radio", required=True, choices=list(radio.SPECS))
    q.set_defaults(func=menu)
    f = sub.add_parser("front", help="one radio's keys, knobs and touches by the mouse, and the window at 2x")
    f.add_argument("--radio", required=True, choices=list(radio.SPECS))
    f.set_defaults(func=front)
    for x in (p, q, f):
        x.add_argument("--out", type=Path, help="keep a picture of each step in this folder")
    a = ap.parse_args(argv)
    return check(a.func, a)


def check(func, a) -> int:
    """Run func(Check, a) on a window whose own files are in a new temporary folder; a.out: where pictures go, or None."""
    if a.out is not None:
        a.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        for n in radio.SPECS:                              # the window's own files: here, not the user's
            b = gui_firmware.board_of(n)
            for k in ("eeprom_kept", "flash_kept", "sd_card", "settings"):
                setattr(b, k, Path(t) / getattr(b, k).name)
        c = Check(a.out)
        with mock.patch.object(gui.messagebox, "showerror", lambda title, text, **kw: c.errors.append(text)):
            func(c, a)
        return c.finish()


if __name__ == "__main__":
    sys.exit(main())
