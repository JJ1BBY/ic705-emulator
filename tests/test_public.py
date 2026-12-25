"""What must never get into this repository, looked for in every file Git has or would add: images and pictures,
paths of somebody's PC, version texts of the firmware, a way to ask the emulated radio to transmit, code that removes
obfuscation, keys, and references to records that are not public.

Run:  py -3.14 -m unittest tests.test_public   (from the repo root)
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = {".py", ".c", ".h", ".md", ".toml", ".txt", ".bat", ".patch", ""}
PC_PATH = re.compile(r"\b[A-Z]:[/\\](?!Program Files|WINDOWS)\w|\bC:\\Users", re.I)
# the shape of the texts the firmware compares: "SX1234 V1.23-A45", "1.23-A45"; 9.99 is made up, 0.00 is "no version"
VERSION = re.compile(r"""["'][A-Z]{2}\d{4} V\d\.\d\d|b["'](?!9\.99|0\.00)\d\.\d\d(?:-[A-Z0-9]\d\d)?["']""")

PRIVATE = {
    "removing obfuscation": r"\bdeobf\w*|keystream|stream_xcode|\b(?:ic705dat|ic9700dat)\b|KEY_COUNTER|SEED_RANGES|descrambl",
    "a stand-in that lets the radio transmit, used only in private tests": r"give_test_tx_bands|\bsend_line\b",
    "a record that is not public": r"(?-i:\bnotes/)|PROVENANCE|CLAUDE\.md|service manual",
    "a key": r"BEGIN [A-Z ]*PRIVATE KEY|\bmodule\.key\b",
}


def files() -> list[Path]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard"], check=True,
                         capture_output=True, text=True).stdout
    return [ROOT / n for n in out.splitlines() if (ROOT / n).is_file()]


class PublicTests(unittest.TestCase):
    def setUp(self):
        try:
            self.files = files()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a Git checkout")
        self.assertGreater(len(self.files), 100)

    def lines(self, *suffixes):
        for p in self.files:
            if p.suffix in (suffixes or TEXT) and p != Path(__file__).resolve():
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                    yield f"{p.relative_to(ROOT).as_posix()}:{n}: {line.strip()[:100]}", line

    def test_text_files_only(self):
        self.assertEqual([str(p) for p in self.files if p.suffix not in TEXT and p.name != ".gitignore"], [])
        self.assertEqual([str(p) for p in self.files if b"\0" in p.read_bytes()], [])

    def test_no_path_of_a_pc(self):
        self.assertEqual([w for w, line in self.lines() if PC_PATH.search(line)], [])

    def test_no_version_text_of_the_firmware(self):
        self.assertEqual([w for w, line in self.lines(".py", ".c", ".h", ".toml") if VERSION.search(line)
                          and not w.startswith("tests/")], [])

    def test_nothing_private(self):
        for what, pattern in PRIVATE.items():
            found = re.compile(pattern, re.I)
            self.assertEqual([w for w, line in self.lines() if found.search(line)], [], what)

    def test_transmit_keys_are_joined_to_nothing(self):
        import tomllib
        panels = {p.stem: tomllib.loads(p.read_text(encoding="utf-8"))
                  for p in (ROOT / "emu_unicorn" / "gui_panels").glob("*.toml")}
        self.assertEqual(sorted(panels), ["ic705", "ic7300", "ic9700"])
        for radio, keys in {"ic7300": ["TRANSMIT", "TUNER"], "ic9700": ["TRANSMIT"]}.items():
            found = [v["drawn_only"] for v in [panels[radio], *panels[radio].values()]
                     if isinstance(v, dict) and "drawn_only" in v]
            self.assertEqual(found, [keys], radio)


if __name__ == "__main__":
    unittest.main()
