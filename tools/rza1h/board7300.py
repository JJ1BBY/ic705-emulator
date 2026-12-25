"""The IC-7300's board: a table for tools/rza1h/board.py.

What is known of the IC-7300's partners, from what its firmware is seen to wait for. The addresses in the
comments are of program 1.43.
"""

from __future__ import annotations

from .board import (POWER_GATE, POWER_HOLD_TICKS, SCIF_CHANNELS, SCIF_RXI, SCIF_TXI, STB_PAIRS,  # noqa: F401
                    SYNC_RX_BYTES, SYNC_RX_DEFAULT, TOUCH_STATE, TOUCH_XY, VERSION_REQUEST, VERSION_TYPE, WDT_BASE, WDT_DIV,
                    Board, BoardBus, CivBus, FrontLink, FRONT_TABLE, IRQRR, Ssif16, SyncRx, Wdt, _new_ssif16,
                    _standby_acks, front_frame, rbit32, sync_word, version_value)

BOARD = "ic7300"

# The front unit's link: SCIF3. The CI-V-style buses: SCIF0 and SCIF1 (FE ... FD; the program checks the echo of
# each byte it sends, 0x200108B0, and its receive handler 0x20010B6C keeps only the last byte of an interrupt) [V].
FRONT_CHANNEL = 3
CIV_CHANNELS = (0, 1)

# RIIC channels the program refers to, and the EEPROM: on RIIC2 the
# program reads 0x50 at 0x3E00 and 0x3E80, 2-byte register addresses [G: an EEPROM, by its use].
RIIC_CHANNELS = (1, 2)
EEPROM_RIIC, EEPROM_ADDRS = 2, (0x50,)

# Power key [G: from the program, not from the hardware]:
# P1_7 reads low while the key is held; pressing it raises the external interrupt pin IRQ7
# (GIC 39; IRQRR 0xFCFEF804 bit 7). While the radio is "off", the program sleeps in software
# standby (0x20029914) and the IRQ7 handler (0x20029774) turns it on when P1_6 is high and
# P1_7 stays low longer than its limit (taken as 90 ms).
POWER_PORT, POWER_BIT = 1, 7
POWER_IRQ = 39                               # GIC ID of IRQ7

# A transmit request input [V: 0x200B51E8 copies PPR2 bit 15 to 0x203DEF57, and 0x20065374 turns it
# into the request 0x0800 of the transmit state machine (0x203903F4)]. High = transmit; which
# connector line it is (SEND, PTT) is not known [?]. Kept low (no request)
# always: nothing here raises it.
SEND_PORT, SEND_BIT = 2, 15

# SCIF5 runs in clock-synchronous mode (SMR bit 7) as a receiver: the program sets RE in SCSCR
# (0x200B0DD0) and waits (0x200B23B4) until its RXI5 handler (0x200B296C) has 4 bytes, which it
# takes as one 32-bit value, bit-reversed. Which chip answers is not known [?]. The program sorts
# the values by their top 4 bits (0x200B0DE0): 0 = nothing, 1 = a count it turns into dial steps,
# 8 = data it keeps, and 2 ends a pending read request. With only zeros, the request queue of
# this link (0x20414DA0, busy flag 0x203906ED) never empties and the program's main loop
# (0x20052E4C) waits for ever; so the default answer is a value of type 2 [G: what the real chip
# sends is not known].
SYNC_RX_CHANNEL = 5


# Snapshots made before board.py name these here.
Ssif7300, _new_ssif7300 = Ssif16, _new_ssif16

IC7300 = Board(
    name=BOARD,
    parts=(("sync_rx", lambda bus: SyncRx(bus, SYNC_RX_CHANNEL)),
           ("front", lambda bus: FrontLink(bus, FRONT_CHANNEL)),
           ("wdt", Wdt),
           ("stb_ack", _standby_acks),
           ("civ", lambda bus: {n: CivBus(bus, n) for n in CIV_CHANNELS})),
    updates=("wdt", "front", "civ"),
    riic=RIIC_CHANNELS, eeprom=(EEPROM_RIIC, EEPROM_ADDRS),
    pins_low=((SEND_PORT, SEND_BIT),),
    power_key=(POWER_PORT, POWER_BIT, POWER_IRQ - 32),
    ram=((0, 0x00100000),))                      # CS0: nothing is there (emu_unicorn/run7300.py)


def _new_bus7300() -> "Bus7300":
    return Bus7300.__new__(Bus7300)


class Bus7300(BoardBus):
    desc = IC7300

    def __reduce__(self):
        return (_new_bus7300, (), self.__getstate__())
