# IC-705 / IC-7300 / IC-9700 firmware emulator (unofficial)

[日本語](README.ja.md)

A PC emulator that boots the **stock firmware of the Icom IC-705** on a model of its main processor
(Renesas RZ/A1H, Arm Cortex-A9) and of the chips around it. It shows the radio's screen in a window,
takes touches and key presses, and can be driven from scripts and tests. **It has no receiver, no
transmitter, no Bluetooth, no Wi-Fi and no USB, and the GPS is only a stand-in that reports the time
and position you type in**: see the table in [section 8](#8-what-is-emulated-and-what-is-not). **It also runs the stock firmware
of the IC-7300 and the IC-9700** (sections [12](#12-ic-7300) and [13](#13-ic-9700)).

**This is not an Icom product.** It is not made, endorsed or supported by Icom Inc. "Icom",
"IC-705", "IC-7300" and "IC-9700" are trademarks of Icom Inc.; they are used here only to say which radios'
firmware this emulator runs. See [NOTICE.md](NOTICE.md).

> **No firmware is included.** Nothing in this repository is copied from Icom's firmware, manuals or
> other files, and nothing made from the firmware (flash images, EEPROM images, snapshots,
> screenshots) should be committed or shared.

> **For the IC-705 and the IC-9700 the emulator reads flash images, not update files.** Icom's IC-705 and IC-9700 firmware update files (`.dat`) are obfuscated and do not run in this emulator as they
> are. What the emulator reads are the flash images after the obfuscation has been removed. Prepare
> the images yourself, from an update file you obtained yourself. How to remove the obfuscation, and
> any tool for it, are outside the scope of this project: they are not in this repository, and
> questions about them will not be answered. Do not write or attach such methods, the firmware, or
> anything made from it in Issues or Pull Requests; they will be deleted.

> **The IC-7300 update file is not obfuscated.** The window reads an IC-7300 update file you
> obtained yourself from Icom as it is; `tools/ic7300dat` makes it into a flash image
> (section 12). Nothing in this repository downloads update files, and no part of the firmware is in it.

## 1. What you have to provide

Read this section first: the emulator does nothing without these. Sections 1 to 11 are about the
IC-705; for the IC-7300 see section 12, for the IC-9700 section 13 (installing in section 2, the window in
section 5 and the faster Unicorn in section 6 are the same for all three). The file names below are the ones the
commands of this README use for Japanese 1.40; for another version use names of your own (for example
`work/705E141.flash.bin`) and give them to the commands.

| What | Where it comes from | Where it goes | Notes |
| --- | --- | --- | --- |
| **Main flash image** `work/705J140.flash.bin` | Prepared by you (see the box above) | `work/` | 16 MiB (16,777,216 bytes): the contents of the radio's main serial flash as the CPU sees it at 0x18000000, with the program as the firmware stores it there. Never commit it. |
| **Serial flash image** `work/705J140/part_a.img` | Prepared by you | `work/705J140/` | 2 MiB (2,097,152 bytes): the contents of the second serial flash, on RSPI channel 4 (`--spi4`), that the firmware reads at start-up. Never commit it. |
| **Initialised EEPROM image** `work/eeprom_after_init.bin` (256 KiB) | Made by you: one first boot in the emulator (step 4 below) | `work/` | The radio's settings memory after its first-boot initialisation. Derived from the firmware: keep it local. |
| Windows 10/11 x64, Python 3.14 | python.org | | Other systems are not tested (see "Not verified"). |
| Python packages | PyPI (`requirements.txt`) | `.venv/` | Unicorn, Capstone, dill, NumPy, Pillow, ziglang (the C compiler that builds the C parts on first use). |
| Optional: **sub-CPU flash image** `work/subcpu_flash.bin` | Prepared by you, like the images above | `work/` | 64 KiB (65,536 bytes): the flash of the radio's sub-CPU (STM32L051, front panel and power) as that chip sees it at 0x08000000, starting with its vector table. Only for running the real sub-CPU firmware (section 5, "Real sub-CPU"). **Without it the emulator works as before**, with a model of the sub-CPU in its place. Never commit it. |
| Optional: Visual Studio 2022 with "Desktop development with C++" (and "C++ Clang tools for Windows" for the clang build), Git | Microsoft | | Only for the faster, patched Unicorn (section 6). |

### Firmware versions

| Firmware | Status |
| --- | --- |
| Japanese version 1.40 | **Verified**: boots to the main screen, frequency display, menus, SD card, GPS, audio paths (section 8). All development and tests used this version. |
| Export (English) version 1.41 | **Boots to the main screen** (checked on 2026-12-06): the first boot (section 4, with its own images) initialised the EEPROM, and `bootcheck` showed the same main screen and the same numbers as 1.40 J (section 5, "What a correct start looks like"). **Not checked again with the present code.** Menus, SD card, GPS, the window and the other functions were **not checked** with this version, and the tests of section 7 run only with 1.40 J's files. |
| Other export versions | **Not verified**, not tried. |
| Other Japanese versions | **Not verified**, not tried. |

**Other versions.** The version texts of the partner chips, which the firmware compares when it starts, are found in
your own program by the form of the instructions that use them (`tools/rza1h/program_form.py`); they are not in this
repository. When they are not found it stops with an error. The RAM addresses that `emu_unicorn/bootcheck.py` and
`emu_unicorn/radio.py` read, and the addresses in comments, were found in 1.40 J; with 1.41 E the boot check gave the
same values, but other versions are **not known**.

### Icom's terms

The firmware is Icom's. Read the terms on Icom's download page yourself and follow them. **This
project has not checked whether those terms allow running the firmware in an emulator**; that is the
user's own responsibility.

What differs between the Japanese and export firmware (frequency ranges, menus, language) is not
studied here. Nothing in this repository changes the radio's frequency ranges or anything about
transmitting.

## 2. Install

```powershell
git clone <this repository> ic705-emulator
cd ic705-emulator
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Build the C parts (`emu_unicorn/cfast/*.c`, `tools/rza1h/c/rzabus.c`) with `ziglang` (about 10 seconds;
the emulator also builds them on first use, but until they exist some of the tests in section 7 are skipped, and `tests.test_ether` ends with an error that names the missing file):

```powershell
.venv\Scripts\python -c "from tools.rza1h import rzabus; from emu_unicorn.cfast import cexc, cslice; rzabus.build(); cexc.build(); cslice.build()"
```

Without them the emulator falls back to its Python version (much slower) with a one-line note.

## 3. Put your images in place

Put the two images you prepared (section 1) where the commands below expect them:

```
work\705J140.flash.bin          main flash image, 16 MiB
work\705J140\part_a.img          serial flash image, 2 MiB
```

Other names work too: every command takes the paths as arguments. `work\` is in `.gitignore`.

## 4. Make the initialised EEPROM (once)

A new radio's EEPROM is blank; the firmware fills it in on the first boot. The emulator does the
same: it boots with an empty EEPROM and saves what the firmware wrote:

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\705J140.flash.bin --eeprom empty --spi4 work\705J140\part_a.img --save-eeprom work\eeprom_after_init.bin
```

This runs 5.1 × 10⁹ instructions and took about 10 to 30 seconds on the development PC (with the patched Unicorn,
section 6). It went well when the frequency `0014100000` and the warning flags `00000000` are printed at the end.

Make the EEPROM with the images of the version you run, and make it again when you change the
version: when this was tried earlier, 1.41 E stopped in its boot with the EEPROM made by 1.40 J. An EEPROM with
another name is given to the window and `bootcheck` with `--eeprom`.

## 5. Run

**The window** (the radio's front with its screen, keys and knobs; click = touch):

```powershell
.venv\Scripts\python -m emu_unicorn.gui
```

It asks for a firmware file; name one after `gui` to start at once. It takes a flash image of an IC-705, IC-7300 or IC-9700, or an IC-7300 update file.

Which radio a file is for is told from the shape of its contents (`tools/rza1h/radio_detect.py`). A file it does not recognise is an error; it is never run as some other radio's.

**Changing the radio**: choose another file with **Firmware > Open...**. The front and the machine change together while the window stays open. If the new one cannot be started, the window says why and the old radio runs on.

Files used when no option names another:

| Radio | EEPROM image (`--eeprom`) | Also needed |
| --- | --- | --- |
| IC-705 | `work\eeprom_after_init.bin` | `work\705J140\part_a.img` (`--spi4`) |
| IC-7300 | `work\ic7300\eeprom_after_init.bin` | nothing |
| IC-9700 | `work\ic9700\eeprom_after_init.bin` | nothing |

A missing file stops it with that file's name.

**Using it**

| To | Do this |
| --- | --- |
| press a key or touch the screen | click; keep the button down for a long press |
| long-press with one click | tick **Long press** at the bottom |
| turn a knob or the main dial | drag round it, or use the wheel over it |
| push a knob | click it |
| switch the radio off and on | hold POWER, then press it again |
| change the size | **View > Size**; it starts at 1x (a 480 × 272 screen) |
| change the speed | **Settings > Speed**; 1x keeps to real time, fastest uses all the PC has |

The IC-9700 takes no keys until it has booted, because its firmware reads key combinations during the boot.

**Also under Settings**: keep the radio's settings between runs, put the SD card in, copy a PC folder to the card or the card to a PC folder, and the GPS time and position (IC-705 only). Each radio has its own files (`work\emu_gui*`, `work\emu_gui7300*`, `work\emu_gui9700*`).

**Nothing transmits.** The emulator has no radio part. TRANSMIT and TUNER on the IC-7300 and TRANSMIT on the IC-9700 are drawn only and do nothing.

The fronts are drawn by this program with plain shapes. Positions and sizes were read by eye from the instruction manuals' figures, so they differ a little from the real radios.

**A file for another radio**: with `--radio ic705` (or another), a file that is not that radio's is an error.
`emu_unicorn.run`, `sublink` and `service` run the IC-705 only and refuse the images of the others.

The radio boots to its main screen within some seconds of emulated time. The red "TX" box at the top left is drawn by
the firmware itself; the same box was seen on a real radio while receiving (its meaning is not known). It does not
mean that anything transmits.

**The notice of the slow version**: without the patched Unicorn (section 6) the PyPI one is used, and the window says
so at its top for as long as it is open: "Running on the slow version of Unicorn: calculations can be wrong." Commands
without a window print the same once, on standard error, when they start.

Check that a boot reaches the main screen without the window (prints the frequency, counts and
warnings; `--shot` writes PNGs):

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\705J140.flash.bin --eeprom work\eeprom_after_init.bin --spi4 work\705J140\part_a.img --at 3600000000 --at 5100000000 --shot work\shot
```

### Real sub-CPU (optional)

By default the sub-CPU (the chip behind the front panel and the power switch) is a model of how the
main firmware sees it: enough to boot and to take keys. With a sub-CPU flash image (section 1) the
emulator can run the sub-CPU's own firmware instead, on a model of that chip (Cortex-M0+ and the
peripherals its code uses), linked to the main CPU as on the radio; the keys then go through its
A/D key ladders. Without the image nothing changes: the model is used.

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\705J140.flash.bin --spi4 work\705J140\part_a.img --eeprom work\eeprom_after_init.bin --subcpu
```

`--subcpu` takes `work\subcpu_flash.bin` (or a path given after it). A cold boot then boots both CPUs
from power-on; `--sub-switch` boots with the model and puts the real sub-CPU in its place at the main
screen (quicker; the start-up exchange is then the model's). To save a machine booted with both for
`--load` (about 15 s):

```powershell
.venv\Scripts\python -m emu_unicorn.sublink work\705J140.flash.bin --spi4 work\705J140\part_a.img --eeprom work\eeprom_after_init.bin --save work\snap_main_sub.bin
```

The only sub-CPU firmware we know of is that of the export firmware's update file (1.20-E00); the
Japanese update files carry none, since the Japanese radio's sub-CPU keeps its own. The Japanese main
firmware accepts a sub-CPU only when the fifth character of its version is "J", so the link gives
the main the version with that letter in its place (`--sub-letter none` passes the version as the sub sends it). The service
(`emu_unicorn/service.py`) takes `"subcpu": true` or an image path in `boot`, or the environment
variable `IC705_SUBCPU`.

### SD card

The radio's SD card is an image file. In the window, Settings > "SD card in the slot" uses
`work\emu_gui_sd.img`; it is created at the next power on if it is missing (a 4 GiB FAT32 card,
formatted by this program; the file is sparse and takes only a few MB on an NTFS disk until it is
written). Elsewhere, `--sd <file>` of `emu_unicorn.run` does the same with any file name. Settings >
"Copy opening pictures (.bmp) from a folder to the card..." copies pictures into `IC-705/OpeningPicture`.
For other files, use the image tool while no emulator has the card:

```powershell
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img put <PC folder or file> IC-705/<folder>
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img ls
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img get <card path> <PC folder>
```

(`put` creates and formats the image if it does not exist; a folder is copied with its own name.) A
card image is not a real SD card: it cannot be written to a card or taken from one by this program.

### GPS and your PC's location

The emulated GPS receiver reports a time and a position that you choose in Settings: the PC's clock or
a fixed time, and a position typed by hand or "GPS position = this PC's location (Windows)". With the
last one, the window runs Windows PowerShell once
(`System.Device.Location.GeoCoordinateWatcher`, `emu_unicorn/gui.py`, `PC_LOCATION`) and reads only
the latitude and longitude that Windows gives (Windows decides how it finds them, by its own location
settings). The emulator keeps them in memory and gives them to the emulated GPS; it does not write them
to its settings file (`work\emu_gui.json` keeps only a position typed by hand) and sends them nowhere:
nothing in this repository opens a network connection. The emulated radio itself may keep the last
position in its own memory (EEPROM image, snapshots under `work\`), as a radio would; this was not
checked.

### What a correct start looks like

With the Japanese 1.40 images, the EEPROM made in section 4 and the window at 1x: the screen stays dark
for a few seconds after power-on, and about 6 seconds after it (emulated time; `bootcheck` reaches it
at about 2.3 × 10⁹ instructions) the frequency appears. At about 13 seconds (5.1 × 10⁹ instructions)
the main screen shows: `USB`, `FIL2`, `P.AMP1` and `AGC-M` along the top, the frequency
**14.100.00** in large digits, `VFO A` and a memory channel to its right, the S-meter scale (S 1-9,
+20/+40/+60 dB in red) and the Po scale (0-100 %, 10W) below, a GPS satellite mark and the clock at
the top right, and the red "TX" box at the top left. No warning window. `bootcheck` prints
`frequency sent to the front CPU (BCD) ... 0014100000`, `start-up warning flags ... 00000000`, and the GPU counts
`12927` at 3.6 × 10⁹ instructions and `GPU words 13698` at 5.1 × 10⁹. If an image is not right, the boot
usually stops early (`STOPPED: stalled ...`), shows a warning window, or these numbers differ.

Scripts and tests can drive the emulator as a separate process with one JSON command per line
(`emu_unicorn/service.py`: boot, key, touch, screen, run, audio in, GPS).

## 6. Optional: the faster, patched Unicorn

`emu_unicorn/unicorn-patches/` has patches 0002–0009 to Unicorn 2.1.4 (a store fast path, exact
instruction counts without a hook per instruction, a VFP fix, less work between blocks and others; each is explained
in its [README](emu_unicorn/unicorn-patches/README.md)). With them the emulator is much faster, and **only with them
are its calculations right**: with the PyPI Unicorn a VFP instruction never traps, so the firmware's threads share the
VFP (floating-point) registers (patch 0007). It runs without them too, and says so (section 5). For normal use, build
the patched DLL (the download of the Unicorn source is about 28 MB); it is the same for all three radios:

```powershell
git clone --depth 1 --branch 2.1.4 https://github.com/unicorn-engine/unicorn.git work\unicorn\src
cd work\unicorn\src
$p = "..\..\..\emu_unicorn\unicorn-patches"
git apply --ignore-whitespace "$p\0002-write-fast-path-except-pages-with-code.patch" "$p\0003-flush-translated-blocks-when-a-memory-hook-is-added.patch" "$p\0004-contextidr-flush-only-when-the-asid-changes.patch" "$p\0005-count-compiled-into-the-translated-code.patch" "$p\0006-stop-taken-in-the-slow-path-not-after-every-access.patch" "$p\0007-vfp-undef-when-cpacr-denies-cp10.patch" "$p\0008-count-per-block.patch" "$p\0009-fewer-block-lookups.patch"
cd ..\..\..
copy emu_unicorn\unicorn-patches\build.bat work\unicorn\
work\unicorn\build.bat patched
```

`work\unicorn\patched\unicorn.dll` is then used automatically (`emu_unicorn/unicorn_select.py`;
`IC705_UNICORN=pip` forces the PyPI one). `build.bat` ends with a harmless error about a symbolic
link `unicorn.o`; the DLL is built before it. Build inside `work\unicorn\src` itself (see the
patches' README). The profile-guided builds (`pgo-gen`, `clang-pgo-gen`)
need training scenes that are not part of this repository; use the plain build.

## 7. Tests

Some emulator tests start from a snapshot of the main screen. Make it once (about 40 s; it is
derived from the firmware, keep it local):

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\705J140.flash.bin --eeprom work\eeprom_after_init.bin --spi4 work\705J140\part_a.img --at 5100000000 --save work\snap_main_now.bin
```

Then:

```powershell
.venv\Scripts\python -m unittest discover -s tests -t .
.venv\Scripts\python -m unittest discover -s emu_unicorn -t .
```

The first set needs no firmware (models of the peripherals, DMA, SD card, display, GPU, telling the radios apart,
the IC-7300 update file tool). The second set runs the firmware where the files of steps 3, 4 and the snapshot are
present and skips those tests otherwise; some need the patched Unicorn (section 6) and are skipped with the PyPI one.
For the tests of the IC-7300 and the IC-9700 see sections 12 and 13.

The window is checked with your own images like this (a missing image is an error; 1 to 3 minutes each;
`--out <folder>` keeps pictures of the screen, which are never to be committed):

```powershell
.venv\Scripts\python -m emu_unicorn.gui_check switch
.venv\Scripts\python -m emu_unicorn.gui_check menu --radio ic705
.venv\Scripts\python -m emu_unicorn.gui_check front --radio ic705
```

`switch` goes through all three radios in one window, so it needs the images of all three.

## 8. What is emulated and what is not

This is an emulator of the radio's **control computer and its screen**, not of a radio. Everything
that receives, transmits or talks to the outside world over the air or a cable is absent or replaced by
a simple stand-in.

| Part of the IC-705 | In the emulator |
| --- | --- |
| Main processor (RZ/A1H, Cortex-A9) running the stock firmware | **Emulated** (Unicorn CPU and models of the on-chip peripherals) |
| Display (480 × 272) and touch panel | **Emulated**: the screen in the window; a click is a touch |
| Front-panel keys, main dial, knobs | **Emulated** (window buttons, mouse drag and wheel) |
| EEPROM (the radio's settings) | **Emulated**; kept between runs if you choose |
| SD card slot | **Emulated** with a FAT32 image file: the radio sees the card and reads and writes files; an opening picture (SET > SD card) was loaded from a card |
| GPS receiver | **Stand-in only**: there is no satellite reception. A model sends the firmware the time and position you type in (or your PC's clock and Windows location) |
| **Receiver** (RF, mixers, demodulation, S-meter from a real signal) | **Not emulated.** No signal is received. You can feed audio samples into the firmware's receive-audio input from a file |
| **Transmitter** (PTT, RF power, modulation, antenna) | **Not emulated and not present.** There is no PTT and no transmit control; nothing transmits. Audio the firmware would send is only recorded to a file |
| DSP / FPGA signal processing | **Not emulated.** Only the handshakes the firmware needs to start (for example the version query) are answered |
| Sub-CPU (front panel, power) | Replaced by a model of how the firmware sees it (enough to boot and take keys); battery and charging states are fixed values. **Optional**: with a sub-CPU flash image you prepared, the sub-CPU's own firmware runs on a model of its chip (STM32L051) instead (section 5, "Real sub-CPU") |
| **Bluetooth** | **Not emulated** |
| **Wireless LAN (Wi-Fi)** | **Not emulated** |
| **USB** (audio, serial, CI-V over USB) and the **CI-V** jack | **Not emulated** |
| Speaker, microphone, headphone and other jacks | **Not emulated**; audio goes in and out only as sample files |
| Firmware update, writing to a real radio | **Not possible.** Nothing here talks to a radio or writes to one. There is no tool that reads or writes an IC-705 firmware file (the IC-7300 update file tool: section 12) |

Timing is approximate. On the development PC with the patched Unicorn (a DLL built with a profile) the main screen ran
at these multiples of real time (2026-12-25, the better of two; they change much with what else the PC does): IC-705
about 1.9, IC-7300 about 5.7, IC-9700 about 2.4 (1.6 on a busy PC). The window can hold the radio to 1x; with the PyPI
Unicorn it is several times slower. Snapshots save the whole machine to continue later.

How it differs from the radio: the peripheral models are built from the public RZ/A1H hardware manual
and from our own analysis of the firmware (running it in the emulator and reading its program code,
for example the drivers that talk to the sub-CPU and the DSPs; the comments give the addresses, and no
code of the firmware is included). Where the firmware's behaviour depends on hardware that is
not documented (for example the GPU's registers or the sub-CPU's messages), the model follows the
firmware's use and may be wrong elsewhere. Screens that need a received signal, transmitting, or the
missing modules above show what the firmware shows when nothing answers. 

About the comments in the code: this repository was cut out of a larger private project. Comments
still carry that project's work-step labels (such as `C-2.2-12`, `T-1`, `MODEL_VERSION 13`, "stage B"); the
steps' records are not part of this repository. The labels are kept as history; the code does not depend on them. The
snapshot file's mark `ic705-cleanroom-snapshot/1` and the `oracle` field of `compare`'s dumps carry the old project's
name; they are kept unchanged for compatibility of the files.

## 9. Not verified

- Firmware versions other than Japanese 1.40 and English 1.41; with 1.41, anything beyond the boot to the main screen, and that boot with the present code (section 1).
- Building the patched Unicorn of section 6 from the start as written, with patch 0009 in it, as a plain build (the DLL in use was built with a profile from the same patches).
- Whether Icom's terms for the firmware download allow its use in an emulator (section 1).
- Operating systems other than Windows 11 x64; Python versions other than 3.14.
- That every function of the radio behaves as on a real IC-705.
- For the IC-7300: "Not verified with the IC-7300" in section 12; for the IC-9700: "Not verified with the IC-9700" in section 13.

## 10. License

The whole repository is licensed under the **GNU General Public License, version 2 only**
(GPL-2.0-only): see [LICENSE](LICENSE) (the same text is in `emu_unicorn/COPYING`). `emu_unicorn/` has
to be GPL-2.0 because it links the Unicorn CPU emulator (GPL-2.0); the rest uses the same license so that
there is one license for everything. Third-party components: [NOTICE.md](NOTICE.md).

There is no warranty of any kind. Use at your own risk.

## 11. Checked from a clean clone (2026-12-06, when it ran the IC-705 only)

The table is the record of that version. Steps 4 and 6 have changed since. What was checked with the present
version is at the end of this section.

On 2026-12-06 this repository was cloned into an empty folder and the images of Japanese 1.40 and
English 1.41 (prepared beforehand outside this repository) were put in `work\`. Windows 11 x64,
Python 3.14.3 and the package versions of `requirements.txt` (an existing environment with these
versions was used; `pip install` itself was not repeated). The steps were followed as written:

| Step | Result |
| --- | --- |
| 2. building the C parts | OK, about 10 s |
| 7. `tests` | 90 tests OK |
| 4. first boot for the EEPROM, 1.40 J | OK: runs to 3.6 × 10⁹ instructions; 14,905 bytes of the 256 KiB are not 0xFF; 4 min 11 s |
| 4. first boot for the EEPROM, 1.41 E | OK: the same; 3 min 54 s |
| 5. `bootcheck` to 5.1 × 10⁹ instructions, 1.40 J | main screen, 14.100.00, no warning windows, GPU counts 12,927 / 13,664; 38 s (patched Unicorn) |
| 5. `bootcheck` to 5.1 × 10⁹ instructions, 1.41 E | the same; 43 s |
| 7. `emu_unicorn`, PyPI Unicorn | 37 tests OK, 11 skipped (they need the patched Unicorn), 3.5 min |
| 7. `emu_unicorn`, patched Unicorn | 37 tests OK, none skipped, 3 min. The DLL was one built earlier from the same patches 0002–0008; the build of section 6 was not repeated in the clean folder |
| 5. the window (`emu_unicorn.gui`), 1.40 J | started and ran for 20 s without an error (the picture was not checked by eye); an earlier clean clone of the same day, with the same window code |
| the window's dials, 1.40 J | MAIN DIAL and MULTI turned by mouse events in the real window (press, drag round the knob, release, sent through Tk): the frequency went 14.100.000 → 14.100.300 → 14.100.010 (the drag is rounded to steps), and MULTI changed it to 14.105.000; the same day, with the same window and dial code |

Not checked: the window, menus, SD card and GPS with 1.41 E; `pip install` from an empty environment;
the build of the patched Unicorn (section 6) in a clean folder.

### The present version (three radios, 2026-12-26)

This branch was cloned on the development PC into an empty folder, images prepared beforehand (IC-705 1.40 J, the
IC-7300 1.43 update file, IC-9700 1.50 J) were put in `work\`, and the steps were followed as written. Windows 11 x64,
Python 3.14.3, the package versions of `requirements.txt` (an existing environment). The patched Unicorn was one built
earlier with a profile from the same patches 0002–0009. The times are those of several runs at once.

| Step | Result |
| --- | --- |
| 2. building the C parts | OK, 10 s |
| first boot from an empty EEPROM (4, 12, 13) | OK on all three: IC-705 21 s, IC-7300 6 s, IC-9700 19 s |
| `bootcheck` with the EEPROMs made | the main screen on all three. IC-705: GPU counts 12,927 / 13,698, no warnings; IC-7300: 9,874; IC-9700: 15,185 |
| 5. boot with the real sub-CPU (`sublink`, IC-705) | OK, no warnings, 29 s |
| 7. `tests` | 189 tests OK |
| 7. `emu_unicorn`, patched Unicorn (with the IC-7300's side switching) | 103 tests OK; the IC-9700's 3 GPS and LAN tests OK too |
| 7. `emu_unicorn`, PyPI Unicorn (without the IC-7300's side switching) | OK, 10 skipped (they need the patched Unicorn) |
| the window (`gui_check`) | changing the radio, the menus of all three, and the keys and knobs of all three: all OK |

Not checked: the boot of English 1.41 with the present version; `pip install` from an empty environment; building the
patched Unicorn (section 6); `gui_check` with the PyPI Unicorn.

## 12. IC-7300

The emulator also runs the **stock firmware of the Icom IC-7300**: the same main processor (RZ/A1H)
with the IC-7300's wiring and models of the partners its firmware waits for
(`tools/rza1h/board7300.py`, `emu_unicorn/run7300.py`).

### What you have to provide

| What | Where it comes from | Where it goes | Notes |
| --- | --- | --- | --- |
| **IC-7300 update file** `work/ic7300/7300_143.dat` | Downloaded by you from Icom's page; nothing in this repository fetches it | `work/ic7300/` | Not obfuscated: the window reads it as it is. Never commit it. |
| Initialised EEPROM image `work/ic7300/eeprom_after_init.bin` (64 KiB) | Made by you: one first boot in the emulator (below) | `work/ic7300/` | Derived from the firmware: keep it local. |

No second serial flash image and no sub-CPU image are needed, unlike the IC-705.

| Firmware | Status |
| --- | --- |
| 1.43 | **Verified**: boots to the main screen; front keys and dials, menus, power off and on, A/B side switching (the tests below). |
| Other versions | **Not verified.** The addresses in `emu_unicorn/radio.py`, `run7300.py` and `bootcheck.py` were found in 1.43. |

### The update file tool

```powershell
.venv\Scripts\python -m tools.ic7300dat check work\ic7300\7300_143.dat
.venv\Scripts\python -m tools.ic7300dat flash work\ic7300\7300_143.dat work\ic7300\7300_143.flash.bin
.venv\Scripts\python -m tools.ic7300dat split work\ic7300\7300_143.dat work\ic7300\split
```

`check` checks the lengths, the four MD5s and the packed (LZSS) contents (about 1 s). `flash` writes the
16 MiB flash image (`--sides ab` adds side B, `--active b` the mark that makes it the side in use).
`split` writes the parts. Everything they write is made from the firmware: keep it under `work\`. The
window takes the update file or the image as they are; `bootcheck` takes the image (make it first with `flash`).

### Make the initialised EEPROM (once)

From an empty EEPROM the IC-7300 boots to its main screen and writes its EEPROM. Make the flash image, boot it and
save the EEPROM (about 10 s together):

```powershell
.venv\Scripts\python -m tools.ic7300dat flash work\ic7300\7300_143.dat work\ic7300\7300_143.flash.bin
.venv\Scripts\python -m emu_unicorn.bootcheck work\ic7300\7300_143.flash.bin --eeprom empty --save-eeprom work\ic7300\eeprom_after_init.bin
```

### Run

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\ic7300\7300_143.dat --eeprom work\ic7300\eeprom_after_init.bin
```

After power-on the main screen
comes within a few seconds of emulated time. The front keys, the main dial, MULTI, TWIN PBT and AF
RF/SQL work with the mouse; holding POWER switches the radio off, pressing it again on. TRANSMIT and
TUNER are drawn and do nothing. The SD card image of Settings is `work\emu_gui7300_sd.img` (there are no
GPS items).

Check that a boot reaches the main screen without the window (prints counts and a hash of the RAM;
`--shot` writes PNGs):

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\ic7300\7300_143.flash.bin --eeprom work\ic7300\eeprom_after_init.bin --shot work\ic7300\boot
```

A correct start (1.43): `side (1 = A, 0 = B) ... 1`, `GPU words 10354`, `display configured: True`, and the `GR2`
picture shows `USB` and `FIL2` at the top, **14.100.00** in large digits, `VFO A`, and the S-meter and Po scales (the
red "TX" box at the top left does not mean transmitting, as on the IC-705).

### Tests

```powershell
.venv\Scripts\python -m unittest tests.test_ic7300dat tests.test_board7300 tests.test_radio_detect
$env:IC7300_EMU = "1"; .venv\Scripts\python -m unittest emu_unicorn.test_ic7300_sides
```

The first set needs no firmware (made-up update files; with your update file in `work\ic7300\` it is
checked too). The second uses the update file and the EEPROM image and switches A -> B -> A with the
firmware's own code and watchdog resets (about a minute on the development PC). It takes the EEPROM image made above.

### What is emulated and what is not (differences from section 8)

| Part of the IC-7300 | In the emulator |
| --- | --- |
| Main processor and stock firmware, display and touch panel, EEPROM, SD card | **Emulated** (the same models as for the IC-705) |
| Front unit (keys, dials, knobs, touch) | A model of how the firmware sees it (it sends back a status table). The numbers of EXIT and AUTO TUNE are what was left when the other keys were known; those marked [?] (the microphone's keys) are not checked (`emu_unicorn/gui_panels/ic7300.toml`, `emu_unicorn/radio.py`) |
| Receiver, transmitter, DSP / FPGA | **Not emulated.** Version queries of the DSP and others are answered with the version text read from your firmware (not kept in this repository) |
| The two CI-V lines | The characters sent come back; no other device is there |
| USB, LAN, speaker and other jacks | **Not emulated** |
| Transmitting | **Not present.** TRANSMIT and TUNER do nothing; the transmit request input stays "no request" |

### An update file with another program

`with_program` of `tools/ic7300dat` makes an update file from yours with another program of the same
length in place of Icom's (packed the same way, its checksum made again; everything else is your file as
it is). It is there so that the tool that builds a file for a radio and the emulator that runs it use the
same bytes from one step. How such a tool is used is described with that tool. Nothing in this
repository writes to a radio; whether to put a file on a radio is the user's own decision, at the user's
own risk ([NOTICE.md](NOTICE.md)).

### Not verified with the IC-7300

- Firmware versions other than 1.43.
- The front keys marked [?], the SD card copy menus, long runs.
- Running an update file made by `with_program` on a radio (not tried in this repository).

## 13. IC-9700

The emulator also runs the **stock firmware of the Icom IC-9700**: the same main processor (RZ/A1H) with the IC-9700's
wiring and models of the partners its firmware waits for (`tools/rza1h/board9700.py`, `emu_unicorn/board_run.py`,
`emu_unicorn/radio.py`).

### What you have to provide

| What | Where it comes from | Where it goes | Notes |
| --- | --- | --- | --- |
| **Main flash image** `work/ic9700/9700_150.flash.bin` | Prepared by you (see the box at the top of this README: the IC-9700 update files are obfuscated) | `work/ic9700/` | 16 MiB (16,777,216 bytes): the contents of the main serial flash as the CPU sees it at 0x18000000. Never commit it. |
| Initialised EEPROM image `work/ic9700/eeprom_after_init.bin` (256 KiB) | Made by you: one first boot in the emulator (below) | `work/ic9700/` | Derived from the firmware: keep it local. |

| Firmware | Status |
| --- | --- |
| Japanese version 1.50 | **Verified**: boots to the main screen; front keys and knobs, menus, power off and on, making its folders on the SD card. Development and tests used this version. |
| Japanese version 1.60 | **Boots to the main screen** (checked on 2026-12-28 with the present code). The first boot from an empty EEPROM, the main dial, the menu and set screens, the mode list, and power off and on worked as with 1.50. The SD card, the window and the tests below have **not been checked** with this version. |
| Other versions | **Not verified.** |

### Make the initialised EEPROM (once)

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\ic9700\9700_150.flash.bin --eeprom empty --steps 5000000000 --save-eeprom work\ic9700\eeprom_after_init.bin
```

This took about 10 s on the development PC. From an empty EEPROM the main screen comes after about 4.4 × 10⁹
instructions (later boots need only 3 × 10⁹).

### Run

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\ic9700\9700_150.flash.bin
.venv\Scripts\python -m emu_unicorn.bootcheck work\ic9700\9700_150.flash.bin --eeprom work\ic9700\eeprom_after_init.bin --shot work\ic9700\boot
```

A correct start (1.50 J): the `GR2` picture shows **145.000.00** in the upper half and **433.000.00**, dimmed, in the
lower one, each with `FM`, `FIL1`, `VFO A` and the S-meter and Po scales. `bootcheck` prints `GPU words 15185` (at
3 × 10⁹ instructions) and `display configured: True`. The red "TX" box at the top left does not mean transmitting, as
on the other radios.

### Tests

```powershell
.venv\Scripts\python -m unittest tests.test_board9700 tests.test_ether
.venv\Scripts\python -m emu_unicorn.bootcheck work\ic9700\9700_150.flash.bin --eeprom work\ic9700\eeprom_after_init.bin --save work\ic9700\snap_main.bin
$env:IC9700_EMU = "1"; .venv\Scripts\python -m unittest emu_unicorn.emutests.test_gps9700 emu_unicorn.emutests.test_lan9700
```

The first line needs no firmware. The second makes a snapshot of the main screen, and from it the third runs the
firmware with the models of a GPS receiver and of the wired LAN (about 20 s together).

### What is emulated and what is not (differences from section 8)

| Part of the IC-9700 | In the emulator |
| --- | --- |
| Main processor and stock firmware, display and touch panel, EEPROM, SD card | **Emulated** (the same models as for the IC-705) |
| Front unit (keys, dials, knobs, touch), the clock chip | Models of how the firmware sees them. Those marked [?] (the microphone's keys) are not checked |
| Sub-CPU, DSPs, FPGA | Models that only answer what starting and operating need. Version queries are answered with the version text read from your firmware (not kept in this repository). No signal processing |
| Receiver, the spectrum scope's picture, S-meter | **Not emulated.** The scope screen opens, but there is no data for its picture |
| GPS receiver (one connected to the [DATA] jack) | A stand-in, for tests only; the window has no items for it |
| Wired LAN | A model of the chip and a made-up network inside the emulator (`tools/rza1h/fakenet.py`), for tests only. **It is never connected to your PC's network** |
| CI-V, USB, speaker and other jacks | **Not emulated** |
| Transmitting | **Not present.** TRANSMIT is drawn only and does nothing; the transmit request inputs stay "no request" |

### Not verified with the IC-9700

- Firmware versions other than Japanese 1.50 and 1.60; with 1.60, anything beyond the table above (the SD card, the window, the tests, starting with an EEPROM made by 1.50).
- Screens of functions that need the partner chips or a signal (satellite, DV, DD and others).
- That it behaves as on a real radio over a long time.
