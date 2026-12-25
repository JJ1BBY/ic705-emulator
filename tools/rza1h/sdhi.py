"""SD host interface channel 0 and an SDHC card (stage H5).

Host registers from the RZ/A1H manual, section 50 (16-bit registers at
0xE804E000): SD_CMD +0x00, SD_ARG0/1 +0x04/+0x06, SD_STOP +0x08, SD_SECCNT
+0x0A, SD_RSP00..07 +0x0C..+0x1A, SD_INFO1 +0x1C, SD_INFO2 +0x1E, masks
+0x20/+0x22, SD_CLK_CTRL +0x24, SD_SIZE +0x26, SD_OPTION +0x28,
SD_ERR_STS1/2 +0x2C/+0x2E, SD_BUF0 +0x30, CC_EXT_MODE +0xD8, SOFT_RST +0xE0,
VERSION +0xE2, EXT_SWAP +0xF0.

SD_INFO1: bit0 response end, bit2 access end, bit3/bit4 card removed/
inserted, bit5 card present, bit7 write protect (1 = not protected).
SD_INFO2: bit0-6 errors (bit6 response timeout), bit8 BRE (SD_BUF can be
read), bit9 BWE (can be written), bit13 SCLKDIVEN (bus free), bit14 CBSY.
Flags are cleared by writing 0 to them (1 keeps). Interrupts (level,
assumptions about which line is which): 302 card detect (INFO1 bits 3/4),
303 card access (other INFO1/INFO2 bits), each when the flag is set and its
mask bit is 0.

SD_CMD in "normal mode" (bits 10:8 = 0): bits 5:0 command index, bits 7:6
= 01 for an application command (ACMD); the host picks the response type.
Extended mode (bits 10:8 != 0) is accepted too. Commands complete a few
ticks after the write (update()). Data goes through SD_BUF0 by the CPU,
byte 0 of the block in the low byte (an assumption: the firmware checks
the boot-sector signature, which would show a wrong order).

The card is an SDHC card (block addressing) whose contents are a bytearray
(a disk image file); its commands follow the public SD Physical Layer
Simplified Specification (general knowledge, no vendor documents).
"""

from __future__ import annotations

from typing import Callable

BASE = 0xE804E000
IRQ_CD, IRQ_ACCESS = 302, 303
DELAY = 64                     # ticks from SD_CMD to the end of the command


def create_sparse(path, size: int) -> None:
    """A new file of `size` bytes that takes disk space only where it is written. On Windows (NTFS) the
    file is marked sparse first (FSCTL_SET_SPARSE); without it, extending the file allocates all of it
    (a 4 GiB card took 4 GiB on the disk). Elsewhere truncate() already makes a sparse file."""
    import sys
    with open(path, "wb") as f:
        if sys.platform == "win32":
            import ctypes
            import msvcrt
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                          wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                          wintypes.LPVOID]
            k.DeviceIoControl.restype = wintypes.BOOL
            done = wintypes.DWORD()
            h = msvcrt.get_osfhandle(f.fileno())
            if k.DeviceIoControl(h, 0x000900C4, None, 0, None, 0, ctypes.byref(done), None):   # FSCTL_SET_SPARSE
                # f.truncate() would extend the file by writing zeros (the C runtime's _chsize), which
                # allocates them even in a sparse file: move the end of the file instead
                k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
                k.SetEndOfFile.argtypes = [wintypes.HANDLE]
                if k.SetFilePointerEx(h, size, None, 0) and k.SetEndOfFile(h):
                    return
        f.truncate(size)


def disk_size(path) -> int:
    """Bytes the file takes on the disk (the allocated part of a sparse file); the apparent size elsewhere."""
    import os
    import sys
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.GetCompressedFileSizeW.restype = wintypes.DWORD
        hi = wintypes.DWORD()
        lo = k.GetCompressedFileSizeW(str(path), ctypes.byref(hi))
        return hi.value << 32 | lo
    st = os.stat(path)
    return getattr(st, "st_blocks", 0) * 512 or st.st_size


def open_image(path, size: int | None = None):
    """A card image file mapped into memory (created sparse with `size`
    bytes if it does not exist)."""
    import mmap
    import os
    if not os.path.exists(path):
        create_sparse(path, size or 4 * 1024 ** 3)
    f = open(path, "r+b")
    return mmap.mmap(f.fileno(), 0)


class SdCard:
    """An SDHC card backed by `image` (a bytearray or an mmap of an image
    file; length multiple of 512). Snapshots keep only `path`; reopen the
    image with open_image() after loading one (Bus.ensure_models does)."""

    RCA = 0x1234

    def __getstate__(self):
        d = dict(self.__dict__)
        d["image"] = None
        return d

    def reopen(self) -> None:
        if self.image is None and getattr(self, "path", None):
            self.image = open_image(self.path)

    def __init__(self, image, path: str | None = None):
        self.path = path
        self.image = image
        self.state = "idle"
        self.app = False
        self.blocks = len(image) // 512
        self.write_protect = False

    def cid(self) -> int:
        # manufacturer 0x7F (made up), OEM "CR", name "IC705E", rev 1.0, serial, date
        b = bytes([0x7F]) + b"CR" + b"IC705" + bytes([0x10]) + (0x12345678).to_bytes(4, "big") + bytes([0x01, 0x6B])
        return int.from_bytes(b + b"\x01", "big")

    def csd(self) -> int:
        # CSD version 2.0 (SDHC): C_SIZE = blocks / 1024 - 1, READ_BL_LEN 9
        c_size = max(self.blocks // 1024 - 1, 0)
        v = 1 << 126                                   # CSD_STRUCTURE = 1
        v |= 0x0E << 112                               # TAAC
        v |= 0x32 << 96                                # TRAN_SPEED 25 MHz
        v |= 0x5B5 << 84                               # CCC
        v |= 9 << 80                                   # READ_BL_LEN
        v |= (c_size & 0x3FFFFF) << 48
        v |= 1 << 46 | 0x7F << 39                      # ERASE_BLK_EN, SECTOR_SIZE
        v |= 9 << 22 | 2 << 26                         # WRITE_BL_LEN, R2W_FACTOR
        return v | 1                                   # CRC field (not checked) and end bit

    def status(self) -> int:
        st = {"idle": 0, "ready": 1, "ident": 2, "stby": 3, "tran": 4, "data": 5, "rcv": 6, "prg": 7}[self.state]
        return st << 9 | 0x100 | (0x20 if self.app else 0)          # READY_FOR_DATA, APP_CMD

    def command(self, cmd: int, arg: int, acmd: bool):
        """Returns (response kind, value, data phase) where kind is 'none',
        'r1', 'r1b', 'r2', 'r3', 'r6', 'r7' and data phase is None, ('read',
        bytes-producer, count) or ('write', block)."""
        self.app = False
        if acmd:
            if cmd == 41:                                  # SD_SEND_OP_COND
                if self.state == "idle":
                    self.state = "ready"
                return "r3", 0xC0FF8000, None              # power up done, CCS = 1 (SDHC)
            if cmd == 6:                                   # SET_BUS_WIDTH
                return "r1", self.status(), None
            if cmd == 42:
                return "r1", self.status(), None
            if cmd == 13:                                  # SD_STATUS, 64 bytes
                return "r1", self.status(), ("read", lambda i: bytes(64), 1)
            if cmd == 51:                                  # SEND_SCR, 8 bytes
                scr = bytes([0x02, 0x35, 0x80, 0x00, 0, 0, 0, 0])   # SD 2.0, 1/4-bit, CMD23 no
                return "r1", self.status(), ("read", lambda i: scr, 1)
            if cmd == 23:
                return "r1", self.status(), None
        if cmd == 0:
            self.state = "idle"
            return "none", 0, None
        if cmd == 8:                                       # SEND_IF_COND
            return "r7", arg & 0xFFF, None
        if cmd == 55:                                      # APP_CMD
            self.app = True
            return "r1", self.status(), None
        if cmd == 2:
            self.state = "ident"
            return "r2", self.cid(), None
        if cmd == 3:
            self.state = "stby"
            return "r6", self.RCA << 16 | 0x0500, None
        if cmd == 9:
            return "r2", self.csd(), None
        if cmd == 10:
            return "r2", self.cid(), None
        if cmd == 7:
            self.state = "tran" if arg >> 16 == self.RCA else "stby"
            return "r1b", self.status(), None
        if cmd == 13:
            return "r1", self.status(), None
        if cmd == 16:                                      # SET_BLOCKLEN
            return "r1", self.status(), None
        if cmd == 6:                                       # SWITCH_FUNC, 64-byte status
            sw = bytearray(64)
            sw[0:2] = (100).to_bytes(2, "big")             # max current
            sw[12:14] = b"\x80\x03"                       # function group 1 supports 0 and 1
            return "r1", self.status(), ("read", lambda i: bytes(sw), 1)
        if cmd in (17, 18):
            return "r1", self.status(), ("read", lambda i: self._block(arg + i), None if cmd == 18 else 1)
        if cmd in (24, 25):
            return "r1", self.status(), ("write", arg, None if cmd == 25 else 1)
        if cmd == 12:                                      # STOP_TRANSMISSION
            self.state = "tran"
            return "r1b", self.status(), None
        if cmd in (32, 33, 38):                            # erase: accepted, nothing done
            return "r1b" if cmd == 38 else "r1", self.status(), None
        return "timeout", 0, None

    def _block(self, n: int) -> bytes:
        if n >= self.blocks:
            return bytes(512)
        return bytes(self.image[n * 512:(n + 1) * 512])

    def write_block(self, n: int, data: bytes) -> None:
        if n < self.blocks and not self.write_protect:
            self.image[n * 512:(n + 1) * 512] = data


class Sdhi:
    """SD host interface channel 0 with an optional card."""

    def __init__(self, bus, base: int = BASE):
        self.bus, self.base = bus, base
        self.card: SdCard | None = None
        self.pending: tuple | None = None        # (due tick, command word)
        self.buf = bytearray()                   # bytes the CPU can read now
        self.reading = None                      # (producer, next index, blocks left or None)
        self.writing = None                      # (first block, index, blocks left or None)
        self.wbuf = bytearray()
        self.log: list[tuple] = []
        self.flags = {0x1C: 0x0080, 0x1E: 0x2000}     # SD_INFO1/2, kept here (write-0-to-clear)
        g = lambda off: base + off
        # reset values, but keep what the firmware already wrote (a model
        # added to an older snapshot must not undo the driver's settings)
        for off, v in ((0x1C, 0x0080), (0x1E, 0x2000), (0x20, 0xFFFF), (0x22, 0xFFFF), (0xE2, 0x8103)):
            if base + off not in bus.regs:
                bus._put(base + off, 2, v)
        bus.on_write(g(0x00), 2, self._cmd)
        bus.on_write(g(0x1C), 2, lambda v: self._clear(0x1C, v, 0x031D))
        bus.on_write(g(0x1E), 2, lambda v: self._clear(0x1E, v, 0x837F))
        # (SD_INFO1/2 are read from the registers, which _put keeps the same as `flags`: the programs look at them
        # more than a thousand times a second, and a hook on them went through Python)
        bus.on_write(g(0xE0), 2, self._soft_reset)
        bus.on_read_sized(g(0x30), self._buf_read)
        bus.on_write_sized(g(0x30), self._buf_write)

    def plain_flags(self) -> None:
        """A snapshot made when reads of SD_INFO1/2 had hooks."""
        for off, v in self.flags.items():
            if self.bus.read_hooks.pop(self.base + off, None) is not None:
                self.bus._put(self.base + off, 2, v)

    # ---- card ------------------------------------------------------------------
    def insert(self, card: SdCard) -> None:
        self.card = card
        i1 = (self._get(0x1C) | 0x0030) & ~0x0008     # present, inserted
        if not card.write_protect:
            i1 |= 0x0080
        self._put(0x1C, i1)
        self.bus.gate_touch(self.base)

    def remove(self) -> None:
        self.card = None
        self._put(0x1C, (self._get(0x1C) & ~0x0030) | 0x0008)
        self.bus.gate_touch(self.base)

    # ---- registers -------------------------------------------------------------
    def _get(self, off: int) -> int:
        if off in self.flags:
            return self.flags[off]
        return self.bus._get(self.base + off, 2)

    def _put(self, off: int, v: int) -> None:
        if off in self.flags:
            self.flags[off] = v & 0xFFFF
        self.bus._put(self.base + off, 2, v & 0xFFFF)

    def _clear(self, off: int, written: int, clearable: int) -> None:
        """Writing 0 clears a flag, 1 keeps it; other bits are read-only."""
        self._put(off, self.flags[off] & (written | ~clearable))

    def _soft_reset(self, v: int) -> None:
        if not v & 1:                                   # SDRST = 0: reset state
            self.pending = None
            self.buf.clear()
            self.reading = self.writing = None
            i1 = self._get(0x1C) & 0x00B0              # keep the card state bits
            self._put(0x1C, i1)
            self._put(0x1E, 0x2000)

    def _cmd(self, v: int) -> None:
        if self._get(0x1E) & 0x4000:                    # CBSY: illegal access
            self._set(0x1E, 0x8000)
            return
        self._put(0x1E, (self._get(0x1E) | 0x4000) & ~0x2000)
        self.pending = (self.bus.ticks + DELAY, v)

    def _set(self, off: int, bits: int) -> None:
        self._put(off, self._get(off) | bits)

    def update(self) -> None:
        if self.pending and self.bus.ticks >= self.pending[0]:
            _, v = self.pending
            self.pending = None
            self._execute(v)
        self._irqs()

    def next_event(self):
        return self.pending[0] if self.pending else None

    def _irqs(self) -> None:
        i1, i2 = self._get(0x1C), self._get(0x1E)
        m1, m2 = self._get(0x20), self._get(0x22)
        g = self.bus.gic
        if i1 & ~m1 & 0x0018 and not g.is_active(IRQ_CD):
            g.raise_irq(IRQ_CD)
        if (i1 & ~m1 & 0x0005 or i2 & ~m2 & 0x837F) and not g.is_active(IRQ_ACCESS):
            g.raise_irq(IRQ_ACCESS)

    def _end(self, ok: bool = True, timeout: bool = False) -> None:
        i2 = self._get(0x1E) & ~0x4000 | 0x2000
        if timeout:
            i2 |= 0x0040
        self._put(0x1E, i2)

    def _execute(self, v: int) -> None:
        cmd = v & 0x3F
        acmd = (v >> 6) & 3 == 1
        arg = self._get(0x04) | self._get(0x06) << 16
        if self.card is None:
            self.log.append(("cmd", cmd, acmd, arg, "no card"))
            self._end(timeout=True)
            return
        kind, val, data = self.card.command(cmd, arg, acmd)
        self.log.append(("cmd", cmd, acmd, arg, kind))
        if kind == "timeout":
            self._end(timeout=True)
            return
        for n in range(8):
            self._put(0x0C + 2 * n, 0)
        if kind == "r2":
            r = val >> 8                                # response bits 127:8
            for n in range(7):
                self._put(0x0C + 2 * n, (r >> (16 * n)) & 0xFFFF)
            self._put(0x1A, (r >> 112) & 0xFF)
        elif kind != "none":
            self._put(0x0C, val & 0xFFFF)
            self._put(0x0E, (val >> 16) & 0xFFFF)
        self._set(0x1C, 0x0001)                         # response end
        if data is None:
            self._end()
            if cmd == 12:
                self.reading = self.writing = None
            return
        count = self._get(0x0A) if (v >> 13) & 1 or cmd in (18, 25) else 1
        if data[0] == "read":
            producer, nblocks = data[1], data[2]
            self.reading = [producer, 0, nblocks if nblocks is not None else (count or 65536)]
            self._load_next()
        else:
            nblocks = data[2] if data[2] is not None else (count or 65536)
            self.writing = [data[1], 0, nblocks]
            self.wbuf.clear()
            self._set(0x1E, 0x0200)                     # BWE

    def _size(self) -> int:
        return self._get(0x26) or 512

    def _load_next(self) -> None:
        producer, i, left = self.reading
        if left <= 0:
            self.reading = None
            self._set(0x1C, 0x0004)                     # access end
            self._end()
            return
        self.buf = bytearray(producer(i)[:self._size()])
        self.reading = [producer, i + 1, left - 1]
        self._set(0x1E, 0x0100)                         # BRE

    def _buf_read(self, size: int) -> int:
        if not self.buf:
            self._set(0x1E, 0x0020)                     # ERR5: illegal read
            return 0
        chunk, self.buf = bytes(self.buf[:size]), self.buf[size:]
        if not self.buf and self.reading is not None:
            self._load_next()
        return int.from_bytes(chunk.ljust(size, b"\0"), "little")

    def dma_read(self, count: int) -> bytes | None:
        """DMA from SD_BUF: `count` bytes once that many are in the buffer
        (whole blocks), else None (the DMA waits)."""
        if len(self.buf) < count and not (self.buf and count > len(self.buf) and self.reading is None):
            if len(self.buf) < count:
                # gather several blocks of a multiple-block read
                if self.reading is None or len(self.buf) == 0:
                    return None
        self.bus.gate_touch(self.base)
        out = bytearray()
        while len(out) < count and self.buf:
            take = min(count - len(out), len(self.buf))
            out += self.buf[:take]
            del self.buf[:take]
            if not self.buf and self.reading is not None:
                self._load_next()
        self._put(0x1E, self._get(0x1E) & ~0x0100)      # BRE is not used with DMA
        return bytes(out)

    def dma_write(self, data: bytes) -> None:
        self.bus.gate_touch(self.base)
        for i in range(0, len(data), 4):
            self._buf_write(int.from_bytes(data[i:i + 4].ljust(4, b"\0"), "little"), min(4, len(data) - i))

    def _buf_write(self, value: int, size: int) -> None:
        if self.writing is None:
            self._set(0x1E, 0x0010)                     # ERR4: illegal write
            return
        self.wbuf += value.to_bytes(size, "little")
        if len(self.wbuf) >= self._size():
            first, i, left = self.writing
            self.card.write_block(first + i, bytes(self.wbuf[:512]))
            self.wbuf.clear()
            left -= 1
            if left <= 0:
                self.writing = None
                self._set(0x1C, 0x0004)
                self._end()
            else:
                self.writing = [first, i + 1, left]
                self._set(0x1E, 0x0200)
