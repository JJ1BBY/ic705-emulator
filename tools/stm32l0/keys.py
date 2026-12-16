"""The front keys as the sub-CPU reads them: four resistor ladders on ADC channels
0, 1, 14 and 15.

Found by running the sub-CPU firmware 1.20-E00 in the emulator: from "no key" (full
scale) each ADC input was set straight to a value (steps of 16 out of 1023) and the
unasked report of status bytes 51-52 read (notes/sub-cpu-emulator.md). A key is seen
in four windows (10-bit result): 0-111, 224-303, 464-575, 752-831 (to the step size);
values between them are no key from idle, but a key already held stays held while the
value moves on (a slow sweep makes the windows look wider). Channel 0 has three keys. The windows are the
main CPU's control-image bytes 14-21 (each x4 in 10 bits; the values are not kept here); with them at
0 no key is seen. Key names are the main CPU's (notes/emulator.md item 69, notes/keys.md): (row, bit) of the status bytes.
"""

from __future__ import annotations

# row 1 bit 7 (code 0x0A) is not on a ladder: it is pin PC15, low while pressed (found by pulling
# each input pin low in turn; the main's name for it, XFC, is from notes/keys.md, by elimination)
PIN_KEY = (1, 7)

LEVELS = (0.05, 0.26, 0.51, 0.77)        # the middle of each window, as a fraction of full scale
IDLE = 1.0
LADDERS = (0, 1, 14, 15)

# (row, bit) -> (ADC channel, band)
KEYS = {
    (0, 0): (0, 0), (0, 1): (0, 1), (0, 2): (0, 2),
    (0, 3): (1, 0), (0, 4): (1, 1), (0, 5): (1, 2), (0, 6): (1, 3),
    (0, 7): (14, 0), (1, 0): (14, 1), (1, 1): (14, 2), (1, 2): (14, 3),
    (1, 3): (15, 0), (1, 4): (15, 1), (1, 5): (15, 2), (1, 6): (15, 3),
}
NAMES = {
    "PBT_PUSH": (0, 0), "MULTI_PUSH": (0, 1), "RIT": (0, 2), "MENU": (0, 3), "AF_PUSH": (0, 4),
    "CALL": (0, 5), "VOX": (0, 6), "FUNCTION": (0, 7), "MSCOPE": (1, 0), "QUICK": (1, 1),
    "EXIT": (1, 2), "SPEECH": (1, 3), "AUTOTUNE": (1, 4), "SCAN": (1, 5), "MPAD": (1, 6),
}


def release_all(adc) -> None:
    for ch in LADDERS:
        adc.values[ch] = IDLE


def press(adc, key) -> None:
    """Hold one key (a name of NAMES or a (row, bit)); one key per ladder at a time."""
    row_bit = NAMES[key] if isinstance(key, str) else key
    ch, band = KEYS[row_bit]
    adc.values[ch] = LEVELS[band]
