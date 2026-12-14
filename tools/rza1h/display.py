"""Render the VDC5 graphics layers of a machine model to images.

Register layout from the RZ/A1H manual (VDC5): for each graphics layer,
GRn_FLM2 = frame buffer base, GRn_FLM3 bits 30:16 = line offset (bytes),
GRn_FLM5 bits 26:16 = lines - 1, GRn_FLM6 bits 31:28 = format and
bits 26:16 = width - 1. Layer register blocks (channel 0): GR0 0xFCFF7600,
GR1 0xFCFF7D00, GR2 0xFCFF7700, GR3 0xFCFF7780.

No CPU emulator is imported: the caller passes a function that reads RAM.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

LAYERS = {"GR0": 0xFCFF7600, "GR1": 0xFCFF7D00, "GR2": 0xFCFF7700, "GR3": 0xFCFF7780}
FORMATS = {0: "RGB565", 1: "RGB888", 2: "ARGB1555", 3: "ARGB4444", 4: "ARGB8888",
           5: "CLUT8", 6: "CLUT4", 7: "CLUT1", 8: "YCbCr422", 9: "YCbCr444",
           10: "RGBA5551", 11: "RGBA8888"}
BYTES_PER_PIXEL = {0: 2, 1: 4, 2: 2, 3: 2, 4: 4, 10: 2, 11: 4, 5: 1}


@dataclass
class Layer:
    name: str
    base: int
    line_offset: int
    lines: int
    width: int
    fmt: int

    @property
    def format_name(self) -> str:
        return FORMATS.get(self.fmt, f"format {self.fmt}")

    @property
    def configured(self) -> bool:
        return self.base != 0 and self.width > 1 and self.lines > 0


def layer(get: Callable[[int, int], int], name: str) -> Layer:
    """Read a layer's settings; `get(addr, size)` reads a register."""
    r = LAYERS[name]
    flm3, flm5, flm6 = get(r + 0x10, 4), get(r + 0x18, 4), get(r + 0x1C, 4)
    return Layer(name, get(r + 0x0C, 4), (flm3 >> 16) & 0x7FFF,
                 ((flm5 >> 16) & 0x7FF) + 1, ((flm6 >> 16) & 0x7FF) + 1, flm6 >> 28)


def _rgb(fmt: int, px: bytes) -> tuple[int, int, int]:
    if fmt == 0:                                   # RGB565
        v = px[0] | px[1] << 8
        return ((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31
    if fmt in (1, 4):                              # (A)RGB8888, little-endian B, G, R, A
        return px[2], px[1], px[0]
    if fmt == 2:                                   # ARGB1555
        v = px[0] | px[1] << 8
        return ((v >> 10) & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31, (v & 31) * 255 // 31
    if fmt == 3:                                   # ARGB4444
        v = px[0] | px[1] << 8
        return ((v >> 8) & 15) * 17, ((v >> 4) & 15) * 17, (v & 15) * 17
    if fmt == 5:                                   # CLUT8 without the table: grey
        return px[0], px[0], px[0]
    return 255, 0, 255


def render(lay: Layer, read: Callable[[int, int], bytes]):
    """Return a Pillow image of the layer (Pillow is imported lazily)."""
    from PIL import Image
    bpp = BYTES_PER_PIXEL.get(lay.fmt)
    if bpp is None:
        raise ValueError(f"{lay.name}: {lay.format_name} is not supported")
    img = Image.new("RGB", (lay.width, lay.lines))
    pix = img.load()
    for y in range(lay.lines):
        row = read(lay.base + y * lay.line_offset, lay.width * bpp)
        for x in range(lay.width):
            pix[x, y] = _rgb(lay.fmt, row[x * bpp:(x + 1) * bpp])
    return img


CLUT_TABLES = {"GR0": 0xFCFF6000, "GR1": 0xFCFF6400, "GR2": 0xFCFF6800, "GR3": 0xFCFF6C00}
CLUT_BITS = {5: 8, 6: 4, 7: 1}


def read_order(rdswa: int) -> list[int]:
    """Which byte of each 8 bytes of memory comes first, second, ... on the screen (manual 35.1.2
    (11): the data is taken in 64-bit units; RDSWA bit 0 swaps bytes, bit 1 16-bit halves, bit 2
    32-bit halves). 7 = memory order; 0 = each 8 bytes backwards."""
    o = list(range(7, -1, -1))
    if rdswa & 1:
        o = [o[i ^ 1] for i in range(8)]
    if rdswa & 2:
        o = [o[i ^ 2] for i in range(8)]
    if rdswa & 4:
        o = [o[i ^ 4] for i in range(8)]
    return o


def _undefined(img, x0, y0, w, h):
    """What a layer shows whose frame buffer is not read: not defined by the manual; on the radio
    (2026-12-03) coloured vertical stripes over the picture below. Drawn as such, so that a wrong
    setting cannot be missed here."""
    pix = img.load()
    for x in range(w):
        k = (x * 2654435761) & 0xFFFFFFFF
        c = ((k >> 8) & 0xFF, (k >> 16) & 0xFF, (k >> 24) & 0xFF)
        for y in range(h):
            if 0 <= x0 + x < img.width and 0 <= y0 + y < img.height and (x + y) % 2 == 0:
                pix[x0 + x, y0 + y] = c
    return img


def overlay(base_img, get: Callable[[int, int], int], read: Callable[[int, int], bytes],
            upper: str = "GR3", lower: str = "GR2"):
    """Blend a CLUT layer (CLUT8/4/1) over the image of the layer below, as
    the VDC5 image synthesizer does (RZ/A1H manual 35.2: GRn_AB1 bits 1:0
    DISP_SEL 2 = this layer, 3 = blended with the lower layer by the CLUT
    entry's alpha; GRn_AB2 bits 26:16 vertical start, 10:0 height; GRn_AB3
    bits 26:16 horizontal start, 10:0 width; CLUT entries ARGB8888 at
    GRn_CLUT). The pixel order inside a byte (most significant bits =
    leftmost pixel) follows the manual's figure 35.4 (CLUT1: pixel 0 is the top bit).

    As strict as the controller (chapter 35; the first write to a radio showed stripes where this
    function had shown a clean picture): the frame buffer is read only with GRn_FLM_RD bit 0 and
    GRn_FLM1 FLM_SEL = 1; after FLM_LOOP + 1 lines (GRn_FLM5 bits 10:0) the read starts again at the
    first line; the bytes come in the order RDSWA gives (GRn_FLM6 bits 12:10); CLUT8/4 take their
    colours from the table the layer shows (Vdc5.shown_clut: two tables, switched by CLT_SEL), CLUT1
    from GRn_AB10 / GRn_AB11 (alpha, G, B, R). Returns a new image."""
    lay = layer(get, upper)
    r = LAYERS[upper]
    sel = get(r + 0x20, 4) & 3
    if sel < 2:
        return base_img
    if not lay.configured or lay.fmt not in CLUT_BITS:
        return base_img
    flm_rd, flm1 = get(r + 0x04, 4), get(r + 0x08, 4)
    loop = (get(r + 0x18, 4) & 0x7FF) + 1
    order = read_order(get(r + 0x1C, 4) >> 10 & 7)
    bits = CLUT_BITS[lay.fmt]
    ab2, ab3 = get(r + 0x24, 4), get(r + 0x28, 4)
    lab2, lab3 = get(LAYERS[lower] + 0x24, 4), get(LAYERS[lower] + 0x28, 4)
    y0 = ((ab2 >> 16) & 0x7FF) - ((lab2 >> 16) & 0x7FF)
    x0 = ((ab3 >> 16) & 0x7FF) - ((lab3 >> 16) & 0x7FF)
    h, w = min(ab2 & 0x7FF, lay.lines), min(ab3 & 0x7FF, lay.width)
    img = base_img.copy()
    if not flm_rd & 1 or (flm1 >> 8 & 3) != 1:
        return _undefined(img, x0, y0, w, h)
    vdc = getattr(getattr(get, "__self__", None), "vdc5", None)
    shown = vdc.shown_clut(upper) if vdc is not None and hasattr(vdc, "shown_clut") else None
    if bits == 1:
        agbr = [get(r + 0x44, 4), get(r + 0x48, 4)]
        clut = [(c & 0xFF000000) | (c & 0xFF) << 16 | (c >> 16 & 0xFF) << 8 | (c >> 8 & 0xFF) for c in agbr]
    elif shown is not None:
        clut = shown[:1 << bits]
    else:
        clut = [get(CLUT_TABLES[upper] + 4 * i, 4) for i in range(1 << bits)]
    pix = img.load()
    nbytes = ((w * bits + 7) // 8 + 7) & ~7
    for y in range(h):
        raw = read(lay.base + (y % loop) * lay.line_offset, nbytes)
        row = bytes(raw[(i & ~7) + order[i & 7]] for i in range(len(raw)))
        for x in range(w):
            bit = x * bits
            idx = (row[bit // 8] >> (8 - bits - bit % 8)) & ((1 << bits) - 1)
            c = clut[idx]
            a = (c >> 24) & 0xFF if sel == 3 else 255
            if not a or not (0 <= x0 + x < img.width and 0 <= y0 + y < img.height):
                continue
            src = ((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF)
            dst = pix[x0 + x, y0 + y]
            pix[x0 + x, y0 + y] = tuple((s * a + d * (255 - a)) // 255 for s, d in zip(src, dst))
    return img


def overlay_np(base_img, get: Callable[[int, int], int], read: Callable[[int, int], bytes],
               upper: str = "GR3", lower: str = "GR2"):
    """overlay() done with numpy: the same picture, pixel for pixel (tests/test_display.py), in a
    few milliseconds instead of a few hundred (overlay() blends each pixel in Python). For the
    window, which draws the screen ten times a second. A layer that is not told to read its frame
    buffer goes to overlay() (its stripes)."""
    import numpy as np
    from PIL import Image
    lay = layer(get, upper)
    r = LAYERS[upper]
    sel = get(r + 0x20, 4) & 3
    if sel < 2 or not lay.configured or lay.fmt not in CLUT_BITS:
        return base_img
    flm_rd, flm1 = get(r + 0x04, 4), get(r + 0x08, 4)
    if not flm_rd & 1 or (flm1 >> 8 & 3) != 1:
        return overlay(base_img, get, read, upper, lower)
    loop = (get(r + 0x18, 4) & 0x7FF) + 1
    order = read_order(get(r + 0x1C, 4) >> 10 & 7)
    bits = CLUT_BITS[lay.fmt]
    ab2, ab3 = get(r + 0x24, 4), get(r + 0x28, 4)
    lab2, lab3 = get(LAYERS[lower] + 0x24, 4), get(LAYERS[lower] + 0x28, 4)
    y0 = ((ab2 >> 16) & 0x7FF) - ((lab2 >> 16) & 0x7FF)
    x0 = ((ab3 >> 16) & 0x7FF) - ((lab3 >> 16) & 0x7FF)
    h, w = min(ab2 & 0x7FF, lay.lines), min(ab3 & 0x7FF, lay.width)
    vdc = getattr(getattr(get, "__self__", None), "vdc5", None)
    shown = vdc.shown_clut(upper) if vdc is not None and hasattr(vdc, "shown_clut") else None
    if bits == 1:
        agbr = [get(r + 0x44, 4), get(r + 0x48, 4)]
        clut = [(c & 0xFF000000) | (c & 0xFF) << 16 | (c >> 16 & 0xFF) << 8 | (c >> 8 & 0xFF) for c in agbr]
    elif shown is not None:
        clut = list(shown[:1 << bits])
    else:
        clut = [get(CLUT_TABLES[upper] + 4 * i, 4) for i in range(1 << bits)]
    img = np.array(base_img.convert("RGB"), dtype=np.uint8)
    H, W = img.shape[:2]
    ys, xs, ye, xe = max(0, y0), max(0, x0), min(H, y0 + h), min(W, x0 + w)
    if h <= 0 or w <= 0 or ye <= ys or xe <= xs:
        return base_img.copy()
    clut = np.array(clut, dtype=np.uint32)
    nbytes = ((w * bits + 7) // 8 + 7) & ~7
    i = np.arange(nbytes)
    perm = (i & ~7) + np.array(order)[i & 7]
    raw = np.stack([np.frombuffer(read(lay.base + (y % loop) * lay.line_offset, nbytes), np.uint8)[perm]
                    for y in range(h)])
    if bits == 8:
        ind = raw[:, :w]
    elif bits == 4:
        ind = np.stack([raw >> 4, raw & 15], axis=2).reshape(h, -1)[:, :w]
    else:
        ind = np.unpackbits(raw, axis=1)[:, :w]
    c = clut[ind][ys - y0:ye - y0, xs - x0:xe - x0]
    a = ((c >> 24) & 0xFF).astype(np.int32)[..., None] if sel == 3 else np.int32(255)
    src = np.stack([(c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF], axis=2).astype(np.int32)
    dst = img[ys:ye, xs:xe].astype(np.int32)
    img[ys:ye, xs:xe] = ((src * a + dst * (255 - a)) // 255).astype(np.uint8)
    return Image.fromarray(img, "RGB")
