# SPDX-License-Identifier: GPL-2.0-only
"""The emulator as a separate process, for scripts and tests. A program that
drives it does not import Unicorn (or anything GPL); it starts this program and
talks to it with one JSON object per line on stdin/stdout:

    {"cmd": "boot", "flash": "...", "eeprom": "...", "spi4": "...", "steps": 5100000000, "sd": "card.img"}
        optional "subcpu": true (or the path of a sub-CPU flash image): the real sub-CPU firmware on
        the panel link instead of the inferred model (emu_unicorn/sublink.py; default image
        work/subcpu_flash.bin, prepared by you: see README), with "sub_letter": "J" (default) or
        "none" (the version letter the main is given). Without "subcpu" the environment variable
        IC705_SUBCPU ("1" or an image path) decides. "sub_switch": true (or IC705_SUB_SWITCH=1)
        boots with the inferred model and puts the real sub-CPU in its place at the end of the
        boot (sublink.switch_in: about as quick as the model's boot, but the start-up exchange is
        the model's)
    {"cmd": "load", "flash": "...", "spi4": "...", "snapshot": "..."}
        (a snapshot saved with the real sub-CPU brings it back with it)
    {"cmd": "save", "snapshot": "..."}
    {"cmd": "run", "ms": 500}                 (emulated milliseconds)
    {"cmd": "key", "name": "MENU", "ms": 150} (press, hold, release)
    {"cmd": "touch", "x": 118, "y": 40, "ms": 100}
    {"cmd": "key_down", "name": "QUICK"}       press and keep down (no emulated time passes); with
    {"cmd": "key_up"}                          `run` in between the caller can look at the screen while
    {"cmd": "touch_down", "x": 118, "y": 40}   a key or the finger is held
    {"cmd": "touch_up"}
    {"cmd": "gps", "fix": true, "lat": 35.0, "lon": 138.0, "utc": [2026, 12, 4, 5, 30, 0]}
                                               the emulated GPS receiver; every field optional. utc: the
                                               date and time of its sentences from now on
    {"cmd": "read", "addr": 539376320, "len": 4}      -> {"hex": "..."}
    {"cmd": "screen", "png": "path"}           -> {"width": 480, "height": 272, "png": path, "rgb565": hex?}
    {"cmd": "region", "x0": 0, "y0": 0, "x1": 480, "y1": 20}  -> {"nonblack": n}
    {"cmd": "audio", "file": "rx.s32", "lead_ms": 500}   receive audio from now on: SSIF0 word 0,
                                               signed 24-bit samples at 48 kHz in int32 little-endian
    {"cmd": "tx_capture"}                      start (again) keeping the transmit audio
    {"cmd": "tx_save", "file": "tx.s32"}       SSIF0 word 1 since tx_capture, same format
    {"cmd": "status"}
    {"cmd": "quit"}

Every reply is {"ok": true, ...} or {"ok": false, "error": "..."}.
Key names follow the front panel (emu_unicorn/gui.py).
Nothing here transmits; there is no PTT command (transmit audio is only kept).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from emu_unicorn import radio
from emu_unicorn.run import UnicornMachine, attach_spi_flash, insert_sd, load_eeprom
from emu_unicorn.gui import frame

P0_HZ = 32_000_000
LADDER_IDLE = 1023
KEYS = {"PBT": (0, 0), "MULTI": (0, 1), "RIT": (0, 2), "MENU": (0, 3), "AF": (0, 4), "CALL": (0, 5),
        "VOX": (0, 6), "FUNCTION": (0, 7), "MSCOPE": (1, 0), "QUICK": (1, 1), "EXIT": (1, 2),
        "LOCK": (1, 3), "AUTOTUNE": (1, 4), "SCAN": (1, 5), "MPAD": (1, 6), "XFC": (1, 7)}
# (0, 5) code 0x03 is CALL/DR and (0, 6) code 0x04 VOX/BK-IN (the
# names were swapped before). VOX/BK-IN can be set to TRANSMIT by the user (SET > 機能設定 >
# フロントキーカスタマイズ): never press it in an emulator whose EEPROM is not the factory one.
MIC = {"MIC_UP": 380, "MIC_DOWN": 512, "MIC_A": 200, "MIC_B": 100}


class Service:
    def __init__(self) -> None:
        self.m: UnicornMachine | None = None

    def _need(self) -> UnicornMachine:
        if self.m is None:
            raise RuntimeError("no machine: send boot or load first")
        return self.m

    def _steps(self, ms: float) -> int:
        return int(ms * P0_HZ / 1000) * UnicornMachine.INSNS_PER_TICK

    def _run_ms(self, ms: float) -> None:
        r = self._need().run(self._steps(ms))
        if r["status"] != "step limit":
            raise RuntimeError(f"emulation stopped: {r['status']} at {r['pc']:#x}")

    def cmd_boot(self, a: dict) -> dict:
        m = UnicornMachine(radio.image_of(a["flash"], "ic705"))
        load_eeprom(m, Path(a["eeprom"]).read_bytes())
        attach_spi_flash(m, Path(a["spi4"]).read_bytes())
        for ch in (4, 5, 6):
            m.bus.adc.values[ch] = LADDER_IDLE
        if a.get("sd"):
            insert_sd(m, Path(a["sd"]))
        if "gps" in a:                            # GPS state before any
            # emulated time (the module may re-query while the boot steps
            # run, so "fix": false must be set here, not after boot)
            for k in ("fix", "lat", "lon"):
                if k in a["gps"]:
                    setattr(m.bus.gps, k, a["gps"][k])
        sub = a.get("subcpu", os.environ.get("IC705_SUBCPU", ""))
        switch = bool(a.get("sub_switch", os.environ.get("IC705_SUB_SWITCH", "") not in ("", "0")))
        sub_args = None
        if sub not in (None, False, "", "0"):     # the real sub-CPU on the link (opt-in)
            from emu_unicorn import sublink
            letter = a.get("sub_letter", sublink.DEFAULT_LETTER)
            sub_args = (sublink.sub_flash(sub if isinstance(sub, str) and sub != "1" else None),
                        None if str(letter).lower() == "none" else letter)
            if not switch:                        # from power-on (else: after the boot, switch_in)
                sublink.attach(m, sub_args[0], version_letter=sub_args[1])
        for name in a.get("hold", []):            # keys held from power-on
            if hasattr(m.bus.panel, "default_status") and not m.bus.panel.status:
                m.bus.panel.status = m.bus.panel.default_status()
            m.bus.panel.press_key(*KEYS[name])
        self.m = m
        m.run(600_000_000)                         # POWER held for ~1.5 s, then let go
        m.bus.ports.inputs[3] |= 1 << 9
        left = int(a.get("steps", 5_100_000_000)) - m.steps_done
        if left > 0:
            r = m.run(left)
            if r["status"] != "step limit":
                raise RuntimeError(f"boot stopped: {r['status']} at {r['pc']:#x}")
        if a.get("hold"):
            m.bus.panel.release_keys()
        if sub_args is not None and switch:
            from emu_unicorn import sublink
            sublink.switch_in(m, sub_args[0], version_letter=sub_args[1])
        return self.cmd_status(a)

    def cmd_load(self, a: dict) -> dict:
        m = UnicornMachine(radio.image_of(a["flash"], "ic705"))
        m.load_snapshot(Path(a["snapshot"]))
        attach_spi_flash(m, Path(a["spi4"]).read_bytes())
        if a.get("sd") and m.bus.sdhi.card is None:
            insert_sd(m, Path(a["sd"]))
        m.bus.ports.inputs[3] |= 1 << 9
        for ch in (4, 5, 6):
            m.bus.adc.values[ch] = LADDER_IDLE
        self.m = m
        return self.cmd_status(a)

    def cmd_save(self, a: dict) -> dict:
        self._need().save_snapshot(Path(a["snapshot"]))
        return {}

    def cmd_run(self, a: dict) -> dict:
        self._run_ms(float(a["ms"]))
        return self.cmd_status(a)

    def cmd_key(self, a: dict) -> dict:
        m, name, ms = self._need(), a["name"], float(a.get("ms", 150))
        if name in KEYS:
            m.bus.panel.press_key(*KEYS[name])
            self._run_ms(ms)
            m.bus.panel.release_keys()
        elif name in MIC:
            m.bus.adc.values[6] = MIC[name]
            self._run_ms(ms)
            m.bus.adc.values[6] = LADDER_IDLE
        else:
            raise RuntimeError(f"unknown key {name!r} (known: {sorted(KEYS) + sorted(MIC)})")
        return {}

    def cmd_key_down(self, a: dict) -> dict:
        """Press a key and keep it down (cmd_key without the hold and the release)."""
        m, name = self._need(), a["name"]
        if name in KEYS:
            m.bus.panel.press_key(*KEYS[name])
        elif name in MIC:
            m.bus.adc.values[6] = MIC[name]
        else:
            raise RuntimeError(f"unknown key {name!r} (known: {sorted(KEYS) + sorted(MIC)})")
        return {}

    def cmd_key_up(self, a: dict) -> dict:
        """Let go of every front key and the microphone's keys."""
        m = self._need()
        m.bus.panel.release_keys()
        m.bus.adc.values[6] = LADDER_IDLE
        return {}

    def cmd_touch_down(self, a: dict) -> dict:
        self._need().bus.touch.touch(int(a["x"]), int(a["y"]))
        return {}

    def cmd_touch_up(self, a: dict) -> dict:
        self._need().bus.touch.release()
        return {}

    def cmd_gps(self, a: dict) -> dict:
        m = self._need()
        g = m.bus.gps
        for k in ("fix", "lat", "lon"):
            if k in a:
                setattr(g, k, a[k])
        if a.get("utc"):
            # [year, month, day, hour, minute, second]: the receiver's clock from now on
            # (as emu_unicorn/gui.py apply_gps; the radio sets its clock from the sentences)
            y, mo, d, hh, mm, ss = (int(x) for x in a["utc"])
            if not (1 <= mo <= 12 and 1 <= d <= 31 and 0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60):
                raise RuntimeError(f"utc: not a date and time: {a['utc']}")
            g.date = (d, mo, y % 100)
            g.start_seconds = hh * 3600 + mm * 60 + ss - g.seconds
        return {"fix": g.fix, "lat": g.lat, "lon": g.lon}

    def cmd_dial(self, a: dict) -> dict:
        """Turn a dial (MAIN, MULTI, AF or PBT; steps + = up), then after_ms (default 300) of
        emulated time. The quadrature phase is kept per machine."""
        m = self._need()
        knob = radio.SPECS["ic705"].knobs.get(a["name"])
        if knob is None:
            raise RuntimeError(f"unknown dial {a['name']!r} (known: {sorted(radio.SPECS['ic705'].knobs)})")
        d = getattr(self, "_dial", None)
        if d is None or d.m is not m:                     # a new machine: the dials at rest
            d = self._dial = type("_Dial", (), {})()
            d.m, d.dial_phase = m, {}
            d.run_for = lambda seconds: self._run_ms(seconds * 1000.0)
        knob.turn(d, int(a["steps"]))
        self._run_ms(float(a.get("after_ms", 300)))
        return {}

    def cmd_touch(self, a: dict) -> dict:
        m = self._need()
        m.bus.touch.touch(int(a["x"]), int(a["y"]))
        self._run_ms(float(a.get("ms", 100)))
        m.bus.touch.release()
        return {}

    def cmd_audio(self, a: dict) -> dict:
        from array import array
        from tools.rza1h.ssif import samples_source
        data = array("i")
        data.frombytes(Path(a["file"]).read_bytes())
        self._need().bus.ssif.sources[0] = samples_source(list(data), lead=int(float(a.get("lead_ms", 0)) * 48))
        return {"samples": len(data)}

    def cmd_tx_capture(self, a: dict) -> dict:
        ssif = self._need().bus.ssif
        ssif.sink_limit = max(ssif.sink_limit, 48000 * 20)
        ssif.sinks[0] = []
        return {}

    def cmd_tx_save(self, a: dict) -> dict:
        from array import array
        right = array("i", [r for _, r in self._need().bus.ssif.sinks.get(0, [])])
        Path(a["file"]).write_bytes(right.tobytes())
        return {"samples": len(right)}

    def cmd_profile(self, a: dict) -> dict:
        """Count instructions executed in [start, end) (the mod's code) for
        `ms`, split into calls at `entry` (the site wrapper). Returns the
        total, the number of calls and the longest call (instructions)."""
        import unicorn
        m = self._need()
        start, end, entry = int(a["start"]), int(a["end"]), int(a["entry"])
        st = {"n": 0, "calls": 0, "cur": 0, "max": 0}

        def code(uc, addr, size, ud):
            if addr == entry:
                st["max"] = max(st["max"], st["cur"])
                st["cur"] = 0
                st["calls"] += 1
            st["n"] += 1
            st["cur"] += 1
        h = m.uc.hook_add(unicorn.UC_HOOK_CODE, code, begin=start, end=end - 1)
        try:
            self._run_ms(float(a["ms"]))
        finally:
            m.uc.hook_del(h)
        st["max"] = max(st["max"], st["cur"])
        return {"instructions": st["n"], "calls": st["calls"], "max_per_call": st["max"]}

    def cmd_read(self, a: dict) -> dict:
        return {"hex": bytes(self._need().uc.mem_read(int(a["addr"]), int(a["len"]))).hex()}

    def cmd_screen(self, a: dict) -> dict:
        m = self._need()
        img = frame(m)
        if img is None:
            raise RuntimeError("display not configured")
        from tools.rza1h import display              # with the mods' overlay (graphics layer 3)
        img = display.overlay(img, m.bus._get, lambda addr, n: bytes(m.uc.mem_read(addr, n)))
        if a.get("png"):
            img.save(a["png"])
        return {"width": img.width, "height": img.height, "png": a.get("png")}

    def cmd_region(self, a: dict) -> dict:
        m = self._need()
        img = frame(m)
        if img is None:
            raise RuntimeError("display not configured")
        if a.get("overlay"):
            from tools.rza1h import display
            img = display.overlay(img, m.bus._get, lambda addr, n: bytes(m.uc.mem_read(addr, n)))
        box = img.crop((int(a["x0"]), int(a["y0"]), int(a["x1"]), int(a["y1"])))
        rgb = box.convert("RGB").tobytes()            # (Image.getdata is deprecated in Pillow)
        return {"nonblack": sum(1 for i in range(0, len(rgb), 3) if rgb[i:i + 3] != bytes(3))}

    def cmd_status(self, a: dict) -> dict:
        m = self.m
        if m is None:
            return {"machine": False}
        return {"machine": True, "steps": m.steps_done, "ticks": m.bus.ticks,
                "emulated_s": m.bus.ticks / P0_HZ,
                "side": m.uc.mem_read(0x2038089D, 1)[0],
                "warnings": bytes(m.uc.mem_read(0x20392F14, 4)).hex(),   # start-up warning flags
                "display": frame(m) is not None,
                "subcpu": type(m.bus.panel).__name__ == "SubCpuLink",
                "flash_reads_while_manual": len(m.flash_reads_while_manual)}


def main() -> int:
    s = Service()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            a = json.loads(line)
            if a.get("cmd") == "quit":
                print(json.dumps({"ok": True}), flush=True)
                return 0
            fn = getattr(s, "cmd_" + str(a.get("cmd")), None)
            if fn is None:
                raise RuntimeError(f"unknown command {a.get('cmd')!r}")
            out = {"ok": True}
            out.update(fn(a) or {})
        except Exception as e:                     # report, keep serving
            out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
