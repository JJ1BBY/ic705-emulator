# SPDX-License-Identifier: GPL-2.0-only
"""The real sub-CPU firmware on the main CPU's panel link.

Replaces the inferred models `bus.panel` (PanelLink) and `bus.panel_hs`
(PanelHandshake) of tools/rza1h with the STM32L051 emulator (emu_unicorn/subcpu.py)
running the sub-CPU firmware from a flash image you prepared (README). Works with the Python bus (update() at every
slice) and with the C bus (refresh_cbus; update() when its gate says so: quiet(),
gate_ranges, c_pull_down).
The link, with the sub-CPU's whole state, goes into the main machine's snapshots
(SubCpu.__getstate__), so a machine booted once with the sub can be saved and loaded.

Wiring (inferred from both firmwares, not checked on a radio):

    main P7_11 (out) -> sub PC13   request
    main P7_9  (in)  <- sub PB7    acknowledge
    main P5_4  (in)  <- sub PB4    attention (MISO while the sub sends)
    main P5_3  (out) -> sub PB5    window (MOSI while the main sends)
    main SCIF3 (clocked, master) <-> sub SPI1 (slave)

Time: the sub runs SUB_HZ / P0_HZ cycles per main P0 tick. A byte on the link takes
BYTE_TICKS main ticks (8 bits at about 2.08 MHz).

    from emu_unicorn.sublink import attach
    link = attach(m, sub_flash)        # m: UnicornMachine(...)
    link = attach(m, sub_flash, version_letter="J")   # with a Japanese main
"""

from __future__ import annotations

import ctypes
import os

from emu_unicorn.subcpu import SubCpu
from tools.stm32l0 import keys

P0_HZ = 32_000_000
SUB_HZ = 16_000_000
BYTE_TICKS = 123                     # 3.85 us at 32 MHz
STATUS_BYTES = 54

# monitor values the main expects at start (PanelLink.default_status): ADC channel -> fraction
# (slot 6 = bytes 43-44 = temperature = ch9; slot 8 = bytes 47-48 = supply = ch4)
DEFAULT_ADC = {6: 0.0, 8: 0.0, 9: 0.5, 7: 0.0, 4: 0x300 / 1023, 5: 0.0}


def _lf(name: str, key: str, default=0, none: int | None = None, kind=int):
    """A field of the link: in C (subfast.c sublink_state) once the link runs there (_to_c), else in
    __dict__ under its own name (so a snapshot holds the same keys either way: __getstate__)."""
    from emu_unicorn.cfast.subfast import K
    i = K[key]

    def get(self):
        kv = self.__dict__.get("_kv")
        if kv is None:
            try:
                return self.__dict__[name]
            except KeyError:
                if default is AttributeError:
                    raise AttributeError(name) from None
                return default
        v = kv[i]
        if none is not None and v == none:
            return None
        return bool(v) if kind is bool else v

    def set_(self, v):
        kv = self.__dict__.get("_kv")
        if kv is None:
            self.__dict__[name] = v
        else:
            kv[i] = none if v is None else int(v)
    return property(get, set_)


# name, key in C, default, the C value for None, type
_LFIELDS = (("t0", "T0", AttributeError, None, int), ("sub_cycles", "SUB_CYCLES", AttributeError, None, int),
            ("tx_seen", "TX_SEEN", AttributeError, None, int), ("bytes_out", "BYTES_OUT", 0, None, int),
            ("_rx_pos", "RX_POS", None, -2, int), ("_rx_esc", "RX_ESC", False, None, bool),
            ("version_letter", "LETTER", None, -1, int), ("_active_until", "ACTIVE_UNTIL", 0, None, int),
            ("_last_update", "LAST_UPDATE", 0, None, int), ("_lazy_until", "LAZY_UNTIL", 0, None, int),
            ("lazy_skips", "LAZY_SKIPS", 0, None, int))
_LCONFIG = (("LAZY", "LAZY"), ("IDLE_TICKS", "IDLE_TICKS"), ("ACTIVE_TICKS", "ACTIVE_TICKS"),
            ("ACTIVE_STEP", "ACTIVE_STEP"), ("LAZY_MAX", "LAZY_MAX"))


def _frames(name: str, which: int):
    """frames_in (0) / frames_out (1): in C, the log of every byte (subfast.c), split after each FE."""
    def get(self):
        if self.__dict__.get("_kv") is None:
            return self.__dict__.setdefault(name, [])
        return list(self._c_frames(which)[0])

    def set_(self, v):
        if self.__dict__.get("_kv") is None:
            self.__dict__[name] = v
        else:
            self._c_log_set(which, list(v), self._c_frames(which)[1])
    return property(get, set_)


def _partial(name: str, which: int):
    """_in / _out: the bytes of the frame not yet ended."""
    def get(self):
        if self.__dict__.get("_kv") is None:
            return self.__dict__.setdefault(name, bytearray())
        return bytearray(self._c_frames(which)[1])

    def set_(self, v):
        if self.__dict__.get("_kv") is None:
            self.__dict__[name] = v
        else:
            self._c_log_set(which, self._c_frames(which)[0], bytes(v))
    return property(get, set_)


class SubCpuLink:
    # (the fields of _LFIELDS are properties too: set after the class)
    frames_in, frames_out = _frames("frames_in", 0), _frames("frames_out", 1)
    _in, _out = _partial("_in", 0), _partial("_out", 1)

    def __init__(self, bus, flash: bytes, adc: dict[int, float] | None = None,
                 version_letter: str | None = None, sub: SubCpu | None = None):
        self.bus = bus
        self.scif = bus.scif[3]
        self.sub = sub if sub is not None else SubCpu(flash)
        for ch, v in (DEFAULT_ADC if adc is None else adc).items():
            self.sub.bus.adc.values[ch] = v
        # version_letter: rewrite the region letter of the sub's version (status byte 6, E00
        # -> J00) on its way to the main. The sub firmware known is the export one; the
        # Japanese main wants a 'J' there (0x20079A70) and treats the sub otherwise as the export
        # main does. The sub itself stays E00.
        self.version_letter = ord(version_letter) if version_letter else None
        self._rx_pos = None                       # position in the table of the next data byte, or None
        self._rx_esc = False
        # PC14 low at rest [G] (status byte 53 bit 0; its meaning is unknown)
        self.sub.bus.gpio["C"].set_input(14, 0)
        self.sub.bus.gpio["C"].set_input(15, 1)   # PC15: the key of row 1 bit 7 (low = pressed)
        self.t0 = bus.ticks
        self.sub_cycles = 0
        self.tx_seen = len(self.scif.tx)
        self.next_byte_at = 0
        self.frames_in: list[bytes] = []          # what the main sent (as PanelLink kept them)
        self.frames_out: list[bytes] = []         # what the sub sent
        self._in = bytearray()
        self._out = bytearray()
        self.status = None                        # PanelLink compatibility (service.py looks at it)
        ports = bus.ports
        g = self.sub.bus.gpio
        # remove the old models' hooks
        old_hs = getattr(bus, "panel_hs", None)
        ports.out_writes[:] = [f for f in ports.out_writes if getattr(f, "__self__", None) is not old_hs]
        ports.inputs[5] |= 1 << 4                 # P5_4 no longer fixed low
        # bound methods, not lambdas: a snapshot (dill) of the bus keeps them
        ports.pull_downs[(5, 4)] = self.attn_level
        ports.pull_downs[(7, 9)] = self.ack_level
        self._sync_inputs()
        self._to_c()

    # ---- the link in C (emu_unicorn/cfast/subfast.c sublink_*), when the sub-CPU is in C ----------
    def _to_c(self) -> bool:
        """Move the link's state into C (once; a snapshot loads as Python and comes here at its first
        update). False when the sub-CPU runs in Python (IC705_SUB_C=0)."""
        if self.__dict__.get("_kv") is not None:
            return True
        sub = self.__dict__.get("sub")
        L = getattr(sub, "_L", None)
        if L is None or getattr(sub, "_sp", None) is None:
            return False
        from emu_unicorn.cfast import subfast
        logs = []
        for fr, part in ((self.frames_in, self._in), (self.frames_out, self._out)):
            fr, part = [bytes(f) for f in fr], bytes(part)
            if any(f[-1:] != b"\xfe" or 0xFE in f[:-1] for f in fr) or 0xFE in part:
                raise ValueError("SubCpuLink: every frame ends at its only 0xFE")
            logs.append(b"".join(fr) + part)
        vals = {n: getattr(self, n) for n, *_ in _LFIELDS}
        lazy_lines = self.__dict__.get("_lazy_lines")
        k = L.sublink_new(sub._sp)
        if not k:
            raise MemoryError("sublink_new")
        kv = (ctypes.c_int64 * subfast.K_N).from_address(L.sublink_state(k))
        d = self.__dict__
        for n, *_ in _LFIELDS:
            d.pop(n, None)
        for n in ("frames_in", "frames_out", "_in", "_out", "_lazy_lines"):
            d.pop(n, None)
        d["_k"], d["_kv"], d["_kL"], d["_fc"] = k, kv, L, [None, None]
        d["_outbuf"] = (ctypes.c_uint8 * 16)()
        for n, v in vals.items():
            setattr(self, n, v)
        self._lazy_lines = lazy_lines
        for attr, key in _LCONFIG:
            kv[subfast.K[key]] = int(getattr(self, attr))
        for which, data in enumerate(logs):
            if L.sublink_log_set(k, which, data, len(data)):
                raise MemoryError("sublink_log_set")
        return True

    @property
    def _lazy_lines(self):
        kv = self.__dict__.get("_kv")
        if kv is None:
            return self.__dict__.get("_lazy_lines")
        from emu_unicorn.cfast.subfast import K
        return (kv[K["LAZY_REQ"]], kv[K["LAZY_WIN"]], kv[K["LAZY_NTX"]]) if kv[K["LAZY_SET"]] else None

    @_lazy_lines.setter
    def _lazy_lines(self, v) -> None:
        kv = self.__dict__.get("_kv")
        if kv is None:
            self.__dict__["_lazy_lines"] = v
            return
        from emu_unicorn.cfast.subfast import K
        kv[K["LAZY_SET"]] = int(v is not None)
        if v is not None:
            kv[K["LAZY_REQ"]], kv[K["LAZY_WIN"]], kv[K["LAZY_NTX"]] = (int(x) for x in v)

    def _c_frames(self, which: int):
        """(frames, the rest) of the log `which` in C; the frames found so far are kept (_fc)."""
        L, k = self._kL, self._k
        n = ctypes.c_uint32()
        p = L.sublink_log(k, which, ctypes.byref(n))
        c = self._fc[which]
        if c is None or c[0] > n.value:
            c = self._fc[which] = [0, [], 0]          # bytes looked at, frames, start of the rest
        if n.value > c[0]:
            data = ctypes.string_at(p, n.value)
            i = data.find(0xFE, c[0])
            while i >= 0:
                c[1].append(data[c[2]:i + 1])
                c[2] = i + 1
                i = data.find(0xFE, i + 1)
            c[0] = n.value
            return c[1], data[c[2]:]
        rest = ctypes.string_at(p + c[2], n.value - c[2]) if n.value > c[2] else b""
        return c[1], rest

    def _c_log_set(self, which: int, frames: list, rest: bytes) -> None:
        data = b"".join(bytes(f) for f in frames) + bytes(rest)
        if self._kL.sublink_log_set(self._k, which, data, len(data)):
            raise MemoryError("sublink_log_set")
        self._fc[which] = None

    def frame_ticks(self, which: int) -> list:
        """With the link in C: the main's tick of the update in which each frame of frames_in (0) or
        frames_out (1) ended (-1 for frames from before the link went into C). [] in Python."""
        if self.__dict__.get("_kv") is None:
            return []
        n = ctypes.c_uint32()
        p = self._kL.sublink_frame_ticks(self._k, which, ctypes.byref(n))
        return list((ctypes.c_int64 * n.value).from_address(p)) if n.value else []

    @property
    def error(self) -> int:
        """Not 0 when the sub-CPU stopped on an error in C (its uc_err; -2 too many nested exceptions,
        -3 out of memory): the link then does nothing more."""
        kv = self.__dict__.get("_kv")
        from emu_unicorn.cfast.subfast import K
        return 0 if kv is None else kv[K["ERR"]]

    def _check(self) -> None:
        e = self.error
        if e:
            raise RuntimeError(f"sub-CPU link: the sub-CPU stopped with error {e}")

    def __getstate__(self) -> dict:
        """As the Python link would have it (the C state as plain values): snapshots load with or without C."""
        d = dict(self.__dict__)
        if d.get("_kv") is None:
            return d
        for n in ("_k", "_kv", "_kL", "_fc", "_outbuf", "_cbus_keep"):
            d.pop(n, None)
        for n, *_ in _LFIELDS:
            d[n] = getattr(self, n)
        d["_lazy_lines"] = self._lazy_lines
        d["frames_in"], d["frames_out"] = self.frames_in, self.frames_out
        d["_in"], d["_out"] = self._in, self._out
        d["_rd_key"] = None
        return d

    def __setstate__(self, d: dict) -> None:
        self.__dict__.update(d)

    def c_gate(self, cb):
        """For the C bus (tools/rza1h/rzabus.py _build_plan): (function, context) of the gate of the panel
        and of panel_hs in C (subfast.c sublink_gate), or None (the gate stays Python, which calls the
        C update). It needs the mirrored pull-downs of P5_4 and P7_9 in C (cb._mir)."""
        if not self._to_c():
            return None
        L, k = self._kL, self._k
        from emu_unicorn.cfast.subfast import K
        self._kv[K["CBUS_ON"]] = 0
        pd = {}
        for i, (n, bit, (kind, o), fn) in enumerate(getattr(cb, "_mir", ())):
            if kind == "level" and o is self:
                pd[getattr(fn, "__func__", None)] = i
        ia, ik = pd.get(SubCpuLink.attn_level), pd.get(SubCpuLink.ack_level)
        if ia is None or ik is None or "panel" not in cb._gate_names:
            return None
        addr = lambda f: ctypes.cast(f, ctypes.c_void_p).value
        CL = cb.L
        fns = (ctypes.c_void_p * 7)(*(addr(getattr(CL, n)) for n in (
            "rza_now", "rza_buf_len", "rza_buf_ptr", "rza_buf_append", "rza_get", "rza_gate_read_range",
            "rza_port_set_pd")))
        self._cbus_keep = (fns, cb)                    # (keep-alive)
        L.sublink_set_cbus(k, fns, cb.c, ctypes.addressof(cb.p_arr[1]), ctypes.addressof(cb.p_arr[2]),
                           cb._gate_names.index("panel"), ia, ik, self.scif.base)
        return addr(L.sublink_gate), k

    # the main reads P5_4 / P7_9 through Python (the Python bus, or a C bus whose port is in Python):
    # the sub is brought up to the main's time first (the main's clock moves only between slices, so
    # this runs the sub at most once per slice). On the C bus C answers them (c_pull_down).
    def attn_level(self) -> int:
        if self.bus.ticks != self._last_update:
            self.update()
        return self.sub.bus.gpio["B"].level(4)

    def ack_level(self) -> int:
        if self.bus.ticks != self._last_update:
            self.update()
        return self.sub.bus.gpio["B"].level(7)

    def c_pull_down(self, fn) -> int:
        """For the C bus (rzabus _mirror_kind / _sync_pd): the level of the pin of the pull-down `fn`
        now, without running the sub. C keeps it and answers the main's port reads itself; it is copied
        again after every update() (the sub's pins change only in it). A read of PPR5 / PPR7 wakes the
        link's gate (gate_ranges), so the sub is run at the end of that slice: the main sees the sub's
        pins as of the start of a slice, as with the Python bus (where update() runs at every slice)."""
        pb = self._pb if self.__dict__.get("_kv") is None else None
        if pb is None:
            pb = self.sub.bus.gpio["B"].idr()
            if self.__dict__.get("_kv") is None:
                self._pb = pb
        return pb >> (4 if getattr(fn, "__func__", None) is SubCpuLink.attn_level else 7) & 1

    _pb = None                        # port B's input register after the last update (None: read it)

    @property
    def gate_ranges(self) -> tuple:
        """More ranges of the C bus's gate of the panel (rzabus _build_plan): the pin reads of ports 5
        and 7, where the attention and acknowledge lines are."""
        ppr = self.bus.ports.PPR
        return ((ppr + 4 * 5, ppr + 4 * 5 + 4), (ppr + 4 * 7, ppr + 4 * 7 + 4))

    low = False                       # as panel_hs (see attach): rzabus quiet_panel_hs, never due by itself

    # The C bus asks quiet() after every update() when the next one is due; an access of the main to
    # SCIF3 or port 5, a read of PPR5 / PPR7 (the panel's gate) or a write to port 7 (the request line:
    # the gate of panel_hs, which is this link too) runs update() at the end of that slice in any case.
    # While the link is busy (a byte, a line of either side changed within ACTIVE_TICKS) update() runs
    # every ACTIVE_STEP ticks; while it is quiet, every IDLE_TICKS: the sub-CPU then runs in longer
    # pieces instead of a few hundred cycles per slice of the main. IDLE_TICKS = 0: at every slice.
    # With these values the link's frames during a boot are the same, byte for byte, as with an update
    # at every slice.
    ACTIVE_TICKS = 32_000             # 1 ms
    IDLE_TICKS = 32_000               # 1 ms
    ACTIVE_STEP = 2_000               # while busy: an update at least every 62.5 us (0 = at every slice)

    # Lazy (IC705_SUB_LAZY=0 turns it off): after an update that
    # leaves the sub waiting (SubCpu.waiting: asleep, or in its polling loop, no exception pending)
    # with no byte to move, nothing of the sub can change before its next timer event unless the main
    # changes a line or writes a byte. Until then update() returns at once while the main's lines
    # stay as they were, and the main's reads do not wake the gate. The sub's runs stop at its timer
    # events (SubCpu.precise), so no timer interrupt is lost (the update every 1 ms of a quiet link
    # merged two TIM21 periods into one interrupt). On the export 1.41 boot this is closer to the
    # Python bus (an update at every slice) than the form without it.
    LAZY = os.environ.get("IC705_SUB_LAZY", "1") != "0"
    LAZY_MAX = 32_000                 # at most 1 ms without an update

    def quiet(self) -> int:
        """For the C bus's gate of the panel (tools/rza1h/rzabus.py quiet_panel): the bus tick at which
        update() has to run next (0 = at the next slice)."""
        kv = self.__dict__.get("_kv")
        if kv is not None:
            return self._kL.sublink_quiet(self._k, self.bus.ticks)
        if not self.IDLE_TICKS:
            return 0
        if self._lazy_until:
            return self._lazy_until
        if self.bus.ticks < self._active_until:
            return self._last_update + self.ACTIVE_STEP if self.ACTIVE_STEP else 0
        return self._last_update + self.IDLE_TICKS

    def _activity(self) -> tuple:
        g = self.sub.bus.gpio
        return (self.tx_seen, self.bytes_out, g["B"].odr & 0x90, g["C"].ext.get(13), g["B"].ext.get(5))

    # ---- lines -------------------------------------------------------------------------
    _lines = None                     # (request, window, bytes in SCIF3's tx) while update() runs

    def _sync_inputs(self) -> None:
        g = self.sub.bus.gpio
        if self._lines is not None:   # within update(): the main does not run, its lines stay as read
            req, win, ntx = self._lines
        else:
            p = self.bus.ports
            req, win, ntx = p.driven(7, 11), p.driven(5, 3), len(self.scif.tx)
        if req and self.tx_seen < ntx:
            # the main raises the request when its timer says the frame is out (TGI4C); the bytes
            # are fed to the sub at the line rate and may lag behind: the sub ends a frame at this
            # rising edge, so it waits until the last byte is in
            req = 0
        if g["C"].ext.get(13) != req:
            g["C"].set_input(13, req)
        if g["B"].ext.get(5) != win:
            g["B"].set_input(5, win)

    # ---- time and bytes --------------------------------------------------------------------
    def _main_lines(self) -> tuple:
        """(request P7_11, window P5_3, bytes written to SCIF3) of the main now."""
        cb = self.bus.__dict__.get("_cbus")
        if cb is not None:                            # the C bus: its port arrays directly (as Ports.driven)
            a = cb.p_arr
            out, pm = a[1], a[2]
            return (1 if pm[7] >> 11 & 1 else out[7] >> 11 & 1, 1 if pm[5] >> 3 & 1 else out[5] >> 3 & 1,
                    len(self.scif.tx))
        p = self.bus.ports
        return (p.driven(7, 11), p.driven(5, 3), len(self.scif.tx))

    def update(self) -> None:
        if self.__dict__.get("_kv") is None and not self._to_c():
            return self._py_update()
        from emu_unicorn.cfast.subfast import K
        L, k, kv = self._kL, self._k, self._kv
        if kv[K["CBUS_ON"]]:                          # the C bus with the gate in C: the same function
            L.sublink_gate(k, 0)
            self._check()
            return
        lines = self._main_lines()
        ticks = self.bus.ticks
        tx_seen, ntx = kv[K["TX_SEEN"]], lines[2]
        data = bytes(self.scif.tx[tx_seen:ntx]) if ntx > tx_seen else b""
        re = self.bus._get(self.scif.base + 0x08, 2) & 0x10
        n = ctypes.c_int32()
        r = L.sublink_update(k, ticks, lines[0], lines[1], ntx, data, tx_seen, re, len(self.scif.rx),
                             self._outbuf, ctypes.byref(n))
        if n.value:
            self.scif.rx.extend(bytes(self._outbuf[:n.value]))
        self._check()
        if r > 0 and kv[K["LAZY"]] and kv[K["IDLE_TICKS"]]:
            self._read_wake(not kv[K["LAZY_UNTIL"]])

    def _py_update(self) -> None:
        """update() of the Python version (IC705_SUB_C=0): the reference of subfast.c link_update."""
        lines = self._main_lines()
        ticks = self.bus.ticks
        if ticks < self._lazy_until and lines == self._lazy_lines:
            self.lazy_skips += 1
            return
        before = self._activity()
        self._lines = lines
        try:
            self._update()
        finally:
            self._lines = None
        self._last_update = ticks
        self._pb = None
        if self._activity() != before or self.tx_seen < len(self.scif.tx):
            self._active_until = ticks + self.ACTIVE_TICKS
        self._lazy_until = 0
        if self.LAZY and self.IDLE_TICKS:
            sub = self.sub
            sub.precise = True
            if self.tx_seen >= lines[2] and sub.waiting and not self._sub_ready_to_send():
                ev = sub.bus.cycles_to_next_event()
                wait = min(ev * P0_HZ // SUB_HZ, self.LAZY_MAX) if ev else self.LAZY_MAX
                self._lazy_until = ticks + max(1, wait)
                self._lazy_lines = lines
            self._read_wake(not self._lazy_until)

    _rd_key = None                    # (the C bus's plan, reads wake the gate) as last set

    def _read_wake(self, on: bool) -> None:
        """C bus: whether a read of the main in the panel gate's ranges wakes the gate (off while lazy)."""
        cb = self.bus.__dict__.get("_cbus")
        if cb is None:
            return
        key = (id(cb.plan), on)
        if key == self._rd_key:
            return
        try:
            g = cb._gate_names.index("panel")
        except ValueError:
            return
        cb.L.rza_gate_read_range(cb.c, g, 0, 0xFFFFFFFF if on else 0)
        self._rd_key = key

    def _update(self) -> None:
        self._sync_inputs()
        target = (self.bus.ticks - self.t0) * SUB_HZ // P0_HZ
        spi = self.sub.bus.spi1
        # bytes the main has written to SCIF3: one per BYTE_TICKS, the sub running between them
        ntx = self._lines[2] if self._lines is not None else len(self.scif.tx)
        while self.tx_seen < ntx:
            step = BYTE_TICKS * SUB_HZ // P0_HZ
            if self.sub_cycles + step > target:
                break
            self._run(step)
            b = self.scif.tx[self.tx_seen]
            self.tx_seen += 1
            spi.exchange(b)
            self._in.append(b)
            if b == 0xFE:
                self.frames_in.append(bytes(self._in))
                self._in.clear()
        # the main receiving (SCSCR RE): clock bytes from the sub while it has one ready
        re = self.bus._get(self.scif.base + 0x08, 2) & 0x10
        while re and len(self.scif.rx) < 16 and self._sub_ready_to_send():
            step = BYTE_TICKS * SUB_HZ // P0_HZ
            if self.sub_cycles + step > target:
                break
            self._run(step)
            b = self._rewrite(spi.exchange(0xFF))
            self.scif.rx.append(b)
            self.bytes_out += 1
            self._out.append(b)
            if b == 0xFE:
                self.frames_out.append(bytes(self._out))
                self._out.clear()
        if self.sub_cycles < target:
            self._run(target - self.sub_cycles)

    def _rewrite(self, b: int) -> int:
        """Follow the sub's frame `FC <offset> <data...> FE` (0xFF escapes the next byte) and
        replace status byte 6 (the version's region letter) when version_letter is set."""
        if b == 0xFC:
            self._rx_pos, self._rx_esc = -1, False      # the offset byte comes next
            return b
        if b == 0xFE or self._rx_pos is None:
            self._rx_pos = None
            return b
        if b == 0xFF:
            self._rx_esc = True
            return b
        if self._rx_pos == -1:
            self._rx_pos = b                             # the offset
            return b
        pos = self._rx_pos
        self._rx_pos += 1
        if self._rx_esc:
            self._rx_esc = False
            return b
        if pos == 6 and self.version_letter is not None and b == ord("E"):
            return self.version_letter
        return b

    def _sub_ready_to_send(self) -> bool:
        spi = self.sub.bus.spi1
        if not spi.cr1 >> 6 & 1:
            return False
        if spi.tx is not None:
            return True
        ch = spi.dma_ch("tx")
        return bool(ch and spi.cr2 >> 1 & 1 and self.sub.bus.dma.active(ch))

    def _run(self, cycles: int) -> None:
        if cycles <= 0:
            return
        self.sub.run(cycles)
        self.sub_cycles += cycles
        self._sync_inputs()

    # ---- the PanelLink calls the tools use (keys) ----------------------------------------
    def press_key(self, row: int, bit: int) -> None:
        if (row, bit) == keys.PIN_KEY:
            self.sub.bus.gpio["C"].set_input(15, 0)
        elif (row, bit) in keys.KEYS:
            keys.press(self.sub.bus.adc, (row, bit))

    def release_keys(self) -> None:
        keys.release_all(self.sub.bus.adc)
        self.sub.bus.gpio["C"].set_input(15, 1)

    def send_status(self) -> None:
        """Nothing to do: the sub-CPU reports by itself."""


for _f in _LFIELDS:
    setattr(SubCpuLink, _f[0], _lf(*_f))
del _f


class _NoHandshake:
    """In place of PanelHandshake in snapshots made before the link itself became panel_hs."""
    low = False                     # the C bus's gate of panel_hs asks it (rzabus quiet_panel_hs): never due
    link = None

    def __init__(self, link=None):
        self.link = link

    def update(self) -> None:
        if self.link is not None:
            self.link.update()


def attach(machine, flash: bytes, adc: dict[int, float] | None = None,
           version_letter: str | None = None, sub: SubCpu | None = None) -> SubCpuLink:
    """Put the real sub-CPU on the main's link, with the Python bus or the C bus. sub: a sub-CPU
    already running (switch_in), else a new one from its reset."""
    bus = machine.bus
    if not hasattr(bus, "_advance_rest") or not hasattr(bus, "panel"):
        raise RuntimeError("sublink: not a main-CPU bus")
    link = SubCpuLink(bus, flash, adc, version_letter, sub)
    bus.panel = link
    # the link is also panel_hs: on the C bus the gate of panel_hs (a write of the main to port 7, where
    # the request line is) then runs link.update(), after which C copies the sub's pins (c_pull_down)
    bus.panel_hs = link
    refresh_cbus(bus)
    return link


def refresh_cbus(bus) -> None:
    """With the C bus (tools/rza1h/rzabus.py): its panel and handshake in C are given up for the
    Python link (its _attach_panel / _attach_hs keep anything that is not a PanelLink /
    PanelHandshake in Python), the ports re-read which pull-downs are Python (P5_4 and P7_9: the
    sub's pins), and the plan of the gated models is built again (the panel's gate asks
    SubCpuLink.quiet). Nothing to do with the Python bus. A snapshot load does all this itself
    (CSlice.attach)."""
    cb = bus.__dict__.get("_cbus")
    if cb is None:
        return
    cb._attach_panel(bus)
    cb._attach_hs(bus)
    cb._port_masks()
    cb._build_plan(bus)


# ---- the inferred model first, the real sub-CPU later (switch_in) --------------------------
LINK = 0x204994E0                    # the main's link block (J 1.40, J 1.41, E 1.41)
LINK_STATE, LINK_IMAGE = 0x5C, 0x5D  # 0 = idle; the 22-byte control image last sent


def _link_idle(machine) -> bool:
    """The main is not in an exchange: its link state is idle, it neither requests nor listens, and the
    model has taken every byte the main wrote."""
    bus = machine.bus
    p = bus.ports
    panel = bus.panel
    if machine.uc.mem_read(LINK + LINK_STATE, 1)[0] != 0:
        return False
    if not p.driven(7, 11) or not p.driven(5, 3):
        return False
    seen = getattr(panel, "seen", None)
    return seen is None or seen >= len(bus.scif[3].tx)


def prepare_sub(flash: bytes, image: bytes, adc: dict[int, float] | None = None) -> SubCpu:
    """A sub-CPU on its own, brought to where it is at the main screen: started by the main (A4), put
    to sleep and woken as the main does at a power-up (A3, A1), and given the main's control image.
    What it answers is thrown away (the main has its status table from the model already)."""
    from tools.stm32l0 import master as M
    sub = SubCpu(flash)
    for ch, v in (DEFAULT_ADC if adc is None else adc).items():
        sub.bus.adc.values[ch] = v
    sub.bus.gpio["C"].set_input(14, 0)
    sub.bus.gpio["C"].set_input(15, 1)
    sub.run(2_000_000)                                 # its own start-up (it then sleeps)
    link = M.Master(sub.bus, sub.run)

    def drain():
        n = 0
        while link.attention() and n < 8:
            link.receive()
            n += 1
        sub.run(160_000)                               # 10 ms
        while link.attention() and n < 16:
            link.receive()
            n += 1
    for frame in (M.command(0xA4), M.command(0xA3), M.command(0xA1), M.write(0, image)):
        link.send(frame)
        drain()
    return sub


def switch_in(machine, flash: bytes, adc: dict[int, float] | None = None,
              version_letter: str | None = "J", max_steps: int = 400_000_000) -> SubCpuLink:
    """Replace the inferred model (PanelLink) on a running main by the real sub-CPU. The main is run
    on until its link is idle (at most max_steps instructions); the sub is then prepared from the
    main's last control image (prepare_sub) and attached. Booting with the model and switching here
    is much faster than booting with the sub, but the main's start-up exchange is then the model's,
    not the sub's."""
    if has_sub(machine):
        return machine.bus.panel
    done = 0
    while not _link_idle(machine):
        if done >= max_steps:
            raise RuntimeError("switch_in: the main's link did not become idle")
        machine.run(200_000)
        done += 200_000
    image = bytes(machine.uc.mem_read(LINK + LINK_IMAGE, 22))
    sub = prepare_sub(flash, image, adc)
    return attach(machine, flash, adc, version_letter, sub)


def has_sub(machine) -> bool:
    """True when the machine's panel link is the real sub-CPU (attached or from a snapshot)."""
    return isinstance(machine.bus.__dict__.get("panel"), SubCpuLink)


# ---- a machine booted with the sub-CPU (the start state of the tools) ----------------------
# A freshly attached sub-CPU starts from its reset and knows nothing of the link: it cannot be put
# on a main that was booted with the inferred model (its start-up exchange with the main is over).
# The tools therefore boot the main and the sub together from power-on once and keep that machine
# as a snapshot (the sub's state is in it: SubCpu.__getstate__).

POWER_RELEASE = 600_000_000          # instructions with POWER held (as gui.py / service.py)
BOOT_STEPS = 5_100_000_000           # power-on to the main screen
DEFAULT_IMAGE = "work/subcpu_flash.bin"   # the sub-CPU's flash image, prepared by the user (README)
SUB_FLASH_SIZE = 0x10000                  # STM32L051R8: 64 KiB of flash at 0x08000000
# 'J': the version check of both mains accepts a sub whose 5th version character is 'J',
# and the Japanese main accepts nothing else
DEFAULT_LETTER = "J"


def sub_flash(path=None) -> bytes:
    """The sub-CPU's 64 KiB flash image (its flash as the sub-CPU sees it at 0x08000000), from a
    file the user prepared; by default work/subcpu_flash.bin. Nothing here reads an update file."""
    from pathlib import Path
    from emu_unicorn import shared_work
    places = [Path(path)] if path else shared_work.places(Path(DEFAULT_IMAGE).name)
    p = next((p for p in places if p.is_file()), None)
    if p is None:
        raise FileNotFoundError(f"no sub-CPU flash image at {' or '.join(map(str, places))}: prepare one (README)")
    data = p.read_bytes()
    if len(data) != SUB_FLASH_SIZE:
        raise ValueError(f"{p}: the sub-CPU flash image must be {SUB_FLASH_SIZE} bytes, not {len(data)}")
    sp, reset = int.from_bytes(data[0:4], "little"), int.from_bytes(data[4:8], "little")
    if not (0x20000000 <= sp <= 0x20002000 and reset & 1 and 0x08000000 <= reset < 0x08000000 + SUB_FLASH_SIZE):
        raise ValueError(f"{p}: does not start with a Cortex-M vector table for this chip "
                         f"(stack {sp:#x}, reset {reset:#x})")
    return data


def boot(flash: bytes, spi4: bytes | None, eeprom: bytes | None, sub: bytes,
         version_letter: str | None = DEFAULT_LETTER, steps: int = BOOT_STEPS, c: bool | None = None,
         hold=(), sd=None):
    """Power on a main machine with the real sub-CPU attached, hold POWER, let go and run to `steps`
    instructions. hold: (row, bit) keys held on the sub's ladders from power-on (released at the
    end). sd: an SD card image inserted at power-on. Returns (machine, link)."""
    from emu_unicorn.run import UnicornMachine, attach_spi_flash, insert_sd, load_eeprom
    m = UnicornMachine(flash, c=c)
    if eeprom:
        load_eeprom(m, eeprom)
    if spi4:
        attach_spi_flash(m, spi4)
    for ch in (4, 5, 6):
        m.bus.adc.values[ch] = 1023                   # the main's own key ladders idle
    if sd:
        insert_sd(m, sd)
    link = attach(m, sub, version_letter=version_letter)
    for k in hold:
        link.press_key(*k)
    m.run(min(POWER_RELEASE, steps))
    m.bus.ports.inputs[3] |= 1 << 9                   # POWER let go
    if steps > m.steps_done:
        r = m.run(steps - m.steps_done)
        if r["status"] != "step limit":
            raise RuntimeError(f"boot with the sub-CPU stopped: {r['status']} at {r['pc']:#x}")
    if hold:
        link.release_keys()
    return m, link


def main(argv=None) -> int:
    """Boot a main machine with the real sub-CPU and save it as a snapshot for gui.py --load,
    radio.py's snapshots and the service's load command."""
    import argparse
    import time
    from pathlib import Path
    ap = argparse.ArgumentParser(description=main.__doc__.splitlines()[0])
    ap.add_argument("flash", type=Path, help="the main's flash image (e.g. work/705J140.flash.bin)")
    ap.add_argument("--spi4", type=Path, required=True, help="part_a image for the SPI flash on RSPI4")
    ap.add_argument("--eeprom", type=Path, required=True, help="an initialised EEPROM image")
    ap.add_argument("--sub-image", type=Path, help=f"the sub-CPU's 64 KiB flash image (default {DEFAULT_IMAGE})")
    ap.add_argument("--letter", default=DEFAULT_LETTER,
                    help="version letter given to the main ('J', default; 'none' = as the sub sends it)")
    ap.add_argument("--steps", type=int, default=BOOT_STEPS)
    ap.add_argument("--python-bus", action="store_true", help="the Python bus instead of the C bus")
    ap.add_argument("--save", type=Path, required=True, help="the snapshot to write")
    a = ap.parse_args(argv)
    t0 = time.time()
    from emu_unicorn.radio import image_of
    try:
        flash = image_of(a.flash, "ic705")
    except (OSError, ValueError) as e:
        ap.error(str(e))
    letter = None if a.letter.lower() == "none" else a.letter
    m, link = boot(flash, a.spi4.read_bytes(), a.eeprom.read_bytes(), sub_flash(a.sub_image),
                   letter, a.steps, c=False if a.python_bus else None)
    warn = bytes(m.uc.mem_read(0x20392F14, 4))
    print(f"booted in {time.time() - t0:.0f} s: {m.steps_done} instructions, {m.bus.ticks / P0_HZ:.2f} s emulated, "
          f"{len(link.frames_in)} frames to the sub, {len(link.frames_out)} from it, warning flags {warn.hex()}")
    a.save.parent.mkdir(parents=True, exist_ok=True)
    tmp = a.save.with_name(a.save.name + ".tmp")
    m.save_snapshot(tmp)
    tmp.replace(a.save)
    print(f"saved {a.save}")
    return 0 if warn == bytes(4) else 1


if __name__ == "__main__":
    # through the imported module: a snapshot must name emu_unicorn.sublink.SubCpuLink, not __main__'s
    from emu_unicorn.sublink import main as _main
    raise SystemExit(_main())
