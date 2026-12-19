"""Serial sound interface (SSIF) audio streams, as the IC-705 firmware uses
them (notes/sd-and-audio.md). RZ/A1H manual section 19: channel n at
0xE820B000 + 0x800 n; SSICR +0x00, SSISR +0x04, SSIFCR +0x10, SSIFSR +0x14,
SSIFTDR +0x18, SSIFRDR +0x1C.

The firmware runs SSIF0 (receive and transmit), SSIF3 and SSIF5 (receive)
in slave mode (SSICR SCKD = SWSD = 0: the bit clock and word select come
from the other chip), 24-bit data in 32-bit system words, two channels
(left, right) per frame, and moves the data with DMA in continuous mode
(two register sets used alternately, 288 bytes each). The sample rate is
set by the other chip and is not known: `rate` (48 kHz by default) is an
assumption.

Receive data come from `sources[ch]`, a function (frames) -> list of
(left, right) signed 24-bit samples; transmit data go to `sinks[ch]` as
(left, right) pairs. Samples are placed in bits 31:8 of the 32-bit word
(an assumption: PDTA = 0 in SSICR; check with recorded audio).
"""

from __future__ import annotations

import math

BASE = 0xE820B000
STEP = 0x800
P0_HZ = 32_000_000


def channel_of(addr: int) -> int | None:
    if BASE <= addr < BASE + 6 * STEP and (addr - BASE) % STEP in (0x18, 0x1C):
        return (addr - BASE) // STEP
    return None


def tone(freq_l: float, freq_r: float | None = None, rate: int = 48000, level: float = 0.25):
    """A source of two sine tones (left, right), continuous across calls."""
    state = {"n": 0}
    fr = freq_l if freq_r is None else freq_r
    amp = int(level * (1 << 23))

    def src(frames: int):
        n0 = state["n"]
        state["n"] += frames
        return [(int(amp * math.sin(2 * math.pi * freq_l * (n0 + i) / rate)),
                 int(amp * math.sin(2 * math.pi * fr * (n0 + i) / rate))) for i in range(frames)]
    return src


def samples_source(left, right=None, lead: int = 0):
    """A source that plays given signed 24-bit samples (at the stream rate)
    after `lead` frames of silence, then silence. `right` defaults to 0."""
    state = {"n": -lead}

    def src(frames: int):
        n0 = state["n"]
        state["n"] += frames
        out = []
        for i in range(n0, n0 + frames):
            l = left[i] if 0 <= i < len(left) else 0
            r = right[i] if right is not None and 0 <= i < len(right) else 0
            out.append((l, r))
        return out

    words: list = []                     # C-2.12: the 32-bit words of all frames, made on the first raw() call

    def raw(frames: int) -> bytes:
        """The same frames as src(frames), already as Ssif.rx_bytes puts them (sample << 8 in a
        little-endian 32-bit word, left then right); advances the same position."""
        if not words:
            import numpy as np
            nf = max(len(left), len(right) if right is not None else 0)
            w = np.zeros((nf, 2), dtype=np.int64)
            w[:len(left), 0] = np.asarray(left, dtype=np.int64)
            if right is not None:
                w[:len(right), 1] = np.asarray(right, dtype=np.int64)
            words.append(((w & 0xFFFFFF) << 8).astype("<u4").tobytes())
        buf = words[0]
        n0 = state["n"]
        state["n"] += frames
        a, b = max(n0, 0), min(n0 + frames, len(buf) // 8)
        if a == n0 and b == n0 + frames:
            return buf[8 * a:8 * b]
        out = bytearray(8 * frames)
        if a < b:
            out[8 * (a - n0):8 * (b - n0)] = buf[8 * a:8 * b]
        return bytes(out)
    src.raw = raw
    return src


def wav_to_samples(path, rate: int = 48000, level: float = 1.0) -> list[int]:
    """Read a mono 16-bit WAV and resample it (linear) to `rate`, as signed
    24-bit samples scaled by `level`."""
    import wave
    import numpy as np
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64)
        src_rate = w.getframerate()
    t = np.arange(int(len(x) * rate / src_rate)) * src_rate / rate
    y = np.interp(t, np.arange(len(x)), x) * 256 * level
    return [int(v) for v in np.clip(y, -(1 << 23), (1 << 23) - 1)]


def _new_ssif() -> "Ssif":
    return Ssif.__new__(Ssif)


class Ssif:
    def __reduce__(self):
        # the same pickle (and key order) with the C version (tools/rza1h/rzabus.py, C-2.3)
        return (_new_ssif, (), dict(sorted(self.__dict__.items())))

    def __init__(self, bus, rate: int = 48000):
        self.bus = bus
        self.rate = rate
        self.sources: dict = {}
        self.sinks: dict[int, list] = {}
        self.sink_limit = 48000 * 10            # frames kept per channel

    def ws_level(self) -> int:
        """Level of the word select (L/R clock) at the current bus time:
        `rate` periods per second, high and low for half a period each. Port
        P2_9 reads it (Bus.ensure_models); the firmware's audio start-up
        (0x200FF07C) waits for six edges of it, with a timeout, before it
        enables the receive and transmit DMA."""
        return (self.bus.ticks * self.rate * 2 // P0_HZ) & 1

    FRAME_BYTES = 8                      # bytes of one frame in memory (two 32-bit slots: left, right)

    def frames_in(self, nbytes: int) -> int:
        """The frames a DMA transfer of nbytes carries (at least one)."""
        return max(nbytes, self.FRAME_BYTES) // self.FRAME_BYTES

    def frame_ticks(self, frames: int) -> int:
        return int(frames * P0_HZ / self.rate)

    def rx_bytes(self, ch: int, nbytes: int) -> bytes:
        frames = nbytes // 8
        src = self.sources.get(ch)
        raw = getattr(src, "raw", None)
        if raw is not None:                 # C-2.12: samples_source keeps its frames as words
            return raw(frames)[:nbytes]
        pairs = src(frames) if src else [(0, 0)] * frames
        out = bytearray()
        for left, right in pairs:
            for s in (left, right):
                out += ((s & 0xFFFFFF) << 8).to_bytes(4, "little")
        return bytes(out[:nbytes])

    def tx_bytes(self, ch: int, data: bytes) -> None:
        sink = self.sinks.setdefault(ch, [])
        for i in range(0, len(data) - 7, 8):
            l = int.from_bytes(data[i:i + 4], "little") >> 8
            r = int.from_bytes(data[i + 4:i + 8], "little") >> 8
            sink.append((l - (1 << 24) if l & 0x800000 else l, r - (1 << 24) if r & 0x800000 else r))
        if len(sink) > self.sink_limit:
            del sink[:len(sink) - self.sink_limit]
