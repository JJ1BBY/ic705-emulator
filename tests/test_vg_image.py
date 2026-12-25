"""The GPU model's image drawing (tools/rza1h/vg.py, machine.Rgpvg): images turned by a quarter turn (the GPS
POSITION compass from 90 degrees: matrix 0, -1, tx; -1, 0, ty) are drawn, the plain case writes the same pixels
as before, and an image list is drawn by the following FIFO command 0xD8000000 into the destination the FIFO
set after the kick (0x0010 / 0x0014 / 0x0018), not into the last rectangle operation's surface."""
import random
import struct
import unittest

from tools.rza1h import vg
from tools.rza1h.machine import Bus

F = lambda x: struct.unpack("<I", struct.pack("<f", x))[0]


def matrix_regs(sx, shx, tx, shy, sy, ty):
    return {0x3110: F(sx), 0x3114: F(shx), 0x3118: F(tx), 0x3120: F(shy), 0x3124: F(sy), 0x3128: F(ty)}


class Surface:
    def __init__(self, w=16, h=16, base=0x1000):
        self.w, self.h, self.base = w, h, base
        self.mem = bytearray(w * h * 2)

    def write(self, addr, data):
        o = addr - self.base
        self.mem[o:o + len(data)] = data

    def px(self, x, y):
        o = (y * self.w + x) * 2
        return struct.unpack_from("<H", self.mem, o)[0]


class ImageMatrices(unittest.TestCase):
    rows = [bytes([10, 20, 30]), bytes([40, 50, 60])]       # 3 x 2, row r = GPU y r

    def lit(self, regs):
        s = Surface()
        vg.draw_image(self.rows, regs, s.base, 2 * s.w, s.write, s.w, s.h)
        return {(x, y): s.px(x, y) for y in range(s.h) for x in range(s.w) if s.px(x, y)}

    def test_plain_matrix_unchanged(self):
        got = self.lit(matrix_regs(1, 0, 2, 0, 1, 5))
        self.assertEqual(sorted(got), [(2, 5), (2, 6), (3, 5), (3, 6), (4, 5), (4, 6)])

    def test_quarter_turn(self):
        # x' = -y + 8, y' = -x + 9: source (col, row) lands at (8 - row - 1, 9 - col - 1)
        got = self.lit(matrix_regs(0, -1, 8, -1, 0, 9))
        v = lambda c: ((c >> 3) << 11) | ((c >> 2) << 5) | (c >> 3)
        want = {(8 - r - 1, 9 - c - 1): v(self.rows[r][c]) for r in range(2) for c in range(3)}
        self.assertEqual(got, want)

    def test_quarter_turns_turn_clockwise(self):
        # The GPS POSITION needle: the firmware keeps bitmaps for 0, 22.5, 45 and 67.5 degrees and adds
        # whole quarter turns with the matrix (90 deg: 0, -1, tx; -1, 0, ty; course 100 = the 0 bitmap + 1,
        # 135 = 45 + 1, 250 = 67.5 + 2). With the plain matrix (1, 0; 0, -1: images are bottom-up), k quarter
        # turns must give the plain drawing turned k * 90 deg clockwise on the screen (an asymmetric image).
        rows = [bytes([1, 2, 3, 4, 5]), bytes([6, 7, 8, 9, 10]), bytes([11, 12, 13, 14, 15]), bytes([16, 0, 0, 0, 17]),
                bytes([18, 19, 20, 21, 22])]                   # 5 x 5, row r = GPU y r
        n = 5

        def screen(regs):
            s = Surface()
            vg.draw_image(rows, regs, s.base, 2 * s.w, s.write, s.w, s.h)
            # screen rows top-down: GPU y = h - 1 - screen y; the image sits in x 3..7, GPU y 4..8
            return [[s.px(3 + x, 8 - y) for x in range(n)] for y in range(n)]

        def cw(a):                                             # turn a square grid 90 deg clockwise
            return [[a[n - 1 - c][r] for c in range(n)] for r in range(n)]

        plain = screen(matrix_regs(1, 0, 3, 0, -1, 9))         # x = u + 3, y = 9 - v
        mats = {1: (0, -1, 8, -1, 0, 9),                       # x = 8 - v, y = 9 - u
                2: (-1, 0, 8, 0, 1, 4),                        # x = 8 - u, y = v + 4
                3: (0, 1, 3, 1, 0, 4)}                         # x = v + 3, y = u + 4
        want = plain
        for k in (1, 2, 3):
            want = cw(want)
            self.assertEqual(screen(matrix_regs(*mats[k])), want, f"{k} quarter turns")

    def test_rotation_45_covers_the_image(self):
        import math
        c, s = math.cos(math.pi / 4), math.sin(math.pi / 4)
        self.assertGreaterEqual(len(self.lit(matrix_regs(c, -s, 8, s, c, 4))), 4)


class ImageDestination(unittest.TestCase):
    def test_image_goes_to_the_fifo_destination(self):
        b = Bus()
        mem = bytearray(0x10000)
        b.mem_read = lambda a, n: bytes(mem[a - 0x20000000:a - 0x20000000 + n])
        b.mem_write = lambda a, d: mem.__setitem__(slice(a - 0x20000000, a - 0x20000000 + len(d)), d)
        g = b.gpu
        SRC, LST, OLD, NEW = 0x20000100, 0x20000200, 0x20001000, 0x20004000
        mem[0x100:0x108] = bytes([255] * 8)                    # a 4 x 2 white 8-bit image
        g.image = (SRC, 4, 4, 2, 1)
        g.target = (OLD, 64)                                   # the last rectangle operation's surface
        m = matrix_regs(1, 0, 3, 0, 1, 2)
        words = [0x5901000B, 0, 0x19020000 | 0x3110, m[0x3110], m[0x3114], m[0x3118],
                 0x19020000 | 0x3120, m[0x3120], m[0x3124], m[0x3128], 0x1B000000, 0x01000000]
        mem[0x200:0x200 + 4 * len(words)] = struct.pack(f"<{len(words)}I", *words)
        b.write(0, g.BASE + 0x2070, 4, LST)
        b.write(0, g.BASE + 0x2000, 4, 7)                      # kick: nothing drawn yet
        for w in (0xA0020010, NEW, 64, 3, 0xD8000000):         # destination after the kick, then draw
            b.write(0, g.BASE + g.FIFO, 4, w)
        new = mem[NEW - 0x20000000:NEW - 0x20000000 + 64 * 8]
        old = mem[OLD - 0x20000000:OLD - 0x20000000 + 64 * 8]
        self.assertTrue(any(new), "drawn into the FIFO destination")
        self.assertFalse(any(old), "not into the last rectangle operation's surface")
        self.assertEqual(struct.unpack_from("<H", new, 2 * 64 + 2 * 3)[0], 0xFFFF)   # (3, 2)


class ImagePaint(unittest.TestCase):
    """The boot logo: an 8-bit image is the coverage of the paint colour when the pixel pipeline's
    program starts with 0xD00201D2 (the red ring of the "i"); otherwise grey levels as they are."""

    def draw(self, program, paint):
        b = Bus()
        mem = bytearray(0x10000)
        b.mem_read = lambda a, n: bytes(mem[a - 0x20000000:a - 0x20000000 + n])
        b.mem_write = lambda a, d: mem.__setitem__(slice(a - 0x20000000, a - 0x20000000 + len(d)), d)
        g = b.gpu
        SRC, LST, DST = 0x20000100, 0x20000200, 0x20004000
        mem[0x100:0x104] = bytes([255, 128, 0, 255])           # a 4 x 1 image: full, half, none, full
        g.image = (SRC, 4, 4, 1, 1)
        g.target = (DST, 64)
        m = matrix_regs(1, 0, 3, 0, 1, 2)
        words = [0x5901000B, 0, 0x19020000 | 0x3110, m[0x3110], m[0x3114], m[0x3118],
                 0x19020000 | 0x3120, m[0x3120], m[0x3124], m[0x3128], 0x1B000000, 0x01000000]
        mem[0x200:0x200 + 4 * len(words)] = struct.pack(f"<{len(words)}I", *words)
        b.write(0, g.BASE + 0x2070, 4, LST)
        b.write(0, g.BASE + 0x2000, 4, 7)
        fifo = [0xA0020010, DST, 64, 3]
        if paint:
            fifo += [0xA00300F0, F(1.0)] + [F(c) for c in paint]
        fifo += [0xA0008000, program, 0xD8000000]
        for w in fifo:
            b.write(0, g.BASE + g.FIFO, 4, w)
        o = DST - 0x20000000 + 2 * 64 + 2 * 3                  # row 2, from x = 3
        return struct.unpack_from("<4H", mem, o)

    def test_red_paint(self):
        px = self.draw(0xD00201D2, (1.0, 0.0, 0.0))
        self.assertEqual(px[0], 0xF800)                        # full coverage: the paint
        self.assertEqual(px[1], 0x8000)                        # half coverage over black: 16/31 red
        self.assertEqual(px[2], 0)                             # no coverage: untouched
        self.assertEqual(px[3], 0xF800)

    def test_black_paint_draws_black(self):
        self.assertEqual(self.draw(0xD00201D2, (0.0, 0.0, 0.0)), (0, 0, 0, 0))

    def test_without_the_paint_step_grey_levels(self):
        px = self.draw(0x61000092, (1.0, 0.0, 0.0))            # a paint left over from another image
        self.assertEqual(px[0], 0xFFFF)
        self.assertEqual(px[1], (16 << 11) | (32 << 5) | 16)


class PathDestination(unittest.TestCase):
    """Paths, like images, are drawn by 0xD8000000 into the surface the FIFO's destination registers
    name at that moment (OpenVG 1.1: drawing goes to the surface current when it is drawn), not into
    the last rectangle operation's surface. Scenario: a module picks its work surface without clearing
    it, draws a button face (image) and text (path) there, then copies the work surface to the display.
    Drawn into the last copy's destination, the text was wiped by that copy."""

    def test_work_surface_drawn_then_copied(self):
        b = Bus()
        mem = bytearray(0x10000)
        b.mem_read = lambda a, n: bytes(mem[a - 0x20000000:a - 0x20000000 + n])
        b.mem_write = lambda a, d: mem.__setitem__(slice(a - 0x20000000, a - 0x20000000 + len(d)), d)
        g = b.gpu
        SRC, IMG, PATH, DISP, WORK = 0x20000100, 0x20000200, 0x20000400, 0x20004000, 0x20008000
        W, H = 32, 16                                          # both surfaces 32 x 16, stride 64

        def fifo(*words):
            for w in words:
                b.write(0, g.BASE + g.FIFO, 4, w)

        def kick(addr):
            b.write(0, g.BASE + 0x2070, 4, addr)
            b.write(0, g.BASE + 0x2000, 4, 7)

        def copy_work_to_display():
            fifo(0xA0020010, DISP, 64, 3,                      # destination: the display
                 0xA0000110, 1, 0xA0020200, WORK, 64, 3,       # copy from the work surface, RGB565
                 0xA0010814, (W - 1) << 16 | (H - 1), 0, 0xDA000000)

        copy_work_to_display()                                 # an earlier copy: DISP is the last rect target
        self.assertEqual(g.target, (DISP, 64))
        fifo(0xA0020010, WORK, 64, 3)                          # the module's work surface, not cleared
        # button face: a 4 x 2 white 8-bit image at (3, 2)
        mem[0x100:0x108] = bytes([255] * 8)
        g.image = (SRC, 4, 4, 2, 1)
        m = matrix_regs(1, 0, 3, 0, 1, 2)
        words = [0x5901000B, 0, 0x19020000 | 0x3110, m[0x3110], m[0x3114], m[0x3118],
                 0x19020000 | 0x3120, m[0x3120], m[0x3124], m[0x3128], 0x1B000000, 0x01000000]
        mem[0x200:0x200 + 4 * len(words)] = struct.pack(f"<{len(words)}I", *words)
        kick(IMG)
        fifo(0xA0020010, WORK, 64, 3, 0xD8000000)
        # text: a red rectangle path (12, 4)-(20, 10), identity matrix
        m = matrix_regs(1, 0, 0, 0, 1, 0)
        words = [0x19020000 | 0x3110, m[0x3110], m[0x3114], m[0x3118],
                 0x19020000 | 0x3120, m[0x3120], m[0x3124], m[0x3128],
                 0x58000002, F(12), F(4), 0x58000004, F(20), F(4), 0x58000004, F(20), F(10),
                 0x58000004, F(12), F(10), 0x58000000, 0x01000000]
        mem[0x400:0x400 + 4 * len(words)] = struct.pack(f"<{len(words)}I", *words)
        kick(PATH)
        fifo(0xA00300F0, F(1), F(1), F(0), F(0),               # paint A, R, G, B: opaque red
             0xA0020010, WORK, 64, 3, 0xD8000000)
        copy_work_to_display()

        def px(base, x, y):
            return struct.unpack_from("<H", mem, base - 0x20000000 + 64 * y + 2 * x)[0]
        self.assertEqual(px(WORK, 15, 6), 0xF800, "text drawn into the work surface")
        self.assertEqual(px(DISP, 15, 6), 0xF800, "text still there after the copy to the display")
        self.assertEqual(px(DISP, 3, 2), 0xFFFF, "button face copied too")

    def test_without_a_fifo_destination_the_rect_surface(self):
        # no RGB565 destination in the FIFO: the surface of the last rectangle operation, as before
        b = Bus()
        mem = bytearray(0x10000)
        b.mem_read = lambda a, n: bytes(mem[a - 0x20000000:a - 0x20000000 + n])
        b.mem_write = lambda a, d: mem.__setitem__(slice(a - 0x20000000, a - 0x20000000 + len(d)), d)
        g = b.gpu
        OLD = 0x20004000
        g.target = (OLD, 64)
        m = matrix_regs(1, 0, 0, 0, 1, 0)
        words = [0x19020000 | 0x3110, m[0x3110], m[0x3114], m[0x3118],
                 0x19020000 | 0x3120, m[0x3120], m[0x3124], m[0x3128],
                 0x58000002, F(2), F(2), 0x58000004, F(6), F(2), 0x58000004, F(6), F(5),
                 0x58000004, F(2), F(5), 0x58000000, 0x01000000]
        mem[0x400:0x400 + 4 * len(words)] = struct.pack(f"<{len(words)}I", *words)
        b.write(0, g.BASE + 0x2070, 4, 0x20000400)
        b.write(0, g.BASE + 0x2000, 4, 7)
        b.write(0, g.BASE + g.FIFO, 4, 0xD8000000)
        self.assertEqual(struct.unpack_from("<H", mem, OLD - 0x20000000 + 64 * 3 + 2 * 3)[0], 0xFFFF)


def c_library():
    from tools.rza1h import rzabus
    try:
        return rzabus.load()
    except (OSError, AttributeError):
        return None


@unittest.skipUnless(c_library(), "rzabus.dll is not built (.venv/Scripts/python -m tools.rza1h.rzabus)")
class RowsInC(unittest.TestCase):
    """Whole rows in C (rza_row_argb, rza_row_grey) draw the same pixels as the Python loops."""

    def test_same_pixels(self):
        rng, lib, drawn = random.Random(1), c_library(), 0
        for case in range(300):
            w, h, bpp = rng.randrange(1, 20), rng.randrange(1, 12), rng.choice((1, 4))
            alpha = rng.choice(((0, 255), range(256)))
            rows = [b"".join(bytes([rng.randrange(256) for _ in range(bpp - 1)] + [rng.choice(alpha)]) for _ in range(w))
                    for _ in range(h)]
            regs = matrix_regs(rng.choice((1, 1, -1, 3.5, 40)), 0, rng.uniform(-6, 34),
                               0, rng.choice((1, -1, -1, 2.25, -103)), rng.uniform(-6, 30))
            surfaces = []
            first = rng.randbytes(32 * 24 * 2)
            up = rng.randrange(2)                            # bottom up: the rows go down in memory
            for use in (None, lib):
                s = Surface(32, 24)
                s.mem[:] = first
                read = lambda a, n, s=s: bytes(s.mem[a - s.base:a - s.base + n])
                base, stride = (s.base + 23 * 64, (-64) & 0xFFFFFFFF) if up else (s.base, 64)
                if bpp == 4:
                    n = vg.draw_image_argb(rows, regs, base, stride, read, s.write, 32, 24, lib=use)
                else:
                    n = vg.draw_image(rows, regs, base, stride, s.write, 32, 24, read=read, lib=use)
                surfaces.append((n, s.mem))
            self.assertEqual(surfaces[0], surfaces[1], f"case {case}")
            drawn += surfaces[0][0]
        self.assertGreater(drawn, 5000)


if __name__ == "__main__":
    unittest.main()
