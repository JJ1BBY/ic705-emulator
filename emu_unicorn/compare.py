# SPDX-License-Identifier: GPL-2.0-only
"""C-1 oracle: two runs of the emulator must be identical at every cut.

`run` executes the Python version of the emulator and, at every cut
(default: every 10 M instructions), records:
  - CPU registers (r0-r12, sp, lr, pc, cpsr, cps)
  - RAM hash (sha256 of the whole 10 MiB)
  - interrupt record (exceptions taken since the previous cut and their
    total, new GIC raise/ack/eoi events with ticks, GIC pending/active/
    enabled/acks state, IRQ line)
  - screen hash (sha256 of each configured VDC5 layer framebuffer)
  - peripheral state (a sha256 per model object: its data state, i.e. its
    __dict__ minus wiring, back-references and the append-only debug logs
    gic.trace / bus.log / peer logs; those logs are recorded as per-cut
    deltas in the interrupt record instead, so a growing log cannot hide a
    state change)
`diff` compares two dumps: identical -> exit 0, otherwise it prints the
first differing cut and field and exits 1.

The Python version is the oracle for the C version (from C-2 on). The
power-on run (`--boot`) is slow (a few minutes) and is kept separate from
the regular tests; the regular comparison runs from a snapshot.

Usage (venv Python, from the repository root):

    # regular comparison: the Python version (the oracle) against the C version (the default)
    .venv/Scripts/python -m emu_unicorn.compare run --impl py         --snap work/snap_main_now.bin --insns 100000000 --every 10000000         --out work/comp_py.json
    .venv/Scripts/python -m emu_unicorn.compare run --impl c         --snap work/snap_main_now.bin --insns 100000000 --every 10000000         --out work/comp_c.json
    .venv/Scripts/python -m emu_unicorn.compare diff work/comp_py.json work/comp_c.json
    # (diff refuses two dumps of the same version unless --allow-same)

    # from power-on (slow; separate from the regular tests): the same with --boot
    .venv/Scripts/python -m emu_unicorn.compare run --boot --impl py         --eeprom work/eeprom_after_init.bin --spi4 work/705J140/part_a.img         --insns 500000000 --every 100000000 --out work/comp_boot_py.json
"""
from __future__ import annotations

import os as _os
_os.environ.setdefault("IC705_KEEP_EXC", "1")   # this tool reads m.exceptions (emu_unicorn/run.py)
_os.environ.setdefault("IC705_KEEP_DMA", "1")   # and hashes m.bus.dmac.transfers (tools/rza1h/machine.py Dmac._trim)

import argparse
import collections
import hashlib
import json
import sys
import time
from pathlib import Path

import dill
from unicorn import arm_const as A

from emu_unicorn.run import (UnicornMachine, attach_spi_flash, load_eeprom)
from tools.rza1h import display
from tools.rza1h.machine import MODEL_VERSION, RAM_BASE, RAM_SIZE

# Model-object attributes that are wiring (callables / back-references),
# append-only debug logs, or emulator-side state rather than data state.
# Logs are recorded as per-cut deltas in the interrupt record instead.
WIRED = {
    "bus", "peer", "select_end", "on_mode",
    "out_writes", "pull_downs", "listeners",
    "read_hooks", "write_hooks",
    "trace",    # Gic: append-only raise/ack/eoi log
    "log",      # Bus / SpiFlashPeer / DspVersionPeer: append-only logs
    "_i", "_due", "_pend",   # COstm index; Mtu2: caches rebuilt from the registers (C-2.2: not state)
}

REGS = [(f"r{i}", f"UC_ARM_REG_R{i}") for i in range(13)]
REGS += [("sp", "UC_ARM_REG_R13"), ("lr", "UC_ARM_REG_LR"),
         ("pc", "UC_ARM_REG_PC"), ("cpsr", "UC_ARM_REG_CPSR")]

SINGLE_MODELS = ["gic", "spibsc", "adc", "mtu2", "ports", "dmac", "panel",
                 "panel_hs", "i2c_bus0", "i2c1", "riic0", "riic1", "ssif",
                 "sdhi", "vdc5", "gpu", "gps", "subcpu", "dspver", "dvdsp",
                 "touch"]
LIST_MODELS = [("ostm", 2), ("scif", 5), ("rspi", 5)]
PEER_RSPI = {0: "dvdsp", 3: "dspver", 4: "spiflash"}

LADDER_IDLE = 1023              # A/D channels 4-6 idle: no key pressed
POWER_RELEASE = 600_000_000    # POWER (P3_9) held low at reset, let go here


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _file_sha(p: Path) -> str | None:
    p = Path(p)
    return _sha(p.read_bytes()) if p.exists() else None


def _state(o) -> dict:
    """Data state of a model object: its __dict__ minus wiring (callables
    and back-references to other models, which are hashed under their own
    names) and the append-only debug logs (per-cut deltas instead)."""
    d = {}
    items = dict(vars(o))
    if hasattr(o, "compare_state"):          # a model whose state is in C (C-2.2)
        items.update(o.compare_state())
    for k, v in items.items():
        if k in WIRED or callable(v):
            continue
        if hasattr(v, "bus"):
            v = None
        if isinstance(v, (set, frozenset)):
            v = sorted(v)                      # the order of a set is not state
        elif isinstance(v, dict) and v and all(isinstance(k, int) for k in v):
            v = dict(sorted(v.items()))        # Counter, tcnt, stamp: not the order of first use
        d[k] = v
    return dict(sorted(d.items()))                  # C-2.2-4: the order of first assignment is not state


def _model_hash(o) -> str:
    return _sha(dill.dumps(_state(o)))


def _peer(rspi):
    p = rspi.peer
    return p.__self__ if p is not None and hasattr(p, "__self__") else None


def _bus_hash(m) -> str:
    """sha256 of the whole Bus (every model, FIFO, deadline, DMA, EEPROM,
    ports, the part_a SPI image) with the emulator-side attributes and the
    unbounded logs detached. It is the equality backstop for the per-model
    hashes (which skip wiring and may therefore miss an attribute)."""
    b = m.bus
    saved = (b.mem_read, b.mem_write, b.spibsc.on_mode,
             b.read_hooks, b.write_hooks, b.gic.trace, b.regs, b.seen)
    b.seen = collections.Counter(dict(sorted(b.seen.items())))      # C-2.2: the order of first use is not state
    b.mem_read = b.mem_write = None
    b.spibsc.on_mode = None
    b.read_hooks, b.write_hooks = {}, {}
    b.gic.trace = []
    if "_cbus" not in b.__dict__:
        # C-2.2: registers with value 0 and absent registers are the same (the C
        # register space cannot tell them apart); address order
        b.regs = {a: v for a, v in sorted(b.regs.items()) if v}
    g = b.gic
    gsaved = None
    if hasattr(g, "compare_state"):
        g.__dict__["_norm"] = True
    else:
        gsaved = (g.pending, g.enabled, g.acks)
        g.pending, g.enabled = sorted(g.pending), sorted(g.enabled)
        g.acks = collections.Counter(dict(sorted(g.acks.items())))
    caches = {k: b.mtu2.__dict__.pop(k) for k in ("_due", "_pend") if k in b.mtu2.__dict__}
    try:
        return _sha(dill.dumps(b))
    finally:
        b.mtu2.__dict__.update(caches)
        if gsaved is None:
            g.__dict__.pop("_norm", None)
        else:
            g.pending, g.enabled, g.acks = gsaved
        (b.mem_read, b.mem_write, b.spibsc.on_mode, b.read_hooks,
         b.write_hooks, b.gic.trace, b.regs, b.seen) = saved


def _models(m) -> dict[str, str]:
    bus = m.bus
    out: dict[str, str] = {}
    for name in SINGLE_MODELS:
        out[name] = _model_hash(getattr(bus, name))
    for name, n in LIST_MODELS:
        models = getattr(bus, name)
        for i in range(n):
            out[f"{name}{i}"] = _model_hash(models[i])
    for i in sorted(PEER_RSPI):
        p = _peer(bus.rspi[i])
        if p is not None:
            out[f"rspi{i}.peer"] = _model_hash(p)
    out["bus"] = _bus_hash(m)
    return out


def _screen(m) -> list[dict]:
    out = []
    for name in display.LAYERS:
        lay = display.layer(m.bus._get, name)
        if not lay.configured:
            continue
        n = lay.width * display.BYTES_PER_PIXEL[lay.fmt] * lay.lines
        out.append({"name": name, "base": f"0x{lay.base:x}",
                    "width": lay.width, "lines": lay.lines,
                    "line_offset": lay.line_offset, "fmt": lay.fmt,
                    "sha256": _sha(m.uc.mem_read(lay.base, n))})
    return out


def _regs(m) -> dict:
    out = {name: format(m.uc.reg_read(getattr(A, const)), "08x")
           for name, const in REGS}
    out["cps"] = format(m.cp15(1, 0, 0, 2), "08x")
    return out


def _access(m) -> dict:
    """Bus.seen (counts per register access) and Bus.log (the first accesses)."""
    b = m.bus
    if "_cbus" in b.__dict__:
        b._cbus.sync_logs()                 # C-2.2: the C register space keeps them
    return {"seen": _sha(repr(sorted(b.seen.items())).encode()),
            "log_len": len(b.log),
            "log": _sha(repr([(a.pc, a.kind, a.addr, a.size, a.value) for a in b.log]).encode())}


def capture(m, exc_base: int, trace_base: int) -> dict:
    """One cut: registers, RAM hash, interrupt record (deltas since
    `exc_base` / `trace_base` plus totals), screen hashes, peripheral
    state hashes."""
    b = m.bus
    gic = b.gic
    return {
        "insns": m.steps_done,
        "ticks": b.ticks,
        "regs": _regs(m),
        "ram": _sha(m.uc.mem_read(RAM_BASE, RAM_SIZE)),
        "exc": [[pc, intno, cpsr] for pc, intno, cpsr
                in m.exceptions[exc_base:]],
        "exc_total": len(m.exceptions),
        "gic_new": [[ticks, ev, irq] for ticks, ev, irq
                    in gic.trace[trace_base:]],
        "gic_total": len(gic.trace),
        "gic_state": {
            "pending": sorted(gic.pending),
            "active": list(gic.active),
            "enabled": sorted(gic.enabled),
            "acks": {str(k): v for k, v in sorted(gic.acks.items())},
            "line": b.irq_line(),
        },
        "screen": _screen(m),
        "models": _models(m),
        "chain": format(m.chain_h, "016x"),
        "access": _access(m),
    }


def run_dump(args) -> dict:
    t0 = time.time()
    m = _build(args)
    impl = "c" if m._cs is not None else "py"
    want = getattr(args, "impl", None)
    if want and want != impl:
        raise SystemExit(f"--impl {want} asked for, but the machine is the {impl} version")
    m.chain_on = True       # per-slice chain hash (C-2.2)
    cuts = [capture(m, len(m.exceptions), len(m.bus.gic.trace))]
    done = 0
    prev_exc = len(m.exceptions)
    prev_trace = len(m.bus.gic.trace)
    while done < args.insns:
        n = min(args.every, args.insns - done)
        r = m.run(n)
        if r["status"] != "step limit":
            raise SystemExit(f"STOPPED: {r['status']} at pc 0x{r['pc']:08x}")
        done += n
        cuts.append(capture(m, prev_exc, prev_trace))
        prev_exc = len(m.exceptions)
        prev_trace = len(m.bus.gic.trace)
    return {
        "oracle": "ic705-cleanroom C-2.2",
        "model_version": MODEL_VERSION,
        "impl": impl,           # not compared by diff: it is what the two dumps differ in
        "mode": "snap" if args.snap else "boot",
        "insns": done,
        "every": args.every,
        "start_insns": m.steps_done - done,
        "wall_seconds": round(time.time() - t0, 1),
        "inputs": {
            "flash": _file_sha(Path(args.flash) if args.flash
                                else "work/705J140.flash.bin"),
            "snap": _file_sha(Path(args.snap)) if args.snap else None,
            "eeprom": _file_sha(Path(args.eeprom)) if args.eeprom else None,
            "part_a": _file_sha(Path(args.spi4)) if args.spi4 else None,
        },
        "cuts": cuts,
    }


def _build(args) -> UnicornMachine:
    flash = Path(args.flash) if args.flash else Path("work/705J140.flash.bin")
    # C-2.2-7: the C version is the default; --impl picks one explicitly (py = the oracle)
    c = {"py": False, "c": True}.get(getattr(args, "impl", None))
    m = UnicornMachine(flash.read_bytes(), c=c)
    if args.snap:
        m.load_snapshot(Path(args.snap))
        return m
    # power-on, exactly as bootcheck.py does it
    load_eeprom(m, Path(args.eeprom).read_bytes())
    attach_spi_flash(m, Path(args.spi4).read_bytes())
    for ch in (4, 5, 6):
        m.bus.adc.values[ch] = LADDER_IDLE
    # POWER (P3_9) is held low at reset (machine.py); release it at 600 M.
    if m.steps_done < POWER_RELEASE:
        r = m.run(POWER_RELEASE - m.steps_done)
        if r["status"] != "step limit":
            raise SystemExit(f"STOPPED: {r['status']} at pc 0x{r['pc']:08x}")
    m.bus.ports.inputs[3] |= 1 << 9
    return m


def diff_dumps(a: dict, b: dict) -> int:
    """Compare two dumps. Prints differences; returns 0 if identical,
    1 otherwise."""
    for key in ("oracle", "model_version", "mode", "insns", "every",
                "start_insns", "inputs"):
        if a.get(key) != b.get(key):
            print(f"DIFF header.{key}: {a.get(key)!r} != {b.get(key)!r}")
    ac, bc = a["cuts"], b["cuts"]
    if len(ac) != len(bc):
        print(f"DIFF cuts: {len(ac)} != {len(bc)}")
        return 1
    for i, (ca, cb) in enumerate(zip(ac, bc)):
        for key in sorted(set(ca) | set(cb)):
            if ca.get(key) != cb.get(key):
                if key == "models":
                    ma, mb = ca.get(key) or {}, cb.get(key) or {}
                    for mk in sorted(set(ma) | set(mb)):
                        if ma.get(mk) != mb.get(mk):
                            print(f"DIFF cut[{i}].models.{mk}")
                            return 1
                if key == "screen":
                    for sa, sb in zip(ca.get(key) or [], cb.get(key) or []):
                        if sa != sb:
                            print(f"DIFF cut[{i}].screen "
                                  f"({sa.get('name')!r})")
                            return 1
                if key == "regs":
                    for rk in sorted(set(ca[key]) | set(cb[key])):
                        if ca[key].get(rk) != cb[key].get(rk):
                            print(f"DIFF cut[{i}].regs.{rk}")
                            return 1
                print(f"DIFF cut[{i}].{key}")
                return 1
    print(f"IDENTICAL: {len(ac)} cuts, {a['insns']:,} instructions")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("run", help="run the emulator and write a dump")
    src = pr.add_mutually_exclusive_group(required=True)
    src.add_argument("--snap", help="snapshot file (regular comparison)")
    src.add_argument("--boot", action="store_true",
                     help="run from power-on (slow; separate)")
    pr.add_argument("--flash", help="flash image (default "
                                    "work/705J140.flash.bin)")
    pr.add_argument("--eeprom", help="EEPROM image (with --boot)")
    pr.add_argument("--spi4", help="RSPI4 part_a image (with --boot)")
    pr.add_argument("--insns", type=int, default=100_000_000,
                    help="instructions to run (default 100 M)")
    pr.add_argument("--every", type=int, default=10_000_000,
                    help="instructions per cut (default 10 M)")
    pr.add_argument("--impl", choices=("py", "c"),
                    help="version to run: py (Python, the oracle; both IC705_C_BUS and "
                         "IC705_C_EXC off) or c (C; required). Default: the C version "
                         "when usable (C-2.2-7). Recorded in the dump.")
    pr.add_argument("--out", required=True, help="dump file to write")
    pr.set_defaults(func=_cmd_run)

    pd = sub.add_parser("diff", help="compare two dumps")
    pd.add_argument("a", help="dump A")
    pd.add_argument("b", help="dump B")
    pd.add_argument("--allow-same", action="store_true",
                    help="compare two dumps made by the same version (determinism check)")
    pd.set_defaults(func=_cmd_diff)

    args = ap.parse_args(argv)
    return args.func(args)


def _cmd_run(args) -> int:
    if args.boot and not (args.eeprom and args.spi4):
        raise SystemExit("--boot needs --eeprom and --spi4")
    dump = run_dump(args)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(dump, f, indent=1)
    print(f"{args.out}: {len(dump['cuts'])} cuts, "
          f"{dump['insns']:,} insns, {dump['wall_seconds']} s, "
          f"start {dump['start_insns']:,}")
    return 0


def _cmd_diff(args) -> int:
    a = json.loads(Path(args.a).read_text())
    b = json.loads(Path(args.b).read_text())
    ia, ib = a.get("impl"), b.get("impl")
    print(f"versions: A = {ia}, B = {ib}")
    if ia is not None and ia == ib and not args.allow_same:
        print("REFUSED: both dumps come from the same version (use --allow-same to compare "
              "two runs of one version)")
        return 2
    return diff_dumps(a, b)


if __name__ == "__main__":
    sys.exit(main())
