# Notice / 表示

## Unofficial / 非公式

This project is not affiliated with, made, endorsed or supported by Icom Inc. "Icom", "アイコム",
"IC-705", "IC-7300" and "IC-9700" are trademarks or registered trademarks of Icom Inc. They are used only to
identify the radios whose firmware this emulator runs. "Renesas" and "RZ/A1H" are trademarks of Renesas Electronics
Corporation; "Arm" and "Cortex" of Arm Limited.

このプロジェクトは、アイコム株式会社とは関係がなく、同社が作ったもの、認めたもの、支援するものではありません。「Icom」「アイコム」「IC-705」「IC-7300」「IC-9700」はアイコム株式会社の商標または登録商標で、このエミュレーターが動かすファームウェアの無線機を示すためだけに使っています。「Renesas」「RZ/A1H」はルネサス エレクトロニクス株式会社の、「Arm」「Cortex」は Arm Limited の商標です。

## No firmware, no Icom material / ファームウェアと Icom の資料は入っていない

This repository contains no Icom firmware, no part of it, and nothing decoded or derived from it (no
flash or EEPROM images, snapshots, screenshots, fonts, pictures or tables), and no text or figures of
Icom's manuals. Users supply their own flash images. The emulator's models were written from the
public Renesas RZ/A1H hardware manual and from our own analysis of the firmware: running it in the
emulator and reading its program code (for example the drivers that talk to the sub-CPU and the DSPs).
Comments in the code describe what was found, with addresses; no code of the firmware is included.

The radios' fronts in the window are drawn by this program with plain shapes, from tables of positions and sizes
(`emu_unicorn/gui_panels/*.toml`). Those numbers were read by eye from the front-panel figures in the IC-705, IC-7300
and IC-9700 instruction manuals and scaled to the published dimensions; they were not measured on a radio. No figure,
photograph, logo or font of Icom's is included or traced. The key names are the manuals'.

このリポジトリには、Icom のファームウェア、その一部、それを復号・展開したものやそこから作ったもの（フラッシュや EEPROM の像、スナップショット、画面の画像、フォント、絵、表）も、Icom の取扱説明書の文や図も入っていません。フラッシュの像は利用者が用意します。エミュレーターのモデルは、公開されている Renesas の RZ/A1H のハードウェアマニュアルと、私たち自身によるファームウェアの解析から書きました。解析には、エミュレーターの中でファームウェアを動かして見ることと、そのプログラムのコード（たとえばサブ CPU や DSP とやり取りするドライバー）を読むことが含まれます。分かったことは番地つきでコードのコメントに書いてありますが、ファームウェアのコードそのものは入っていません。

ウィンドウの中の無線機の前面は、位置と大きさの表（`emu_unicorn/gui_panels/*.toml`）から、このプログラムが単純な図形で描きます。表の数字は、IC-705、IC-7300、IC-9700 の取扱説明書の前面パネルの図を目で読み、公表されている外形寸法に合わせたものです。実機を測ったものではありません。Icom の図、写真、ロゴ、フォントは入っておらず、なぞってもいません。キーの名前は取扱説明書に合わせています。

How this was looked for before publishing, and what such a search cannot show: `docs/checks/copyright.md` (in Japanese, with a
short summary in English). 公開の前にどう確かめたかと、その確かめでは分からないことは、`docs/checks/copyright.md` に書きました。

### Corrected on 2026-12-26 / 2026-12-26 に直したこと

Earlier versions of this repository (up to commit `ff15294`, still in its history) had a few short texts written in the
source that the IC-705's firmware compares or stores: the version numbers of the DSP and other partner chips and of the
sub-CPU, and the marks of a formatted EEPROM. They are no longer in the source: the version texts are read from the
user's own flash image when the emulator runs, and the EEPROM is made by the firmware itself from an empty one.
Those versions' notice also said that the window's IC-7300 panel was not drawn from the manual's figures; for the present
panels the paragraph above holds.

このリポジトリの前の版（コミット `ff15294` まで。履歴には残っています）では、IC-705 のファームウェアが比べたり書いたりする短い文字を、ソースに書いていました。DSP などの相手の部品とサブ CPU の版の番号、形式済みの EEPROM の印です。いまのソースには入っていません。版の文字は、エミュレーターが動くときに利用者のフラッシュの像から読み、EEPROM は、空の物からファームウェア自身が作ります。前の版のこの文書は、IC-7300 のパネルを取扱説明書の図から描いたものではないと書いていました。いまのパネルについては、上の段落のとおりです。

## Firmware update files / 更新ファイル

**IC-705 and IC-9700.** Icom's IC-705 and IC-9700 firmware update files (`.dat`) are obfuscated and do not run in this emulator as
they are. What the emulator reads are the flash images after the obfuscation has been removed. Prepare
the images yourself, from an update file you obtained yourself. How to remove the obfuscation, and any
tool for it, are outside the scope of this project: they are not in this repository, and questions about
them will not be answered.

**IC-7300.** The IC-7300 firmware update file is not obfuscated: its parts are stored as they are, packed
with LZSS. `tools/ic7300dat` reads an update file you obtained yourself from Icom (it checks its lengths
and checksums and unpacks it) and makes the flash image the emulator runs; the window also reads the
update file directly. Nothing in this repository downloads firmware, and no part of it is kept here:
the tools take everything from your own file when they run.

For all of them: do not write or attach methods of removing obfuscation, the firmware, or anything made
from it in Issues or Pull Requests; they will be deleted.

**IC-705 と IC-9700。** Icom の IC-705 と IC-9700 の純正の更新ファイル（`.dat`）は難読化されており、そのままではこのエミュレーターで動きません。エミュレーターが読むのは、難読化を外した後のフラッシュの像です。像は、利用者が自分で入手した更新ファイルから、自分で用意してください。難読化を外す方法と道具は、このプロジェクトの範囲外です。このリポジトリには入っておらず、質問にも答えません。

**IC-7300。** IC-7300 の更新ファイルは難読化されていません。中の部分は、LZSS で縮めてあるだけです。`tools/ic7300dat` は、利用者が Icom から自分で入手した更新ファイルを読み（長さとチェックサムを確かめて展開する）、エミュレーターが動かすフラッシュの像を作ります。ウィンドウは更新ファイルを直接読むこともできます。このリポジトリには、ファームウェアをダウンロードするものはなく、ファームウェアの一部も入っていません。道具は、動くときに、利用者のファイルからすべてを取ります。

どの機種でも：難読化を外す方法、ファームウェア、そこから作った物を Issue や Pull Request に書いたり添付したりしないでください。見つけたら消します。

## No transmitting, no writing to a radio / 送信しない、実機に書き込まない

The emulator has no radio part and no transmit control (the window draws TRANSMIT and TUNER
on the IC-7300 and TRANSMIT on the IC-9700, but they do nothing). It never talks to a real radio and never writes to one.

`tools/ic7300dat` has one step, `with_program`, that writes an IC-7300 update file: your own update file
with another program of the same length in place of Icom's (packed the same way, its checksum made again;
everything else is your file as it is). It is there so that the tool that builds a file for a radio and
the emulator use the same bytes. It changes nothing else: not the frequency ranges, the output power or
any other transmit setting, and not the firmware's own checks before transmitting. Nothing in this
repository writes to a radio; putting a file on a radio is the user's own decision, with the user's own
radio and firmware, at the user's own risk.

エミュレーターに無線部は無く、送信の操作もありません（ウィンドウは IC-7300 の TRANSMIT と TUNER、IC-9700 の TRANSMIT を描きますが、押しても何もしません）。実機と通信せず、実機には書き込みません。

`tools/ic7300dat` には、IC-7300 の更新ファイルを書く処理が 1 つだけあります（`with_program`）。利用者自身の更新ファイルの、Icom のプログラムの場所に、同じ長さの別のプログラムを入れます（同じ方式で縮め、チェックサムを付け直す。ほかの部分は利用者のファイルのまま）。無線機用のファイルを作る道具とエミュレーターが、同じバイトを使うためのものです。ほかには何も変えません。周波数の範囲、出力、そのほかの送信の設定も、送信の前のファームウェア自身の確かめも変えません。このリポジトリには、実機に書き込むものはありません。ファイルを無線機に入れるかどうかは、利用者が、自分の無線機と自分のファームウェアで、自分の責任で決めることです。

## No warranty / 無保証

Provided "as is", without warranty of any kind. / 現状のまま提供し、いかなる保証もしません。

## License / ライセンス

GPL-2.0-only for the whole repository (`LICENSE`). / リポジトリ全体が GPL-2.0-only（`LICENSE`）。

## Third-party components / 第三者の部品

| Component | License | How it is used |
| --- | --- | --- |
| Unicorn 2.1.4 (https://www.unicorn-engine.org/) | GPL-2.0 (QEMU parts under GPL-compatible licenses) | CPU emulator, from PyPI or built from source with the patches in `emu_unicorn/unicorn-patches/` (the patches are GPL-2.0-only). Not included in this repository. |
| Capstone | BSD-3-Clause | disassembly in diagnostics (PyPI) |
| dill | BSD-3-Clause | snapshots (PyPI) |
| NumPy | BSD-3-Clause | screen conversion (PyPI) |
| Pillow | MIT-CMU (HPND) | screen images, window (PyPI) |
| ziglang (Zig, with clang/LLVM) | MIT (Zig); Apache-2.0 with LLVM exception (LLVM) | compiler for the C parts, used as a tool (PyPI) |
| GNU GPL version 2 text | verbatim copying permitted | `emu_unicorn/COPYING`, copied from the Unicorn 2.1.4 source |

Documents used (not included): Renesas "RZ/A1H Group, RZ/A1M Group User's Manual: Hardware"
(R01UH0403EJ0700), Renesas application note R01AN5545EJ0100, Arm Architecture Reference Manual
ARMv7-A/R (DDI0406C), the OpenVG 1.1 specification (Khronos), the Icom IC-705, IC-7300 and IC-9700 instruction
manuals (key names, and the positions and sizes of the front-panel parts). Section and chapter numbers of these documents are cited in comments.
