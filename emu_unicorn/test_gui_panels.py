# SPDX-License-Identifier: GPL-2.0-only
"""The emulator window without an emulator: the radios' fronts, what each key and knob is joined to,
choosing the firmware, and changing the radio while the window is open.

    python -m unittest emu_unicorn.test_gui_panels
"""

import copy
import dataclasses
import json
import re
import struct
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    from emu_unicorn import gui, gui_body, gui_firmware, radio
    from emu_unicorn.gui_body import Body, Panel, PanelError
    from emu_unicorn.gui_firmware import Firmware, FirmwareError, Source
    from tools.rza1h import radio_detect
except ImportError as e:                               # the emulator's packages are not installed
    raise unittest.SkipTest(f"emu_unicorn is not usable here: {e}")

ALL = sorted(p.stem for p in gui_body.PANELS.glob("*.toml"))


class PanelTests(unittest.TestCase):
    def test_every_radio_has_a_panel(self):
        self.assertEqual(ALL, ["ic705", "ic7300", "ic9700"])
        self.assertEqual(sorted(radio.SPECS), ALL)

    def test_every_control_is_found_where_it_is_drawn(self):
        for radio in ALL:
            for scale in (1.0, 1.5, 2.0):
                b = Body(Panel.load(radio), scale)
                with self.subTest(radio=radio, scale=scale):
                    self.assertEqual(b.screen[2:], (480 * scale, 272 * scale))
                    self.assertEqual(set(b.keys) | set(b.knobs), b.panel.controls)
                    for k in b.keys.values():
                        x0, y0, x1, y1 = k.box
                        self.assertEqual(b.hit((x0 + x1) / 2, (y0 + y1) / 2), ("key", k.id))
                    for k in b.knobs.values():         # the outer part of a dual knob is found on its ring
                        self.assertEqual(b.hit(k.x + k.r * .95, k.y), ("knob", k.id))
                    x, y, w, h = b.screen
                    self.assertIsNone(b.hit(x + w / 2, y + h / 2))
                    self.assertIsNone(b.hit(0, 0))

    def test_no_two_controls_overlap(self):
        for radio in ALL:
            b = Body(Panel.load(radio), 2.0)
            boxes = [(k.id, k.box) for k in b.keys.values()] + [("screen", (*b.screen[:2], b.screen[0] + b.screen[2],
                                                                           b.screen[1] + b.screen[3]))]
            for i, (n, p) in enumerate(boxes):
                for m, q in boxes[i + 1:]:
                    self.assertFalse(p[0] < q[2] and q[0] < p[2] and p[1] < q[3] and q[1] < p[3], f"{radio}: {n} on {m}")

    def test_a_wrong_panel_is_refused(self):
        good = Panel.load("ic705").data
        self.assertIsNone(gui_body.check(good, "good"))
        def bad(change):
            d = copy.deepcopy(good)
            change(d)
            with self.assertRaises(PanelError):
                gui_body.check(d, "bad")
        bad(lambda d: d["body"].pop("colour"))
        bad(lambda d: d.pop("lamps"))
        bad(lambda d: d["keys"][0].pop("label"))
        bad(lambda d: d["keys"][0].update(colour="red"))
        bad(lambda d: d["keys"][0].update(shape="star"))
        bad(lambda d: d["keys"][0].update(id=d["keys"][1]["id"]))
        bad(lambda d: d["keys"][0].update(box=[1, 1, 10, 10]))
        bad(lambda d: d["window"].pop("files"))
        bad(lambda d: d["window"].update(colour=1))
        with self.assertRaises(PanelError):
            Panel.load("ic000")


class NothingOfIcomsTests(unittest.TestCase):
    """The window's files hold only our own code and data."""

    def test_the_window_files(self):
        here = Path(gui_body.__file__).parent
        files = [*here.glob("gui*.py"), *here.glob("test_gui*.py"), *gui_body.PANELS.iterdir(), Path(radio_detect.__file__)]
        self.assertGreaterEqual(len(files), 10)
        for p in files:
            self.assertIn(p.suffix, (".py", ".toml"), p)          # no picture, font or image file
            text = p.read_text(encoding="utf-8")                   # an error when it is not text
            for what, pattern in (("a version text of a firmware", r"SX[0-9]{4}|V[0-9]\.[0-9]{2}-"),
                                  ("an address in a firmware", r"0x(?:18|20)[0-9A-Fa-f]{6}\b"),
                                  ("packed data", r"[A-Za-z0-9+/=]{100,}|(?:\\x[0-9a-fA-F]{2}){17,}")):
                self.assertIsNone(re.search(pattern, text), f"{p.name}: {what}")


class WiringTests(unittest.TestCase):
    """The panels' names and emu_unicorn/radio.py's."""

    def test_every_control_reaches_something_of_its_own(self):
        for name in ALL:
            b = gui_firmware.board_of(name)
            self.assertIs(gui_firmware.board_of(name), b)
            self.assertEqual(set(b.keys) | set(b.pushes), b.panel.controls, name)
            places = [b.spec.keys[v[1]] for v in b.keys.values() if v and v[0] == "key"]
            places += [b.spec.knob_push[v[1]] for v in b.pushes.values() if v] + [b.spec.keys[n] for _, _, n in b.outside[1]]
            seen = [(type(p).__name__, tuple(sorted(vars(p).items()))) for p in places]
            self.assertEqual(len(seen), len(set(seen)), f"{name}: two controls on one place")
            self.assertEqual({id(p) for p in b.spec.knob_push.values()} - {id(p) for p in places}, set(), name)

    def test_transmit_controls_do_nothing(self):
        """What starts a transmission is drawn and joined to nothing."""
        off = {n: {i for i, v in gui_firmware.board_of(n).keys.items() if v is None} for n in ALL}
        self.assertEqual(off, {"ic705": set(), "ic7300": {"TRANSMIT", "TUNER"}, "ic9700": {"TRANSMIT"}})
        for n in ("ic7300", "ic9700"):
            b = gui_firmware.board_of(n)
            used = {p.data for p in (*b.spec.keys.values(), *b.spec.knob_push.values())}
            self.assertFalse(used & {(13, 0), (16, 0), (17, 2), (17, 3), (17, 4), (17, 5)}, n)

    def test_a_panel_that_does_not_fit_the_machine_is_refused(self):
        good = Panel.load("ic7300")

        def bad(change):
            d = copy.deepcopy(good.data)
            change(d)
            with self.assertRaises(PanelError):
                gui.Board(Panel(good.id, good.name, d), radio.SPECS["ic7300"])
        gui.Board(good, radio.SPECS["ic7300"])
        bad(lambda d: d["keys"][5].update(id="NO SUCH KEY"))
        bad(lambda d: d["window"].update(drawn_only=["TRANSMIT"]))          # TUNER is not in the machine
        bad(lambda d: d["window"].update(drawn_only=["TRANSMIT", "TUNER", "MENU"]))
        bad(lambda d: d["window"].update(images={}))
        bad(lambda d: d["knobs"][0].update(id="NO SUCH KNOB"))


class FakeBoard(gui.Board):
    """A radio's own panel and names, with no machine behind them."""
    def __init__(self, name, folder):
        real = gui_firmware.board_of(name)
        super().__init__(real.panel, real.spec)
        self.usual, self.fail, self.log = {}, False, []
        self.spec = dataclasses.replace(real.spec, eeprom=self, prepare=None, power_on=lambda r: None, off_state=None,
                                        tx_state=None, needs={})
        self.eeprom_kept, self.flash_kept = folder / f"{name}_ee.bin", folder / f"{name}_fl.bin"
        self.settings, self.sd_card = folder / f"{name}.json", folder / f"{name}.img"

    def machine(self, flash):
        if self.fail:
            raise ValueError("cannot be made")
        m = types.SimpleNamespace(steps_done=0, bus=types.SimpleNamespace(ticks=0), flash=flash, eeprom=b"",
                                  uc=types.SimpleNamespace(mem_read=lambda at, n: flash))
        return radio.Radio(self.spec, m)

    def load(self, m, image):                          # the EEPROM's
        m.eeprom = image

    def image(self, m):
        return b"EE " + self.name.encode()

    def _key(self, r, kind, name, down):
        self.log.append(("press" if down else "release", kind, name))

    def turn(self, r, dial, steps):
        self.log.append(("turn", dial, steps))


def args(**kw):
    return types.SimpleNamespace(**{"load": None, "eeprom": None, "sd": None, **kw})


class SourceTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.a, self.b = FakeBoard("ic705", self.dir), FakeBoard("ic7300", self.dir)

    def source(self, board, flash=b"\x01" * 64, **kw):
        return Source(board, Firmware(board.name, Path("x"), flash), args(**kw))

    def test_the_window_starts_at_1x(self):
        self.assertEqual(gui.every_option().parse_args([]).scale, 1.0)
        self.assertEqual(gui.every_option().parse_args(["--scale", "2"]).scale, 2.0)

    def test_a_missing_file_is_an_error(self):
        self.a.usual = {"eeprom": self.dir / "none.bin"}
        with self.assertRaisesRegex(FirmwareError, "none.bin is missing"):
            self.source(self.a)
        with self.assertRaisesRegex(FirmwareError, "gone.bin is missing"):
            self.source(self.b, load=self.dir / "gone.bin")

    def test_a_kept_flash_is_used_for_its_own_firmware_only(self):
        one, two = self.source(self.a), self.source(self.a, b"\x02" * 64)
        one.keep_flash(b"\x03" * 64)
        self.assertEqual(one.make(True, False).m.flash, b"\x03" * 64)
        self.assertEqual(one.make(False, False).m.flash, b"\x01" * 64)
        self.assertEqual(two.make(True, False).m.flash, b"\x02" * 64)

    def test_changing_the_radio(self):
        emu = gui.Emulator(self.source(self.a))
        emu.power_on()
        emu.keep_eeprom = True
        old = emu.m
        emu.at(5, lambda: None)
        self.b.fail = True                                 # the new machine cannot be made: the old one stays
        with self.assertRaises(ValueError):
            emu.change(self.source(self.b))
        self.assertIs(emu.m, old)
        self.assertIs(emu.board, self.a)
        self.b.fail = False
        self.b.settings.write_text(json.dumps({"keep_eeprom": True, "speed": "max"}), encoding="utf-8")
        emu.change(self.source(self.b))
        self.assertIsNot(emu.m, old)
        self.assertIs(emu.board, self.b)
        self.assertTrue(emu.running.is_set())
        self.assertEqual(emu.timed, [])                    # nothing due from the old machine
        self.assertFalse(emu.realtime)                     # the new radio's own settings
        self.assertTrue(emu.keep_eeprom)
        self.assertEqual(self.a.eeprom_kept.read_bytes(), b"EE ic705")
        self.assertFalse(self.b.eeprom_kept.exists())

    def test_an_unknown_file_is_an_error(self):
        p = self.dir / "x.bin"
        p.write_bytes(b"\0" * 100)
        detector = mock.patch.object(gui_firmware, "detect", side_effect=FirmwareError("not known"))
        with detector, self.assertRaisesRegex(FirmwareError, "x.bin: not known"):
            gui_firmware.open_firmware(p)

    def test_a_radio_without_an_emulator_is_an_error(self):
        with mock.patch.object(radio, "SPECS", {"ic705": None}), self.assertRaisesRegex(FirmwareError, "IC-9700.*no emulator"):
            gui_firmware.board_of.__wrapped__("ic9700")


def made_up(radio, side=0, program=None, fonts=True, second=None):
    """A flash image with a radio's shape and nothing of a firmware's: a program that is a vector table
    and zeros, stored as an LZSS stream of literals, and fonts that are only their first bytes."""
    shape = radio_detect.SHAPES[radio]
    program = program if program is not None else struct.pack("<8I", *[0xE59FF018] * 8) + bytes(4096)
    stream = b"".join(b"\xff" + program[i:i + 8] for i in range(0, len(program), 8))
    stream += bytes(-len(stream) % 4)
    block = struct.pack("<II", len(stream), len(program))[8 - 4 * shape.words:] + stream
    if shape.second_block if second is None else second:
        block += struct.pack("<II", 4, 8) + bytes(4)
    at = shape.sides[side]
    img = bytearray(b"\xff" * radio_detect.FLASH_SIZE)
    img[at:at + len(block)] = block
    for f in shape.fonts if fonts else ():
        img[at + f:at + f + 8] = struct.pack("<I", 1000) + radio_detect.TRUETYPE
    return bytes(img)


class DetectTests(unittest.TestCase):
    def test_every_radio_and_side(self):
        self.assertEqual(sorted(radio_detect.SHAPES), ALL)
        for radio, shape in radio_detect.SHAPES.items():
            for side in range(len(shape.sides)):
                self.assertEqual(gui_firmware.detect(made_up(radio, side)), (radio, "flash"), side)

    def test_one_sign_alone_is_not_enough(self):
        for radio in radio_detect.SHAPES:
            self.assertIsNone(radio_detect.radio_of(made_up(radio, fonts=False)), radio)
            self.assertIsNone(radio_detect.radio_of(made_up(radio, program=bytes(4128))), radio)
        self.assertIsNone(radio_detect.radio_of(made_up("ic705", second=True)))
        self.assertIsNone(radio_detect.radio_of(made_up("ic9700", second=False)))

    def test_anything_else_is_an_error(self):
        for junk in (b"", b"\0" * 100, b"\xff" * radio_detect.FLASH_SIZE, bytes(radio_detect.FLASH_SIZE),
                     made_up("ic705")[:-1], bytes(range(256)) * 4096):
            with self.assertRaises(FirmwareError):
                gui_firmware.detect(junk)

    def test_a_copy_with_only_some_dat_tools_says_so(self):
        """A copy that has only some radios' DAT tools (the public one, with the IC-7300's alone): an
        unreadable DAT is told so, naming the radios it does read; a flash image still needs no DAT tool."""
        from tools.ic7300dat import format as f7300
        with mock.patch.object(gui_firmware, "dat_tools", return_value={"ic7300": f7300}):
            with self.assertRaisesRegex(FirmwareError, "reads the DATs of IC-7300"):
                gui_firmware.detect(b"\1" * 4096)
            self.assertEqual(gui_firmware.detect(made_up("ic9700")), ("ic9700", "flash"))

    def test_a_dat_tool_without_its_names_is_an_error(self):
        """A tool that does not say its radio or give its images stops the program: it is not left out."""
        import importlib
        import types
        real = importlib.import_module

        def nameless(name, *a):
            return types.ModuleType(name) if name.endswith("dat.format") else real(name, *a)
        gui_firmware.dat_tools.cache_clear()
        with mock.patch.object(importlib, "import_module", side_effect=nameless):
            with self.assertRaisesRegex(FirmwareError, "has no RADIO or emulator_images"):
                gui_firmware.dat_tools()
        gui_firmware.dat_tools.cache_clear()

    def test_a_present_but_broken_dat_tool_is_not_hidden(self):
        """A DAT tool whose own import fails is a real error, not taken for a missing tool."""
        import importlib
        real = importlib.import_module

        def broken(name, *a):
            if name.endswith("dat.format"):
                raise ModuleNotFoundError("a part of the tool is missing")
            return real(name, *a)
        gui_firmware.dat_tools.cache_clear()
        with mock.patch.object(importlib, "import_module", side_effect=broken):
            with self.assertRaises(ModuleNotFoundError):
                gui_firmware.dat_tools()
        gui_firmware.dat_tools.cache_clear()


class WindowTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.boards = {r: FakeBoard(r, Path(t.name)) for r in ALL}

    def open(self, radio):
        self.board = self.boards[radio]
        self.emu = gui.Emulator(Source(self.board, Firmware(radio, Path("x"), b"\x01" * 64), args()))
        self.emu.power_on()
        self.win = gui.Window(self.root, self.emu, Body(Panel.load(radio), 1.0), 1.0)

    def work(self):
        """What the emulator's thread would do: the queue, a slice, what is due; until nothing waits."""
        while not self.emu.actions.empty() or self.emu.timed:
            while not self.emu.actions.empty():
                self.emu.actions.get()()
            if self.emu.r is None:
                break
            self.emu.m.bus.ticks += 160_000                # 5 ms
            due = [t for t in self.emu.timed if t[0] <= self.emu.m.bus.ticks]
            self.emu.timed = [t for t in self.emu.timed if t[0] > self.emu.m.bus.ticks]
            for _, fn in due:
                fn()

    def click(self, x, y):
        e = types.SimpleNamespace(x=x, y=y)
        self.win.mouse_down(e)
        self.win.mouse_up(e)
        self.work()

    def test_every_key_and_push_reaches_its_place(self):
        for name in ALL:
            self.open(name)
            self.emu.boot_from = None                      # it has booted
            for i, k in self.win.body.keys.items():
                self.board.log.clear()
                self.click((k.box[0] + k.box[2]) / 2, (k.box[1] + k.box[3]) / 2)
                want = self.board.keys[i]
                self.assertEqual(self.board.log, [("press", *want), ("release", *want)] if want else [], f"{name} {i}")
            for i, k in self.win.body.knobs.items():
                self.board.log.clear()
                self.click(k.x + k.r * .95, k.y)
                want = self.board.pushes[i]
                self.assertEqual(self.board.log, [("press", *want), ("release", *want)] if want else [], f"{name} {i}")
                self.win.rotate(i, 2)
                self.work()
                self.assertEqual(self.board.log[-1], ("turn", i, 2))

    def test_the_radio_changes_in_the_open_window(self):
        self.open("ic705")
        first = self.win.panel
        new = self.boards["ic7300"]
        self.win.press("key", "MENU")                    # still queued when the radio changes
        self.emu.change(Source(new, Firmware("ic7300", Path("y"), b"\x02" * 64), args()))
        self.win.show(new, Body(Panel.load("ic7300"), 1.0))
        self.work()
        self.assertEqual(new.log, [])                      # the old radio's key does not reach the new one
        self.assertFalse(first.winfo_exists())
        self.assertEqual(self.root.title(), "IC-7300 emulator")

    def test_no_key_while_the_ic9700_boots(self):
        self.open("ic9700")
        self.win.press("key", "MENU")
        self.win.release("key", "MENU")
        self.work()
        self.assertEqual(self.board.log, [])
        self.win.press("power", "POWER")                   # POWER always
        self.win.release("power", "POWER")
        self.work()
        self.assertEqual(self.board.log, [("press", "power", "POWER"), ("release", "power", "POWER")])
        self.emu.m.steps_done = self.board.spec.boot_steps
        self.win.press("key", "MENU")
        self.win.release("key", "MENU")
        self.work()
        self.assertEqual(self.board.log[2:], [("press", "key", "MENU"), ("release", "key", "MENU")])

    def test_power_wakes_a_radio_whose_sleep_ends_in_a_reset(self):
        for name in ALL:
            self.open(name)
            self.emu.boot_from = None
            old = self.emu.r
            old.m.eeprom = b"EE switched off"
            off = mock.patch.object(radio.Radio, "is_off", lambda r: r is old)
            with off, mock.patch.object(self.board, "image", lambda m: m.eeprom), \
                    mock.patch.object(radio.Radio, "flash_image", lambda r: b"\x07" * 64):
                self.win.press("power", "POWER")
                self.win.release("power", "POWER")
                self.work()
                if name == "ic705":
                    self.assertIsNot(self.emu.r, old)
                    self.assertEqual((self.emu.m.eeprom, self.emu.m.flash), (b"EE switched off", b"\x07" * 64))
                    self.assertTrue(self.emu.running.is_set())
                    self.assertEqual(self.board.log, [])
                else:                                      # these wake by the key itself
                    self.assertIs(self.emu.r, old)
                    self.assertEqual(self.board.log, [("press", "power", "POWER"), ("release", "power", "POWER")])
                    continue
                now = self.emu.r                           # running: POWER is a key again
                self.win.press("power", "POWER")
                self.win.release("power", "POWER")
                self.work()
                self.assertIs(self.emu.r, now)
                self.assertEqual(self.board.log, [("press", "power", "POWER"), ("release", "power", "POWER")])

    def test_the_front_is_not_drawn_again_while_it_runs(self):
        self.open("ic7300")
        with mock.patch.object(gui, "Body", side_effect=AssertionError("drawn again")):
            for _ in range(5):
                self.win.tick()
        made = len(self.win.pictures)
        for _ in range(5):
            self.win.tick()
        self.assertEqual(len(self.win.pictures), made)


if __name__ == "__main__":
    unittest.main()
