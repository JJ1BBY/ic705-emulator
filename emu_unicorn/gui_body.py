# SPDX-License-Identifier: GPL-2.0-only
"""The radio's body round the emulator window's screen, drawn from a data file.

One drawing program for every radio: what differs (the body's size and colour, where the screen, keys,
knobs, lamps, jacks and slots are, and their names) is in emu_unicorn/gui_panels/<radio>.toml, in
millimetres. Everything is drawn here with plain shapes and a font of the PC's own; no picture, logo or
font of Icom's is used or needed.

    body = Body(Panel.load("ic7300"), scale=1.5)      # scale: window pixels per pixel of the radio's screen
    body.image                                        # the whole front, keys at rest (PIL, RGB)
    body.keys["MENU"].pressed                         # the same key held down, to lay over it
    body.hit(x, y)                                    # ("key", id), ("knob", id) or None

The front is drawn once per radio and size. What moves (a key held down, a knob's mark, a lamp) is a
small picture of its own, so the window redraws only that.

    python -m emu_unicorn.gui_body ic705 out.png [--scale 1.5] [--screen shot.png]      # a still picture
"""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

PANELS = Path(__file__).with_name("gui_panels")
LCD = (480, 272)                   # the radio's screen in its own pixels
SS = 3                             # drawn this many times larger, then reduced: smooth edges
# fonts of the PC, the first one found; nothing is shipped
FONTS = ("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf",
         "Arial Bold.ttf", "Helvetica.ttc")
WHITE, DIM = (232, 234, 238), (176, 180, 188)
LAMP_OFF = (58, 60, 64)

# what a data file may and must hold: table -> (needed, allowed besides)
FIELDS = {"plates": ({"box", "radius", "shade"}, set()),
          "decor": ({"kind", "box"}, set()),
          "texts": ({"text", "at", "size"}, {"tag"}),
          "lamps": ({"id", "box"}, set()),
          "keys": ({"id", "label", "shape", "box"}, {"sub", "lamp"}),
          "knobs": ({"id", "at", "r", "style"}, {"inner", "inner_r"})}
TABLES = {"radio": {"id", "name"}, "body": {"size", "radius_top", "radius_bottom", "colour"}, "screen": {"at", "size"},
          "window": {"files", "card_folder", "long_press", "drawn_only", "images", "outside"}}
MAY = {"window": {"opening_pictures", "quiet_boot", "off_ends_in_reset"}}
CHOICES = {"shade": {"raised", "bezel", "well"}, "kind": {"jack", "mic", "sd", "slot", "lever"},
           "shape": {"rect", "pill", "round"}, "style": {"plain", "ring", "dial"}}


class PanelError(ValueError):
    """A panel's data file is missing, or something in it is missing or not understood."""


@dataclass
class Panel:
    id: str
    name: str
    data: dict

    @classmethod
    def load(cls, radio: str) -> "Panel":
        path = PANELS / f"{radio}.toml"
        if not path.is_file():
            raise PanelError(f"no panel for {radio!r}: {path} is missing")
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise PanelError(f"{path.name}: {e}") from None
        check(data, path.name)
        if data["radio"]["id"] != radio:
            raise PanelError(f"{path.name}: [radio] id is {data['radio']['id']!r}")
        return cls(radio, data["radio"]["name"], data)

    @property
    def controls(self) -> set[str]:
        """Every key and knob (a dual knob's inner one too)."""
        return {k["id"] for k in self.data["keys"]} | self.dials

    @property
    def dials(self) -> set[str]:
        ks = self.data["knobs"]
        return {k["id"] for k in ks} | {k["inner"] for k in ks if "inner" in k}


def check(data: dict, where: str) -> None:
    """Stop on anything missing, unknown or outside the body: a panel is never drawn with a guess."""
    if set(data) != set(FIELDS) | set(TABLES):
        raise PanelError(f"{where}: tables {sorted(set(data) ^ (set(FIELDS) | set(TABLES)))} missing or unknown")
    for t, need in TABLES.items():
        wrong = (set(data[t]) ^ need) - MAY.get(t, set())
        if wrong:
            raise PanelError(f"{where}: [{t}] {sorted(wrong)} missing or unknown")
    bw, bh = data["body"]["size"]
    seen: set[str] = set()
    for t, (need, more) in FIELDS.items():
        for part in data[t]:
            name = f"{where}: {t} {part.get('id', part.get('text', part.get('kind', '')))!r}"
            keys = set(part)
            if need - keys or keys - need - more:
                raise PanelError(f"{name}: {sorted((need - keys) | (keys - need - more))} missing or unknown")
            for k, allowed in CHOICES.items():
                if k in part and part[k] not in allowed:
                    raise PanelError(f"{name}: {k} {part[k]!r} is not one of {sorted(allowed)}")
            if ("inner" in part) != ("inner_r" in part):
                raise PanelError(f"{name}: inner and inner_r go together")
            x, y, w, h = part["box"] if "box" in part else (*part["at"], 0, 0)
            r = part.get("r", 0)
            if min(x - w / 2 - r, y - h / 2 - r) < 0 or x + w / 2 + r > bw or y + h / 2 + r > bh:
                raise PanelError(f"{name}: outside the body")
            for i in ((part["id"],) if t in ("keys", "knobs") else ()) + ((part["inner"],) if "inner" in part else ()):
                if i in seen:
                    raise PanelError(f"{name}: two controls are called {i!r}")
                seen.add(i)


@dataclass
class Sprite:
    """A small picture and where its top left corner goes on the body."""
    image: Image.Image
    x: int
    y: int


@dataclass
class Key:
    id: str
    box: tuple[float, float, float, float]             # left, top, right, bottom in window pixels
    round: bool
    pressed: Sprite


@dataclass
class Knob:
    id: str
    x: float
    y: float
    r: float
    mark: Image.Image                                  # the part that goes round, RGBA
    mark_at: float                                     # its distance from the centre

    def mark_xy(self, angle: float) -> tuple[float, float]:
        """The mark's centre; angle in degrees, clockwise from the right."""
        a = math.radians(angle)
        return self.x + self.mark_at * math.cos(a), self.y + self.mark_at * math.sin(a)


@dataclass
class Lamp:
    id: str
    x: int
    y: int
    w: int
    h: int
    _made: dict = field(default_factory=dict)

    def image(self, colour: str | None) -> Image.Image:
        """The lamp lit in a colour, or dark (None)."""
        if colour not in self._made:
            self._made[colour] = _lamp(self.w, self.h, colour)
        return self._made[colour]


def _rgb(c: str) -> tuple[int, int, int]:
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _mix(c, d, t: float) -> tuple[int, int, int]:
    return tuple(round(a + (b - a) * t) for a, b in zip(c, d))


def light(c, t: float):
    """Lighter (t > 0) or darker (t < 0)."""
    return _mix(c, (255, 255, 255) if t > 0 else (0, 0, 0), abs(t))


def _lamp(w: int, h: int, colour: str | None) -> Image.Image:
    im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = LAMP_OFF if colour is None else _rgb(colour)
    r = min(w, h) * SS / 2.6
    d.rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), r, fill=(12, 12, 13, 255))
    d.rounded_rectangle((SS, SS, w * SS - 1 - SS, h * SS - 1 - SS), r, fill=c + (255,))
    if colour is not None:
        d.rounded_rectangle((w * SS * .2, h * SS * .24, w * SS * .8, h * SS * .5), r / 2, fill=light(c, .45) + (255,))
    return im.resize((w, h), Image.LANCZOS)


class Body:
    def __init__(self, panel: Panel, scale: float):
        self.panel, self.scale = panel, scale
        d = panel.data
        self.ppm = LCD[0] * scale / d["screen"]["size"][0]          # window pixels per mm
        self.size = tuple(math.ceil(v * self.ppm) for v in d["body"]["size"])
        sw, sh = round(LCD[0] * scale), round(LCD[1] * scale)
        cx, cy = (v * self.ppm for v in d["screen"]["at"])
        self.screen = (round(cx - sw / 2), round(cy - sh / 2), sw, sh)      # left, top, width, height
        self.colour = _rgb(d["body"]["colour"])
        self.u = self.ppm * SS                                     # drawing pixels per mm
        self._fonts: dict = {}
        self.keys: dict[str, Key] = {}
        self.knobs: dict[str, Knob] = {}
        self.lamps: dict[str, Lamp] = {}
        self._draw()

    # -- where a click lands ------------------------------------------------------
    def hit(self, x: float, y: float) -> tuple[str, str] | None:
        """The control under a point; a dual knob's inner one before its ring."""
        for k in sorted(self.knobs.values(), key=lambda k: k.r):
            if (x - k.x) ** 2 + (y - k.y) ** 2 <= k.r ** 2:
                return "knob", k.id
        for k in self.keys.values():
            x0, y0, x1, y1 = k.box
            if x0 <= x <= x1 and y0 <= y <= y1:
                if not k.round or math.hypot(x - (x0 + x1) / 2, y - (y0 + y1) / 2) <= (x1 - x0) / 2:
                    return "key", k.id
        return None

    # -- drawing ------------------------------------------------------------------
    def _font(self, mm: float) -> ImageFont.FreeTypeFont:
        px = max(6, round(mm * self.u))
        if px not in self._fonts:
            for name in FONTS:
                try:
                    self._fonts[px] = ImageFont.truetype(name, px)
                    break
                except OSError:
                    continue
            else:
                raise PanelError(f"no font found on this PC (looked for {', '.join(FONTS)})")
        return self._fonts[px]

    def _box(self, b) -> tuple[float, float, float, float]:
        x, y, w, h = (v * self.u for v in b)
        return x - w / 2, y - h / 2, x + w / 2, y + h / 2

    def _fill(self, im: Image.Image, box, radius: float, top, bottom, corners=None) -> None:
        """A rounded rectangle shaded from top to bottom."""
        x0, y0, x1, y1 = (round(v) for v in box)
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        mask = Image.new("L", (w, h), 0)
        md = ImageDraw.Draw(mask)
        if corners is None:
            md.rounded_rectangle((0, 0, w - 1, h - 1), radius, fill=255)
        else:
            rt, rb = corners
            md.rounded_rectangle((0, 0, w - 1, h // 2 + rt), rt, fill=255, corners=(True, True, False, False))
            md.rounded_rectangle((0, h // 2, w - 1, h - 1), rb, fill=255, corners=(False, False, True, True))
        shade = Image.new("RGB", (1, 64))
        for i in range(64):
            shade.putpixel((0, i), _mix(top, bottom, i / 63))
        im.paste(shade.resize((w, h), Image.BILINEAR), (x0, y0), mask)

    def _shadow(self, im: Image.Image, box, radius: float, spread: float, dark: float, oval=False) -> None:
        """A soft shadow under a part."""
        x0, y0, x1, y1 = (round(v) for v in box)
        m = math.ceil(spread * 3)
        mask = Image.new("L", (x1 - x0 + 2 * m, y1 - y0 + 2 * m), 0)
        d = ImageDraw.Draw(mask)
        b = (m, m, m + x1 - x0, m + y1 - y0)
        d.ellipse(b, fill=round(255 * dark)) if oval else d.rounded_rectangle(b, radius, fill=round(255 * dark))
        im.paste((0, 0, 0), (x0 - m, y0 - m + round(spread * .6)), mask.filter(ImageFilter.GaussianBlur(spread)))

    def _disc(self, im: Image.Image, x, y, r, top, bottom) -> None:
        self._fill(im, (x - r, y - r, x + r, y + r), r, top, bottom)

    def _text(self, d: ImageDraw.ImageDraw, x, y, text, mm, fill, width=None) -> None:
        """Text centred on a point, made smaller when it is wider than `width`."""
        f = self._font(mm)
        lines = text.split("\n")
        if width is not None:
            w = max(d.textlength(t, font=f) for t in lines)
            if w > width:
                mm *= width / w
                f = self._font(mm)
        step = mm * self.u * 1.02
        for i, t in enumerate(lines):
            d.text((x, y + (i - (len(lines) - 1) / 2) * step), t, font=f, fill=fill, anchor="mm")

    def _tag(self, d: ImageDraw.ImageDraw, x, y, text, mm, width=None) -> None:
        """A name on a light plate (what a long press does)."""
        f = self._font(mm)
        w = d.textlength(text, font=f) + mm * self.u * .7
        if width is not None and w > width:
            mm *= width / w
            f = self._font(mm)
            w = width
        h = mm * self.u * 1.12
        d.rounded_rectangle((x - w / 2, y - h / 2, x + w / 2, y + h / 2), h * .22, fill=DIM)
        d.text((x, y), text, font=f, fill=(24, 25, 27), anchor="mm")

    def _key(self, im: Image.Image, k: dict, down: bool) -> None:
        x0, y0, x1, y1 = self._box(k["box"])
        w, h = x1 - x0, y1 - y0
        r = {"rect": self.u * .9, "pill": min(w, h) * .42, "round": min(w, h) / 2}[k["shape"]]
        edge = self.u * .22
        base = light(self.colour, .10)
        self._fill(im, (x0, y0, x1, y1), r, (10, 10, 11), (26, 27, 29))
        top, bottom = (light(base, -.30), light(base, -.12)) if down else (light(base, .13), light(base, -.10))
        self._fill(im, (x0 + edge, y0 + edge, x1 - edge, y1 - edge), r - edge, light(top, .16), light(bottom, -.25))
        self._fill(im, (x0 + 2 * edge, y0 + 2 * edge, x1 - 2 * edge, y1 - 2 * edge), r - 2 * edge, top, bottom)
        d = ImageDraw.Draw(im)
        cx, cy, room = (x0 + x1) / 2, (y0 + y1) / 2, w - 5 * edge
        ink = WHITE
        if k["label"] in ("▲", "▼"):
            s, up = h * .17, 1 if k["label"] == "▲" else -1
            d.polygon([(cx - 1.25 * s, cy + up * s), (cx + 1.25 * s, cy + up * s), (cx, cy - up * s)], fill=ink)
            return
        mm = 2.0
        if k.get("lamp"):
            cy += h * .13
        if "sub" not in k:
            self._text(d, cx, cy, k["label"], mm if "\n" not in k["label"] else 1.75, ink, room)
        elif h / w > .54:                              # a short key: the second name below
            self._text(d, cx, cy - h * .17, k["label"], 1.75, ink, room * .9)
            self._tag(d, cx, cy + h * .20, k["sub"], 1.45, room * .8)
        else:                                          # beside it
            f, g = self._font(1.85), self._font(1.45)
            a = d.textlength(k["label"], font=f)
            b = d.textlength(k["sub"], font=g) + 1.45 * self.u * .7
            gap = self.u * .35
            t = min(1.0, room / (a + gap + b))
            left = cx - (a + gap + b) * t / 2
            self._text(d, left + a * t / 2, cy, k["label"], 1.85 * t, ink)
            self._tag(d, left + (a + gap + b / 2) * t, cy, k["sub"], 1.45 * t)

    def _knob(self, im: Image.Image, x, y, r, style: str, inner_r) -> None:
        u, c = self.u, light(self.colour, -.35)
        self._shadow(im, (x - r, y - r, x + r, y + r), r, u * .9, .75, oval=True)
        self._disc(im, x, y, r, (62, 64, 68), (14, 14, 15))
        d = ImageDraw.Draw(im)
        teeth = round(2 * math.pi * r / (u * .62))
        rim = u * (1.5 if style == "dial" else 1.1)
        for i in range(teeth):                                     # the milled edge
            a = 2 * math.pi * i / teeth
            lit = .5 - .5 * math.sin(a)
            p, q = (r - u * .15), (r - rim)
            d.line((x + p * math.cos(a), y + p * math.sin(a), x + q * math.cos(a), y + q * math.sin(a)),
                   fill=_mix((20, 21, 22), (112, 115, 120), lit), width=max(1, round(u * .2)))
        f = r - rim
        self._disc(im, x, y, f, light(c, .20), light(c, -.15))
        self._disc(im, x, y, f - u * .25, light(c, .09), light(c, .02))
        if style == "dial":
            self._disc(im, x, y, f - u * 1.6, light(c, .02), light(c, .12))
            self._disc(im, x, y, f - u * 1.9, light(c, .11), light(c, .05))
        if inner_r is not None:
            self._knob(im, x, y, inner_r, "plain", None)

    def _mark(self, r: float, style: str) -> tuple[Image.Image, float]:
        """The part of a knob that goes round: the main dial's finger hole, or a white dot."""
        c = light(self.colour, -.35)
        mr = r * .27 if style == "dial" else max(self.u * .38, r * .055)
        n = math.ceil(mr) + SS
        im = Image.new("RGBA", (2 * n, 2 * n), (0, 0, 0, 0))
        if style == "dial":
            rgb = Image.new("RGB", im.size, c)
            self._disc(rgb, n, n, mr, light(c, -.55), light(c, .30))
            self._disc(rgb, n, n, mr - self.u * .3, light(c, -.35), light(c, .10))
            mask = Image.new("L", im.size, 0)
            ImageDraw.Draw(mask).ellipse((n - mr, n - mr, n + mr, n + mr), fill=255)
            im.paste(rgb, (0, 0), mask)
        else:
            ImageDraw.Draw(im).ellipse((n - mr, n - mr, n + mr, n + mr), fill=WHITE + (255,))
        size = max(2, round(2 * n / SS))
        return im.resize((size, size), Image.LANCZOS), mr

    def _decor(self, im: Image.Image, p: dict) -> None:
        b = self._box(p["box"])
        x, y, w, h = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[2] - b[0], b[3] - b[1]
        u, kind = self.u, p["kind"]
        if kind == "jack":
            self._disc(im, x, y, w / 2, light(self.colour, -.5), light(self.colour, .18))
            self._disc(im, x, y, w * .36, (120, 122, 126), (52, 54, 57))
            self._disc(im, x, y, w * .22, (6, 6, 7), (16, 16, 18))
        elif kind == "mic":                                        # an 8-pin round connector
            self._disc(im, x, y, w / 2, light(self.colour, -.45), light(self.colour, .14))
            self._disc(im, x, y, w * .40, (134, 137, 142), (60, 62, 66))
            self._disc(im, x, y, w * .33, (12, 12, 13), (26, 27, 29))
            for i in range(8):
                a = math.radians(-90 + i * 360 / 7)
                px, py = (x, y) if i == 7 else (x + w * .21 * math.cos(a), y + w * .21 * math.sin(a))
                self._disc(im, px, py, w * .045, (196, 180, 130), (120, 108, 74))
        elif kind == "sd":
            self._fill(im, b, u * .8, light(self.colour, -.45), light(self.colour, .12))
            self._fill(im, (b[0] + u * .5, y - u * .55, b[2] - u * .5, y + u * .55), u * .3, (2, 2, 2), (12, 12, 13))
        elif kind == "slot":                                       # the loudspeaker's openings
            self._fill(im, b, h / 2, (4, 4, 5), (20, 21, 23))
            self._fill(im, (b[0] + u * .3, b[3] - u * .35, b[2] - u * .3, b[3]), u * .15, light(self.colour, .10),
                       light(self.colour, .16))
        else:                                                      # the dial's tension lever
            self._fill(im, b, u * .6, light(self.colour, .22), light(self.colour, -.25))

    def _draw(self) -> None:
        d, u, c = self.panel.data, self.u, self.colour
        W, H = (v * SS for v in self.size)
        im = Image.new("RGB", (W, H), (32, 32, 32))                # the window's own colour round the corners
        rt, rb = (d["body"][k] * u for k in ("radius_top", "radius_bottom"))
        self._fill(im, (0, 0, W, H), 0, light(c, .30), light(c, -.55), corners=(rt, rb))
        e = u * .55
        self._fill(im, (e, e, W - e, H - e), 0, light(c, .10), light(c, -.22), corners=(rt - e, rb - e))
        for p in d["plates"]:
            b, r = self._box(p["box"]), p["radius"] * u
            i = u * .3
            t, m, n = {"raised": (light(c, .24), light(c, .02), light(c, -.18)),
                       "bezel": (light(c, -.60), (14, 14, 15), (9, 9, 10)),
                       "well": (light(c, -.55), light(c, -.38), light(c, -.28))}[p["shade"]]
            self._fill(im, b, r, t, light(c, -.45) if p["shade"] == "raised" else light(c, .16))
            self._fill(im, (b[0] + i, b[1] + i, b[2] - i, b[3] - i), max(1, r - i), m, n)
        for p in d["decor"]:
            self._decor(im, p)
        draw = ImageDraw.Draw(im)
        for p in d["texts"]:
            x, y = (v * u for v in p["at"])
            self._tag(draw, x, y, p["text"], p["size"]) if p.get("tag") else self._text(draw, x, y, p["text"], p["size"], WHITE)
        for k in d["knobs"]:
            x, y, r = k["at"][0] * u, k["at"][1] * u, k["r"] * u
            inner = k["inner_r"] * u if "inner" in k else None
            self._knob(im, x, y, r, k["style"], inner)
            for i, kr, at in ((k["id"], r, (r + inner) / 2 if inner else None), (k.get("inner"), inner, None)):
                if i is None:
                    continue
                mark, mr = self._mark(kr, k["style"] if inner is None else "plain")
                if at is None:
                    at = kr * (.52 if k["style"] == "dial" else .62)
                self.knobs[i] = Knob(i, x / SS, y / SS, kr / SS, mark, at / SS)
        x, y, w, h = (v * SS for v in self.screen)
        draw = ImageDraw.Draw(im)
        draw.rectangle((x - SS, y - SS, x + w + SS - 1, y + h + SS - 1), fill=(0, 0, 0))
        for k in d["keys"]:
            b = self._box(k["box"])
            self._key(im, k, False)
            if k.get("lamp"):                                      # a light bar along the key's top edge
                lw, lh = (b[2] - b[0]) * .66 / SS, max(2.0, .9 * self.ppm)
                self.lamps[k["lamp"]] = Lamp(k["lamp"], round((b[0] + b[2]) / 2 / SS - lw / 2),
                                             round(b[1] / SS + self.ppm * 1.0), round(lw), round(lh))
        for p in d["lamps"]:
            b = self._box(p["box"])
            self.lamps[p["id"]] = Lamp(p["id"], round(b[0] / SS), round(b[1] / SS), max(3, round((b[2] - b[0]) / SS)),
                                       max(3, round((b[3] - b[1]) / SS)))
        self.image = im.resize(self.size, Image.LANCZOS)
        for k in d["keys"]:                                        # each key held down, cut out
            b = self._box(k["box"])
            x0, y0 = (int(v // SS) - 1 for v in b[:2])
            x1, y1 = (math.ceil(v / SS) + 1 for v in b[2:])
            self._key(im, k, True)
            cut = im.crop((x0 * SS, y0 * SS, x1 * SS, y1 * SS)).resize((x1 - x0, y1 - y0), Image.LANCZOS)
            self.keys[k["id"]] = Key(k["id"], tuple(v / SS for v in b), k["shape"] == "round", Sprite(cut, x0, y0))

    # -- a still picture ------------------------------------------------------------
    def still(self, screen: Image.Image | None = None, lamps: dict | None = None, pressed=(), angles: dict | None = None
              ) -> Image.Image:
        """The front with everything in place, as the window shows it."""
        im = self.image.copy()
        for i in pressed:
            s = self.keys[i].pressed
            im.paste(s.image, (s.x, s.y))
        for k in self.knobs.values():
            x, y = k.mark_xy((angles or {}).get(k.id, -90.0))
            im.paste(k.mark, (round(x - k.mark.width / 2), round(y - k.mark.height / 2)), k.mark)
        for l in self.lamps.values():
            m = l.image((lamps or {}).get(l.id))
            im.paste(m, (l.x, l.y), m)
        x, y, w, h = self.screen
        if screen is not None:
            im.paste(screen.convert("RGB").resize((w, h), Image.LANCZOS), (x, y))
        return im


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("radio", help="a panel in emu_unicorn/gui_panels")
    ap.add_argument("out", type=Path)
    ap.add_argument("--scale", type=float, default=1.5)
    ap.add_argument("--screen", type=Path, help="a screen picture (480 x 272) to put in")
    ap.add_argument("--pressed", nargs="*", default=[], help="keys drawn held down")
    a = ap.parse_args(argv)
    body = Body(Panel.load(a.radio), a.scale)
    body.still(Image.open(a.screen) if a.screen else None, {"power": "#30d040", "rx": "#30d040"}, a.pressed).save(a.out)
    print(a.out, body.size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
