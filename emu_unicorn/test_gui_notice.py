# SPDX-License-Identifier: GPL-2.0-only
"""The window's notice about a slow Unicorn (the PyPI version, without our patches): there for as long as the
window is, whatever is changed in it, and never with the patched version.

    python -m unittest emu_unicorn.test_gui_notice
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from emu_unicorn import gui, test_gui_panels as panels, unicorn_select
except ImportError as e:                               # the emulator's packages are not installed
    raise unittest.SkipTest(f"emu_unicorn is not usable here: {e}")


class NoticeTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.stop_timers)
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def stop_timers(self):
        """The window's own timer goes on for ever: stop it before its widgets are destroyed."""
        for t in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(t)

    def window(self, kind, name="ic705"):
        self.emu = gui.Emulator(gui.Source(panels.FakeBoard(name, self.dir), panels.Firmware(name, Path("x"), b"\x01" * 64),
                                           panels.args()))
        self.emu.power_on()
        with mock.patch.object(unicorn_select, "kind", kind):
            return gui.Window(self.root, self.emu, gui.Body(gui.Panel.load(name), 1.0), 1.0)

    def seen(self, win):
        self.root.update()
        n = win.notice
        self.assertTrue(n.winfo_ismapped())
        self.assertGreaterEqual(n.winfo_width(), n.winfo_reqwidth())           # the whole text
        self.assertLessEqual(n.winfo_y() + n.winfo_height(), win.panel.winfo_y())       # not on the radio

    def test_only_with_the_slow_version(self):
        for kind in ("patched", "explicit"):
            self.assertIsNone(self.window(kind).notice, kind)

    def test_it_stays(self):
        for name in panels.ALL:                        # the narrowest body too
            win = self.window("pip", name)
            self.seen(win)
            for scale in (1.5, 1.0):
                win.show(win.board, gui.Body(win.body.panel, scale))
                self.seen(win)
            for other in panels.ALL:
                win.show(panels.FakeBoard(other, self.dir), gui.Body(gui.Panel.load(other), 1.0))
                self.seen(win)
            win.hint("something else")
            win.tick()
            self.seen(win)
            self.stop_timers()
            for w in self.root.winfo_children():
                w.destroy()

    def test_the_largest_size_leaves_room_for_it(self):
        panel = gui.Panel.load("ic7300")
        high = round(panel.data["body"]["size"][1] * gui.W / panel.data["screen"]["size"][0] * 2) + gui.ROOM[1]
        for kind, scale in (("patched", 2.0), ("pip", 1.75)):
            with mock.patch.object(unicorn_select, "kind", kind):
                self.assertEqual(gui.fitting_scale(panel, (10_000, high + 1)), scale, kind)


if __name__ == "__main__":
    unittest.main()
