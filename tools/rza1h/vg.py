"""Command lists of the R-GPVG graphics processor: parsing and path filling.

Everything here is inferred from the IC-705 firmware's GPU driver and from
captured lists; the R-GPVG registers are not
in the public RZ/A1H manual. Path segment numbers follow the public OpenVG
1.1 specification (MOVE_TO 2, LINE_TO 4, HLINE_TO 6, VLINE_TO 8, QUAD_TO 10,
CUBIC_TO 12; odd = relative). No CPU emulator is imported.

List words: 0x19NNRRRR writes NN + 1 registers from byte offset RRRR;
0x59NNRRRR writes NN; 0x58xxxxSS is a path segment SS followed by its float
operands; other words are single commands (0x1B000000 is followed by
operands such as 0x16, 0 that are read here as commands); a list ends with
0x01000000. The path matrix is at 0x3110-0x3128
(sx, shx, tx; shy, sy, ty). Surfaces are bottom-up: register 0x0010 holds
the address of the bottom row, 0x0014 a negative stride.
"""

from __future__ import annotations

import math
import struct
from typing import Callable

SEGMENT_OPERANDS = {0: 0, 2: 2, 4: 2, 6: 1, 8: 1, 10: 4, 12: 6, 14: 2, 16: 4,
                    18: 5, 20: 5, 22: 5, 24: 5}


def f32(w: int) -> float:
    return struct.unpack("<f", struct.pack("<I", w & 0xFFFFFFFF))[0]


def parse(words) -> list[tuple]:
    """('reg', offset, value) / ('seg', type, [floats]) / ('cmd', word)."""
    out: list[tuple] = []
    i = 0
    while i < len(words):
        w = words[i]
        op = w >> 24
        if op in (0x19, 0x59):
            n = ((w >> 16) & 0xFF) + (1 if op == 0x19 else 0)
            for k in range(n):
                if i + 1 + k < len(words):
                    out.append(("reg", (w & 0xFFFF) + 4 * k, words[i + 1 + k]))
            i += 1 + n
        elif op == 0x58:
            n = SEGMENT_OPERANDS.get(w & 0xFE, 0)
            out.append(("seg", w & 0xFF, [f32(x) for x in words[i + 1:i + 1 + n]]))
            i += 1 + n
        else:
            out.append(("cmd", w))
            i += 1
            if w == 0x01000000:            # zeros also occur as operands of 0x1B
                break
    return out


def contours(items) -> list[list[tuple[float, float]]]:
    """Flatten the path segments of a parsed list into closed polygons."""
    result: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    x = y = sx = sy = 0.0

    def curve(points, n=8):
        nonlocal x, y
        for k in range(1, n + 1):
            t = k / n
            if len(points) == 3:
                (ax, ay), (bx, by), (cx, cy) = points
                px = (1 - t) ** 2 * ax + 2 * (1 - t) * t * bx + t * t * cx
                py = (1 - t) ** 2 * ay + 2 * (1 - t) * t * by + t * t * cy
            else:
                (ax, ay), (bx, by), (cx, cy), (dx, dy) = points
                u = 1 - t
                px = u ** 3 * ax + 3 * u * u * t * bx + 3 * u * t * t * cx + t ** 3 * dx
                py = u ** 3 * ay + 3 * u * u * t * by + 3 * u * t * t * cy + t ** 3 * dy
            cur.append((px, py))
        x, y = cur[-1]

    for item in items:
        if item[0] != "seg":
            continue
        seg, v = item[1], item[2]
        typ, rel = seg & 0xFE, seg & 1
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if typ == 0:
            if cur:
                result.append(cur)
            cur, x, y = [], sx, sy
        elif typ == 2:
            if cur:
                result.append(cur)
            x, y = ox + v[0], oy + v[1]
            sx, sy, cur = x, y, [(x, y)]
        elif typ == 4:
            x, y = ox + v[0], oy + v[1]
            cur.append((x, y))
        elif typ == 6:
            x = ox + v[0]
            cur.append((x, y))
        elif typ == 8:
            y = oy + v[0]
            cur.append((x, y))
        elif typ == 10:
            curve([(x, y), (ox + v[0], oy + v[1]), (ox + v[2], oy + v[3])])
        elif typ == 12:
            curve([(x, y), (ox + v[0], oy + v[1]), (ox + v[2], oy + v[3]), (ox + v[4], oy + v[5])])
    if cur:
        result.append(cur)
    return [c for c in result if len(c) > 2]


def fill_spans(polys, width: int, height: int):
    """Even-odd scanline fill at pixel centres: yields (row, x0, x1)."""
    edges = []
    for poly in polys:
        for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
            if ay != by:
                edges.append((ax, ay, bx, by))
    if not edges:
        return
    lo = max(0, math.floor(min(min(e[1], e[3]) for e in edges)))
    hi = min(height - 1, math.ceil(max(max(e[1], e[3]) for e in edges)))
    for row in range(lo, hi + 1):
        yc = row + 0.5
        xs = sorted(ax + (yc - ay) * (bx - ax) / (by - ay)
                    for ax, ay, bx, by in edges if (ay <= yc) != (by <= yc))
        for a, b in zip(xs[0::2], xs[1::2]):
            x0, x1 = max(0, math.ceil(a - 0.5)), min(width - 1, math.floor(b - 0.5))
            if x0 <= x1:
                yield row, x0, x1


def paint_rgba(regs: dict[int, int]) -> tuple[float, float, float, float] | None:
    """The paint colour in registers 0x00F0-0x00FC as (r, g, b, a) in 0..1.
    The driver (0x2029EBBA) unpacks an OpenVG-style 0xRRGGBBAA word c into
    floats: 0x00F0 = A, 0x00F4 = R, 0x00F8 = G, 0x00FC = B (each byte / 255,
    not premultiplied). None when the registers were never written."""
    if not any(k in regs for k in (0x00F0, 0x00F4, 0x00F8, 0x00FC)):
        return None
    a, r, g, b = (min(1.0, max(0.0, f32(regs.get(k, 0)))) for k in (0x00F0, 0x00F4, 0x00F8, 0x00FC))
    return r, g, b, a


def rgb565(r: float, g: float, b: float) -> int:
    return (round(r * 31) << 11) | (round(g * 63) << 5) | round(b * 31)


def draw_paths(items, regs: dict[int, int], write: Callable[[int, bytes], None],
               colour: int = 0xFFFF, width: int = 480, height: int = 272,
               rgba: tuple | None = None, read: Callable[[int, int], bytes] | None = None) -> int:
    """Fill the paths of a parsed list into the destination surface
    (registers 0x0010 base / 0x0014 stride, RGB565) with `colour`, using the
    list's matrix. Returns the number of pixels written."""
    polys = contours(items)
    base, stride = regs.get(0x0010, 0), regs.get(0x0014, 0)
    if not polys or not base:
        return 0
    if stride >= 0x80000000:
        stride -= 1 << 32
    m = [f32(regs.get(0x3110 + 4 * k, 0)) for k in range(3)] + \
        [f32(regs.get(0x3120 + 4 * k, 0)) for k in range(3)]
    moved = [[(m[0] * x + m[1] * y + m[2], m[3] * x + m[4] * y + m[5]) for x, y in p] for p in polys]
    px = 0
    alpha = 1.0
    if rgba is not None:
        colour, alpha = rgb565(*rgba[:3]), rgba[3]
    if alpha <= 0:
        return 0
    word = struct.pack("<H", colour)
    sr, sg, sb = (colour >> 11) & 31, (colour >> 5) & 63, colour & 31
    for row, x0, x1 in fill_spans(moved, width, height):
        addr, n = base + row * stride + 2 * x0, x1 - x0 + 1
        if alpha >= 1 or read is None:
            write(addr, word * n)
        else:                                   # source-over with the paint's alpha
            old = struct.unpack(f"<{n}H", read(addr, 2 * n))
            out = []
            for d in old:
                dr, dg, db = (d >> 11) & 31, (d >> 5) & 63, d & 31
                out.append((round(sr * alpha + dr * (1 - alpha)) << 11)
                           | (round(sg * alpha + dg * (1 - alpha)) << 5)
                           | round(sb * alpha + db * (1 - alpha)))
            write(addr, struct.pack(f"<{n}H", *out))
        px += n
    return px


def _axis(t: float, s: float, n: int, limit: int) -> list[tuple[int, int]]:
    """(destination, source) index pairs along one axis for x' = t + s * x
    (nearest pixel: each destination pixel centre is mapped back)."""
    a, b = t, t + s * n
    lo, hi = max(0, math.floor(min(a, b))), min(limit - 1, math.ceil(max(a, b)))
    out = []
    for d in range(lo, hi + 1):
        k = math.floor((d + 0.5 - t) / s)
        if 0 <= k < n:
            out.append((d, k))
    return out


def _image_axes(regs: dict[int, int], w: int, h: int, width: int, height: int):
    """Column and row maps of an image list's matrix, or None for a shear or
    rotation (_image_pixels then). The UI uses sy = -1 and stretches 1-pixel images
    (sx up to ~70, sy -103 seen in the VFO/MEMORY menu)."""
    sx, shx, tx = (f32(regs.get(0x3110 + 4 * k, 0)) for k in range(3))
    shy, sy, ty = (f32(regs.get(0x3120 + 4 * k, 0)) for k in range(3))
    if shx or shy or not sx or not sy:
        return None
    return _axis(tx, sx, w, width), _axis(ty, sy, h, height)


def _image_pixels(regs: dict[int, int], w: int, h: int, width: int, height: int):
    """(destination x, y, source column, row) for every destination pixel whose centre the matrix maps
    back into the image (nearest pixel), for any matrix (rotation, shear). The GPS POSITION compass is
    drawn as a 91 x 91 image turned by quarter turns this way (matrix 0, -1, 100; -1, 0, 238 at 90 deg)."""
    sx, shx, tx = (f32(regs.get(0x3110 + 4 * k, 0)) for k in range(3))
    shy, sy, ty = (f32(regs.get(0x3120 + 4 * k, 0)) for k in range(3))
    det = sx * sy - shx * shy
    if not det or not w or not h:
        return []
    corners = [(sx * x + shx * y + tx, shy * x + sy * y + ty) for x in (0, w) for y in (0, h)]
    x0 = max(0, math.floor(min(c[0] for c in corners)))
    x1 = min(width - 1, math.ceil(max(c[0] for c in corners)))
    y0 = max(0, math.floor(min(c[1] for c in corners)))
    y1 = min(height - 1, math.ceil(max(c[1] for c in corners)))
    out = []
    for gy in range(y0, y1 + 1):
        for gx in range(x0, x1 + 1):
            dx, dy = gx + 0.5 - tx, gy + 0.5 - ty
            u = (sy * dx - shx * dy) / det
            v = (-shy * dx + sx * dy) / det
            col, row = math.floor(u), math.floor(v)
            if 0 <= col < w and 0 <= row < h:
                out.append((gx, gy, col, row))
    return out


def _pixel_list(regs, w, h, width, height):
    axes = _image_axes(regs, w, h, width, height)
    if axes is None:
        return _image_pixels(regs, w, h, width, height)
    cols, rws = axes
    return [(gx, gy, col, r) for gy, r in rws for gx, col in cols]


def _draw_rows(row_fn, axes, rows: list[bytes], base: int, dest_stride: int, read, write) -> int:
    """draw_image / draw_image_argb with the C row functions (tools/rza1h/c/rzabus.c): every destination row is
    read once, drawn by row_fn and written once if a pixel of it changed. The same pixels as the loops below."""
    import ctypes
    cols, rws = axes
    if not cols:
        return 0
    x0, x1, k = min(gx for gx, _ in cols), max(gx for gx, _ in cols), len(cols)
    gxs = (ctypes.c_int32 * k)(*[gx - x0 for gx, _ in cols])
    srcs = (ctypes.c_int32 * k)(*[col for _, col in cols])
    n, size = 0, 2 * (x1 - x0 + 1)
    for gy, r in rws:
        addr = base + gy * dest_stride + 2 * x0
        buf = ctypes.create_string_buffer(bytes(read(addr, size)), size)
        got = row_fn(buf, bytes(rows[r]), gxs, srcs, k)
        if got:
            write(addr, buf.raw)
            n += got
    return n


def draw_image(rows: list[bytes], regs: dict[int, int], base: int, dest_stride: int,
               write: Callable[[int, bytes], None], width: int = 480, height: int = 272,
               rgba: tuple | None = None, read: Callable[[int, int], bytes] | None = None, lib=None) -> int:
    """Draw an 8-bit (grey/alpha) image, given as rows in GPU order (row r =
    GPU y = r of its bottom-up surface), with the list's matrix (scale and
    translation; nearest pixel) into an RGB565 bottom-up surface. Zero pixels
    are transparent. Without `rgba` the pixel value is a grey level. With
    `rgba` (the paint colour) the pixel value is the coverage of that colour,
    blended over the destination (the boot logo: the ring of the "i" comes
    with a red paint, the letters with a grey one that fades in). Returns the
    number of pixels written. lib: the C library (rzabus.load), for whole rows at a time."""
    if dest_stride >= 0x80000000:
        dest_stride -= 1 << 32
    axes = _image_axes(regs, len(rows[0]) if rows else 0, len(rows), width, height) if lib and read and rgba is None else None
    if axes is not None:
        return _draw_rows(lib.rza_row_grey, axes, rows, base, dest_stride, read, write)
    pixels = _pixel_list(regs, len(rows[0]) if rows else 0, len(rows), width, height)
    n = 0
    if rgba is not None:
        pr, pg, pb, pa = rgba
        for gx, gy, col, r in pixels:
            v = rows[r][col]
            if v:
                addr = base + gy * dest_stride + 2 * gx
                k = pa * v / 255
                dr = dg = db = 0
                if k < 1 and read is not None:
                    d = struct.unpack("<H", read(addr, 2))[0]
                    dr, dg, db = (d >> 11) / 31, ((d >> 5) & 63) / 63, (d & 31) / 31
                write(addr, struct.pack("<H", rgb565(pr * k + dr * (1 - k), pg * k + dg * (1 - k),
                                                     pb * k + db * (1 - k))))
                n += 1
        return n
    for gx, gy, col, r in pixels:
        v = rows[r][col]
        if v:
            c = ((v >> 3) << 11) | ((v >> 2) << 5) | (v >> 3)
            write(base + gy * dest_stride + 2 * gx, struct.pack("<H", c))
            n += 1
    return n


def draw_image_argb(rows: list[bytes], regs: dict[int, int], base: int, dest_stride: int,
                    read: Callable[[int, int], bytes], write: Callable[[int, bytes], None],
                    width: int = 480, height: int = 272, lib=None) -> int:
    """Like draw_image, for 32-bit pixels (bytes B, G, R, A; format 0x41),
    alpha-blended over the RGB565 destination."""
    if dest_stride >= 0x80000000:
        dest_stride -= 1 << 32
    axes = _image_axes(regs, len(rows[0]) // 4 if rows else 0, len(rows), width, height) if lib else None
    if axes is not None:
        return _draw_rows(lib.rza_row_argb, axes, rows, base, dest_stride, read, write)
    pixels = _pixel_list(regs, len(rows[0]) // 4 if rows else 0, len(rows), width, height)
    n = 0
    for gx, gy, col, r in pixels:
        b, g, rr, a = rows[r][4 * col:4 * col + 4]
        if not a:
            continue
        addr = base + gy * dest_stride + 2 * gx
        if a < 255:
            d = struct.unpack("<H", read(addr, 2))[0]
            dr, dg, db = (d >> 11) << 3, ((d >> 5) & 63) << 2, (d & 31) << 3
            rr, g, b = ((rr * a + dr * (255 - a)) // 255, (g * a + dg * (255 - a)) // 255,
                        (b * a + db * (255 - a)) // 255)
        write(addr, struct.pack("<H", ((rr >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)))
        n += 1
    return n
