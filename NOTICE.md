# Notice / 表示

## Unofficial / 非公式

This project is not affiliated with, made, endorsed or supported by Icom Inc. "Icom", "アイコム" and
"IC-705" are trademarks or registered trademarks of Icom Inc. They are used only to identify the radio
whose firmware this emulator runs. "Renesas" and "RZ/A1H" are trademarks of Renesas Electronics
Corporation; "Arm" and "Cortex" of Arm Limited.

このプロジェクトは、アイコム株式会社とは関係がなく、同社が作ったもの、認めたもの、支援するものではありません。「Icom」「アイコム」「IC-705」はアイコム株式会社の商標または登録商標で、このエミュレーターが動かすファームウェアの無線機を示すためだけに使っています。「Renesas」「RZ/A1H」はルネサス エレクトロニクス株式会社の、「Arm」「Cortex」は Arm Limited の商標です。

## No firmware, no Icom material / ファームウェアと Icom の資料は入っていない

This repository contains no Icom firmware, no part of it, and nothing decoded or derived from it (no
flash or EEPROM images, snapshots, screenshots, fonts, pictures or tables), and no text or figures of
Icom's manuals. Users supply their own flash images. The emulator's models were written from the
public Renesas RZ/A1H hardware manual and from our own analysis of the firmware: running it in the
emulator and reading its program code (for example the drivers that talk to the sub-CPU and the DSPs).
Comments in the code describe what was found, with addresses; no code of the firmware is included.
Names of the front-panel keys follow the IC-705 instruction manual.

このリポジトリには、Icom のファームウェア、その一部、それを復号・展開したものやそこから作ったもの（フラッシュや EEPROM の像、スナップショット、画面の画像、フォント、絵、表）も、Icom の取扱説明書の文や図も入っていません。フラッシュの像は利用者が用意します。エミュレーターのモデルは、公開されている Renesas の RZ/A1H のハードウェアマニュアルと、私たち自身によるファームウェアの解析から書きました。解析には、エミュレーターの中でファームウェアを動かして見ることと、そのプログラムのコード（たとえばサブ CPU や DSP とやり取りするドライバー）を読むことが含まれます。分かったことは番地つきでコードのコメントに書いてありますが、ファームウェアのコードそのものは入っていません。前面のキーの名前は IC-705 の取扱説明書に合わせています。

## Firmware update files / 更新ファイル

Icom's firmware update files (`.dat`) are obfuscated and do not run in this emulator as they are. What
the emulator reads are the flash images after the obfuscation has been removed. Prepare the images
yourself, from an update file you obtained yourself. How to remove the obfuscation, and any tool for
it, are outside the scope of this project: they are not in this repository, and questions about them
will not be answered. Do not write or attach such methods, the firmware, or anything made from it in
Issues or Pull Requests; they will be deleted.

Icom の純正の更新ファイル（`.dat`）は難読化されており、そのままではこのエミュレーターで動きません。エミュレーターが読むのは、難読化を外した後のフラッシュの像です。像は、利用者が自分で入手した更新ファイルから、自分で用意してください。難読化を外す方法と道具は、このプロジェクトの範囲外です。このリポジトリには入っておらず、質問にも答えません。その方法、ファームウェア、そこから作った物を Issue や Pull Request に書いたり添付したりしないでください。見つけたら消します。

## No transmitting / 送信しない

The emulator has no radio part and no transmit control. It does not write to a real radio. Do not use
it to prepare firmware for a radio; this repository has no tool that reads or writes a firmware file.

エミュレーターに無線部は無く、送信の操作もありません。実機には書き込みません。無線機用のファームウェアを作るためには使わないでください。このリポジトリに、ファームウェアのファイルを読む道具も書く道具もありません。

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
ARMv7-A/R (DDI0406C), the OpenVG 1.1 specification (Khronos), the Icom IC-705 instruction manual
(key names only). Section and chapter numbers of these documents are cited in comments.
