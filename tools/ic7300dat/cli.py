"""Command line: check / split an IC-7300 DAT, or write the flash image for the emulator.

    .venv/Scripts/python -m tools.ic7300dat check work/ic7300/7300_143.dat
    .venv/Scripts/python -m tools.ic7300dat split work/ic7300/7300_143.dat work/ic7300/split
    .venv/Scripts/python -m tools.ic7300dat flash work/ic7300/7300_143.dat work/ic7300/7300_143.flash.bin
    .venv/Scripts/python -m tools.ic7300dat flash --sides ab --active b work/ic7300/7300_143.dat work/ic7300/7300_143.b.flash.bin

split writes header.bin, main.bin, part1-3.bin (as stored), tail.bin, program.bin
(unpacked, as loaded at 0x20005000), part1-3.img (unpacked) and manifest.json.
Everything it writes comes from the firmware: keep it under work/ (not in Git).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import format as F

FORMAT_ID = "ic705-emulator-ic7300-dat-split/1"


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def split(dat_path: Path, out_dir: Path) -> dict:
    dat = F.parse(dat_path.read_bytes())
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"header.bin": dat.header, "main.bin": dat.main, "tail.bin": dat.tail,
             "program.bin": dat.program()}
    for n in F.PARTS:
        files[f"{n}.bin"] = dat.parts[n]
        files[f"{n}.img"] = dat.part_image(n)
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
    manifest = {"format": FORMAT_ID, "source": {"file": dat_path.name,
                                                "sha256": sha256(dat_path.read_bytes())},
                "version": dat.version,
                "files": {name: {"size": len(d), "sha256": sha256(d)} for name, d in files.items()}}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ic7300dat", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="check the lengths, the four MD5s and every LZSS stream")
    p.add_argument("dat", type=Path)
    p = sub.add_parser("split", help="write the regions and the unpacked program and parts")
    p.add_argument("dat", type=Path)
    p.add_argument("out_dir", type=Path)
    p = sub.add_parser("flash", help="write the 16 MiB SPI flash image (CPU view at 0x18000000)")
    p.add_argument("dat", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--sides", choices=("a", "ab"), default="a", help="put side A only, or both sides")
    p.add_argument("--active", choices=("a", "b"), default="a",
                   help="the side the loaders use (b: the side mark at 0x7F0000 is written)")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            problems = F.check(a.dat.read_bytes(), deep=True)
            if problems:
                for pr in problems:
                    print("NG:", pr)
                return 1
            print("OK: lengths, MD5s and LZSS streams valid")
        elif a.cmd == "split":
            m = split(a.dat, a.out_dir)
            for name, info in m["files"].items():
                print(f"{name:12s} {info['size']:>9d}  {a.out_dir / name}")
        elif a.cmd == "flash":
            img = F.main_flash_image(F.parse(a.dat.read_bytes()), a.sides, a.active)
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_bytes(img)
            print(f"wrote {a.out} ({len(img)} bytes, sha256 {sha256(img)})")
    except (F.DatFormatError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (ValueError, IndexError) as e:
        print(f"error: damaged input ({type(e).__name__}: {e})", file=sys.stderr)
        return 2
    return 0
