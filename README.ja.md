# IC-705 / IC-7300 ファームウェア エミュレーター（非公式）

[English](README.md)

**Icom IC-705 の純正ファームウェア**を、PC 上で動かすエミュレーターです。主プロセッサー（Renesas RZ/A1H、Arm Cortex-A9）と周りのチップのモデルの上でファームウェアを起動し、無線機の画面をウィンドウに表示します。タッチとキーの操作を受け付け、スクリプトや試験からも動かせます。**受信部、送信部、Bluetooth、Wi-Fi、USB のエミュレーションは無く、GPS は入れた時刻と位置を返すだけの代わりのモデルです**。くわしくは [8 の表](#8-エミュレートするものしないもの)。**IC-7300 の純正ファームウェアも動かせます**（[12](#12-ic-7300)）。

**これは Icom の製品ではありません。** アイコム株式会社が作ったもの、認めたもの、支援するものではありません。「Icom」「アイコム」「IC-705」「IC-7300」はアイコム株式会社の商標です。ここでは、どの無線機のファームウェアを動かすかを示すためだけに使っています。[NOTICE.md](NOTICE.md) を見てください。

> **ファームウェアは入っていません。** このリポジトリには、Icom のファームウェア、取扱説明書、その他のファイルから写したものは入っていません。ファームウェアから作ったもの（フラッシュの像、EEPROM の像、スナップショット、画面の画像）は、コミットも配布もしないでください。

> **IC-705 では、エミュレーターが読むのは更新ファイルではなく、フラッシュの像です。** Icom の IC-705 の純正の更新ファイル（`.dat`）は難読化されており、そのままではこのエミュレーターで動きません。エミュレーターが読むのは、難読化を外した後のフラッシュの像です。像は、利用者が自分で入手した更新ファイルから、自分で用意してください。難読化を外す方法と道具は、このプロジェクトの範囲外です。このリポジトリには入っておらず、質問にも答えません。その方法、ファームウェア、そこから作った物を Issue や Pull Request に書いたり添付したりしないでください。見つけたら消します。

> **IC-7300 の更新ファイルは難読化されていません。** エミュレーターは、利用者が Icom から自分で入手した IC-7300 の更新ファイルをそのまま読むか、`tools/ic7300dat` でフラッシュの像にして読みます（12）。このリポジトリは更新ファイルを取りに行かず、ファームウェアの一部も入っていません。

## 1. 利用者が用意するもの

最初にここを読んでください。これらが無いと、エミュレーターは何もできません。1〜11 は IC-705 の説明です。IC-7300 は 12 を見てください。下のファイル名は、この README のコマンドが日本語版 1.40 で使う名前です。ほかの版では、自分で名前を付けて（例：`work/705E141.flash.bin`）コマンドに渡してください。

| もの | 入手元 | 置き場所 | 注意 |
| --- | --- | --- | --- |
| **主フラッシュの像** `work/705J140.flash.bin` | 利用者が用意する（上の囲み） | `work/` | 16 MiB（16,777,216 バイト）：無線機の主シリアルフラッシュの中身を、CPU が 0x18000000 に見る形で。プログラムは、ファームウェアがそこに置く形のまま。コミットしない |
| **シリアルフラッシュの像** `work/705J140/part_a.img` | 利用者が用意する | `work/705J140/` | 2 MiB（2,097,152 バイト）：RSPI チャネル 4 の 2 つめのシリアルフラッシュ（`--spi4`）の中身。ファームウェアが起動のときに読む。コミットしない |
| **初期化済みの EEPROM の像** `work/eeprom_after_init.bin`（256 KiB） | エミュレーターで 1 回、初回の起動をして利用者が作る（下の 4） | `work/` | 初回起動の初期化の後の、無線機の設定の記憶。ファームウェアから作ったもの。手元だけに置く |
| Windows 10/11 x64、Python 3.14 | python.org | | ほかの OS は試していない（「未確認のこと」） |
| Python のパッケージ | PyPI（`requirements.txt`） | `.venv/` | Unicorn、Capstone、dill、NumPy、Pillow、ziglang（C の部品を初回に組み立てるコンパイラー） |
| 任意：**サブ CPU のフラッシュの像** `work/subcpu_flash.bin` | 利用者が用意する（上の像と同じ） | `work/` | 64 KiB（65,536 バイト）：無線機のサブ CPU（STM32L051。前面パネルと電源を受け持つ）のフラッシュの中身を、そのチップが 0x08000000 に見る形で（先頭が割り込みベクターの表）。サブ CPU の本物のファームウェアを動かすときだけ使います（5 の「本物のサブ CPU」）。**無くても、これまでどおり動きます**（サブ CPU はモデルが代わりをします）。コミットしないでください。 |
| 任意：Visual Studio 2022（「C++ によるデスクトップ開発」。clang で組むなら「C++ Clang tools for Windows」も）、Git | Microsoft | | 速い、直した Unicorn を作るときだけ（6） |

### ファームウェアの版

| ファームウェア | 状態 |
| --- | --- |
| 日本語版 1.40 | **確認済み**：電源投入からメイン画面、周波数の表示、メニュー、SD カード、GPS、音の出入り（8）。開発と試験は、すべてこの版で行った |
| 海外版（英語版）1.41 | **メイン画面まで起動する**（2026-12-06 に確かめた）。初回の起動（4。この版の像で）で EEPROM が初期化され、`bootcheck` で 1.40 J と同じメイン画面と同じ数が出る（5 の「正しく起動したときの見え方」）。メニュー、SD カード、GPS、ウィンドウなどは、この版では**確かめていない**。7 の試験は 1.40 J のファイルでだけ走る |
| ほかの海外版 | **未確認**。試していない |
| ほかの日本語版 | **未確認**。試していない |

**ほかの版。** `--formatted-eeprom` は、写す欄をプログラムの中の並びから探します（`emu_unicorn/run.py` の `eeprom_fields`）。そのため、特定の版には縛られません。ただし、`emu_unicorn/bootcheck.py` が読む RAM の番地（警告の旗、周波数）や、`tools/rza1h/peers.py`・`tools/rza1h/machine.py` のコメントと確かめにあるコードと RAM の番地は、1.40 J で見つけた物です。1.41 E では起動の確認で同じ値が出ましたが、ほかの版は**分かりません**。起動しない版は、`emu_unicorn.run` を `--steps` を増やしながら走らせて、どこで止まるか・回り続けるかを見てください。

### Icom の条件

ファームウェアは Icom の物です。Icom のダウンロードのページの条件を自分で読み、それに従ってください。**このプロジェクトは、その条件がエミュレーターでファームウェアを動かすことを認めているかどうかを確かめていません。** それは利用者自身の責任です。

日本語版と海外版の違い（周波数の範囲、メニュー、言語など）は、ここでは調べていません。このリポジトリには、無線機の周波数の範囲や送信に関わることを変えるものはありません。

## 2. 入れる

```powershell
git clone <このリポジトリ> ic705-emulator
cd ic705-emulator
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

C の部品（`emu_unicorn/cfast/*.c`、`tools/rza1h/c/rzabus.c`）を `ziglang` で組み立てます（約 10 秒。エミュレーターも初めて使うときに組み立てますが、7 の試験は、これが無いと 19 件を飛ばします）。

```powershell
.venv\Scripts\python -c "from tools.rza1h import rzabus; from emu_unicorn.cfast import cexc, cslice; rzabus.build(); cexc.build(); cslice.build()"
```

組み立てられないときは、1 行の知らせを出して Python の版で動きます（ずっと遅い）。

## 3. 像を置く

用意した 2 つの像（1）を、下のコマンドが使う場所に置きます。

```
work\705J140.flash.bin          主フラッシュの像、16 MiB
work\705J140\part_a.img          シリアルフラッシュの像、2 MiB
```

ほかの名前でもかまいません。どのコマンドも、パスを引数で受け取ります。`work\` は `.gitignore` に入っています。

## 4. 初期化済みの EEPROM を作る（1 回だけ）

新しい無線機の EEPROM は空で、ファームウェアが初回の起動で中身を書きます。エミュレーターでも同じことをします。EEPROM が形式済みであることを示す数個の欄（実行時に、利用者のフラッシュの像の中のプログラムから写す。`--formatted-eeprom`）から始め、初回の起動を走らせて、EEPROM を保存します。

```powershell
.venv\Scripts\python -m emu_unicorn.run work\705J140.flash.bin --spi4 work\705J140\part_a.img --formatted-eeprom --steps 3600000000 --save-eeprom work\eeprom_after_init.bin
```

機械の Python の版（診断用の走らせ方）で 36 億命令を走らせるので、開発の PC で約 4 分かかりました（11：1.40 J で 4 分 11 秒、1.41 E で 3 分 54 秒）。終わりに CPU の状態を表示します。

EEPROM は、動かす版の像で作ってください。版を替えたら作り直してください。ファームウェアは、別の版が作った EEPROM を受け付けません（試した：1.40 J で作った EEPROM では、1.41 E は起動の途中で止まる）。英語版 1.41 の例：

```powershell
.venv\Scripts\python -m emu_unicorn.run work\705E141.flash.bin --spi4 work\705E141\part_a.img --formatted-eeprom --steps 3600000000 --save-eeprom work\eeprom_705E141.bin
.venv\Scripts\python -m emu_unicorn.gui work\705E141.flash.bin --spi4 work\705E141\part_a.img --eeprom work\eeprom_705E141.bin
```

## 5. 動かす

ウィンドウ（画面、キー、ツマミ。クリック＝タッチ）：

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\705J140.flash.bin --spi4 work\705J140\part_a.img --eeprom work\eeprom_after_init.bin
```

ウィンドウは、渡したファイルがどの無線機の物か（IC-705 か IC-7300 のフラッシュの像か、IC-7300 の更新ファイルか）を、ファイルの形から見分けます（`tools/rza1h/radio_detect.py`。見分けられないときは `--radio ic705` か `--radio ic7300` で選ぶ）。エミュレーターの時間で約 6 秒で、メイン画面まで起動します。左上の赤い枠の「TX」はファームウェア自身が描く表示で、実機でも受信中に同じ枠が出ていました（意味は未確認）。何かを送信しているという意味ではありません。ウィンドウの上の「Settings」メニューで選べること：速さ（Speed: 1x、または fastest）、エミュレートした GPS の時刻と位置、SD カードの像、無線機の設定を次の起動まで残すこと。

ウィンドウなしで、起動がメイン画面まで進むかを確かめる（周波数、数、警告を表示。`--shot` で PNG を書く）：

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\705J140.flash.bin --eeprom work\eeprom_after_init.bin --spi4 work\705J140\part_a.img --at 3600000000 --at 5100000000 --shot work\shot
```

### 本物のサブ CPU（任意）

ふだんは、サブ CPU（前面パネルと電源スイッチの裏のチップ）は、メインのファームウェアからの見え方を真似たモデルです。起動とキーの受け付けには、これで足ります。サブ CPU のフラッシュの像（1）があれば、代わりにサブ CPU 自身のファームウェアを、そのチップのモデル（Cortex-M0+ と、そのコードが使う周辺）の上で動かし、実機と同じようにメイン CPU とつなげます。キーは、サブ CPU の A/D のキーの分圧を通ります。像が無ければ何も変わらず、モデルを使います。

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\705J140.flash.bin --spi4 work\705J140\part_a.img --eeprom work\eeprom_after_init.bin --subcpu
```

`--subcpu` は `work\subcpu_flash.bin` を使います（後ろにパスを書けば、そのファイル）。電源の入っていない状態からの起動では、2 つの CPU を電源投入から一緒に動かします。`--sub-switch` を付けると、モデルで起動して、メイン画面で本物のサブ CPU に入れ替えます（速い。ただし起動のときのやり取りはモデルのもの）。両方で起動した状態を `--load` 用に保存するには（約 15 秒）：

```powershell
.venv\Scripts\python -m emu_unicorn.sublink work\705J140.flash.bin --spi4 work\705J140\part_a.img --eeprom work\eeprom_after_init.bin --save work\snap_main_sub.bin
```

私たちが知っているサブ CPU のファームウェアは、海外版の更新ファイルに入っているもの（1.20-E00）だけです。日本語版の更新ファイルには入っていません（日本語版の無線機のサブ CPU は、自分のファームウェアを持ったままです）。日本語版のメインのファームウェアは、版の 5 文字目が「J」のサブ CPU しか受け付けないので、つなぎの部分がメインに「1.20-J00」と渡します（`--sub-letter none` で、サブ CPU が送るとおりに渡します）。サービス（`emu_unicorn/service.py`）では、`boot` に `"subcpu": true` か像のパスを書くか、環境変数 `IC705_SUBCPU` を使います。

### SD カード

無線機の SD カードは、像のファイルです。ウィンドウでは、Settings の「SD card in the slot」で `work\emu_gui_sd.img` を使います。無ければ、次に電源を入れたときに作ります（4 GiB の FAT32 のカード。このプログラムが形式を作る。疎なファイルなので、NTFS のディスクでは書くまで数 MB しか取らない）。ウィンドウを使わないときは、`emu_unicorn.run` の `--sd <ファイル>` で、好きなファイル名で同じことをします。Settings の「Copy opening pictures (.bmp) from a folder to the card...」は、絵を `IC-705/OpeningPicture` に写します。ほかのファイルは、どのエミュレーターもカードを使っていないときに、像の道具で出し入れします。

```powershell
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img put <PC のフォルダーかファイル> IC-705/<フォルダー>
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img ls
.venv\Scripts\python -m tools.rza1h.fat32 work\emu_gui_sd.img get <カードの中のパス> <PC のフォルダー>
```

（`put` は、像が無ければ作って形式を作ります。フォルダーは、そのフォルダーの名前ごと写します。）像は本物の SD カードではありません。このプログラムで、カードに書き出したり、カードから取り込んだりはできません。

### GPS と PC の位置情報

エミュレートした GPS 受信機は、Settings で選んだ時刻と位置を返します。時刻は PC の時計か決まった時刻、位置は手で入れた値か「GPS position = this PC's location (Windows)」です。最後のものを選ぶと、ウィンドウは Windows PowerShell を 1 回走らせ（`System.Device.Location.GeoCoordinateWatcher`、`emu_unicorn/gui.py` の `PC_LOCATION`）、Windows が返す緯度と経度だけを読みます（Windows がどう求めるかは、Windows の位置情報の設定による）。エミュレーターはそれをメモリーに持って、エミュレートした GPS に渡すだけです。設定のファイルには書きません（`work\emu_gui.json` に残るのは手で入れた位置だけ）。どこにも送りません。このリポジトリには、ネットワークにつなぐコードはありません。ただし、エミュレートした無線機そのものが、実機と同じように最後の位置を自分の記憶（EEPROM の像、`work\` のスナップショット）に残すかもしれません。これは確かめていません。

### 正しく起動したときの見え方

日本語版 1.40 の像（英語版 1.41 も起動の確認では同じだった）、初期化済みの EEPROM、ウィンドウの Settings メニューで「Speed: 1x」を選んだとき：電源を入れてから数秒は画面が暗く、約 6 秒後（エミュレーターの時間。`bootcheck` では約 23 億命令）に周波数が出ます。約 13 秒後（51 億命令）のメイン画面には、上に `USB`、`FIL2`、`P.AMP1`、`AGC-M`、大きな数字で周波数 **14.100.00**、その右に `VFO A` とメモリーのチャンネル、下に S メーターの目盛り（S 1〜9、赤で +20／+40／+60 dB）と Po の目盛り（0〜100 %、10W）、右上に GPS の衛星の印と時計、左上に赤い枠の「TX」が出ます。警告ウィンドウは出ません。`bootcheck` は `frequency BCD ... 0014100000`、`warning flags ... 00000000 (no warning windows)`、GPU の数 36 億命令で `12927`、51 億命令で `13664` を表示します。像が正しくないと、たいていは早くに止まる（`STOPPED: stalled ...`）、警告ウィンドウが出る、これらの数が違う、のどれかになります。

スクリプトや試験からは、別のプロセスとして、1 行に 1 つの JSON のコマンドで動かせます（`emu_unicorn/service.py`：起動、キー、タッチ、画面、実行、音の入力、GPS）。

## 6. 任意：速い、直した Unicorn

`emu_unicorn/unicorn-patches/` に、Unicorn 2.1.4 への直し 0002〜0008 があります（store の速い道、命令ごとのフックなしで正確な命令数、VFP の直しなど。それぞれの説明は [README](emu_unicorn/unicorn-patches/README.md)）。これを当てるとずっと速くなります。また、1 つの動きはこれを当てたときだけ正しくなります。PyPI の Unicorn では VFP の命令が例外にならないため、ファームウェアのスレッドが VFP のレジスタを共有してしまいます（直し 0007）。ふだん使うなら、直した DLL を作ってください（Unicorn のソースのダウンロードは約 28 MB）。

```powershell
git clone --depth 1 --branch 2.1.4 https://github.com/unicorn-engine/unicorn.git work\unicorn\src
cd work\unicorn\src
$p = "..\..\..\emu_unicorn\unicorn-patches"
git apply --ignore-whitespace "$p\0002-write-fast-path-except-pages-with-code.patch" "$p\0003-flush-translated-blocks-when-a-memory-hook-is-added.patch" "$p\0004-contextidr-flush-only-when-the-asid-changes.patch" "$p\0005-count-compiled-into-the-translated-code.patch" "$p\0006-stop-taken-in-the-slow-path-not-after-every-access.patch" "$p\0007-vfp-undef-when-cpacr-denies-cp10.patch" "$p\0008-count-per-block.patch"
cd ..\..\..
copy emu_unicorn\unicorn-patches\build.bat work\unicorn\
work\unicorn\build.bat patched
```

できた `work\unicorn\patched\unicorn.dll` は自動で使われます（`emu_unicorn/unicorn_select.py`。`IC705_UNICORN=pip` で PyPI の版に固定）。`build.bat` は最後に `unicorn.o` のシンボリックリンクのエラーで終わりますが、害はありません。DLL はその前にできています。`work\unicorn\src` の中で組み立ててください（直しの README）。プロファイルを使う組み立て（`pgo-gen`、`clang-pgo-gen`）は、このリポジトリに無い学習の場面が要ります。ふつうの組み立てを使ってください。

## 7. 試験

エミュレーターの試験の一部は、メイン画面のスナップショットから始めます。1 回だけ作ってください（約 40 秒。ファームウェアから作ったものなので手元だけに置く）。

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck work\705J140.flash.bin --eeprom work\eeprom_after_init.bin --spi4 work\705J140\part_a.img --at 5100000000 --save work\snap_main_now.bin
```

そのあと：

```powershell
.venv\Scripts\python -m unittest discover -s tests -t .
.venv\Scripts\python -m unittest discover -s emu_unicorn -t .
```

1 つめはファームウェアが要りません（周辺のモデル、DMA、SD カード、画面、GPU、IC-7300 の更新ファイルの道具）。IC-7300 の試験は 12 を見てください。2 つめは、3、4 のファイルとスナップショットがあればファームウェアを走らせ、無ければその試験を飛ばします。一部は直した Unicorn（6）が要り、PyPI の版では飛ばされます。

## 8. エミュレートするもの、しないもの

これは無線機の**制御のコンピューターと画面**のエミュレーターで、無線機そのもののエミュレーターではありません。電波やケーブルで受信・送信・外とのやり取りをする部分は、無いか、簡単な代わりに置き換えています。

| IC-705 の部分 | エミュレーターでは |
| --- | --- |
| 主プロセッサー（RZ/A1H、Cortex-A9）と純正ファームウェア | **エミュレートする**（Unicorn の CPU と、チップ内の周辺機能のモデル） |
| 画面（480 × 272）とタッチパネル | **エミュレートする**：ウィンドウに画面を出す。クリックがタッチ |
| 前面のキー、メインダイヤル、ツマミ | **エミュレートする**（ウィンドウのボタン、マウスのドラッグとホイール） |
| EEPROM（無線機の設定） | **エミュレートする**。選べば次の起動まで残す |
| SD カードのスロット | **エミュレートする**（FAT32 の像のファイル）：無線機がカードを認識し、ファイルを読み書きする。オープニング画像（SET > SD カード）をカードから読み込めた |
| GPS 受信機 | **代わりのモデルだけ**：衛星からの受信は無い。利用者が入れた時刻と位置（または PC の時計と Windows の位置情報）をファームウェアに送るモデル |
| **受信部**（RF、ミキサー、復調、実際の信号による S メーター） | **エミュレートしない**。信号は受からない。ファームウェアの受信音の入り口に、ファイルから音のサンプルを入れることはできる |
| **送信部**（PTT、送信出力、変調、アンテナ） | **エミュレートせず、機能も無い**。PTT も送信の操作も無く、何も送信しない。ファームウェアが送り出す音は、ファイルに記録するだけ |
| DSP／FPGA の信号処理 | **エミュレートしない**。起動に要るやり取り（版の問い合わせなど）に答えるだけ |
| サブ CPU（前面パネル、電源） | ファームウェアからの見え方のモデルに置き換え（起動とキーの受け付けに足りる分）。電池と充電の状態は決まった値。**任意**：利用者が用意したサブ CPU のフラッシュの像があれば、代わりにサブ CPU 自身のファームウェアを、そのチップ（STM32L051）のモデルの上で動かす（5 の「本物のサブ CPU」） |
| **Bluetooth** | **エミュレートしない** |
| **無線 LAN（Wi-Fi）** | **エミュレートしない** |
| **USB**（音声、シリアル、USB の CI-V）と **CI-V** の端子 | **エミュレートしない** |
| スピーカー、マイク、ヘッドホンなどの端子 | **エミュレートしない**。音はサンプルのファイルでだけ出し入れする |
| ファームウェアの更新、実機への書き込み | **できない**。実機とは通信せず、実機に書き込まない。IC-705 のファームウェアのファイルを読む道具も書く道具も無い（IC-7300 の更新ファイルの道具は 12） |

時間は近似です。開発の PC で、直した Unicorn では実時間の約 1.3〜1.5 倍の速さで動きました（ウィンドウの「Settings」メニューで「Speed: 1x」を選ぶと、実時間の 1 倍に抑えられます）。PyPI の Unicorn では何倍も遅くなります。スナップショットで機械全体を保存し、後で続きから動かせます。

実機との違い：周辺のモデルは、公開されている RZ/A1H のハードウェアマニュアルと、私たち自身によるファームウェアの解析（エミュレーターの中で動かして見ること、プログラムのコード、たとえばサブ CPU や DSP とやり取りするドライバーを読むこと。コメントに番地を書いてある。ファームウェアのコードそのものは入っていない）から作りました。資料の無いハードウェア（たとえば GPU のレジスタ、サブ CPU のメッセージ）は、ファームウェアの使い方に合わせたモデルで、ほかの使い方では違うかもしれません。受信した信号、送信、上の無いモジュールが要る画面は、何も答えないときにファームウェアが出す表示になります。

コードのコメントについて：このリポジトリは、より大きな非公開のプロジェクトから切り出しました。コメントには、そのプロジェクトの作業の番号（`C-2.2-12`、`T-1`、`MODEL_VERSION 13`、「stage B」など）が残っており、一部は内部の記録（`notes/…`）を指しています。その記録と作業の記録は、このリポジトリには入っていません。番号は経緯として残したもので、コードはそれに依存しません。スナップショットのファイルの印 `ic705-cleanroom-snapshot/1` と、`compare` の記録の `oracle` の欄は、元のプロジェクトの名前を含みますが、ファイルの互換のために変えずに残しています。

## 9. 未確認のこと

- 日本語版 1.40 と英語版 1.41 以外のファームウェア。1.41 では、メイン画面までの起動より先のこと（1）
- Icom のファームウェアのダウンロードの条件が、エミュレーターでの利用を認めているか（1）
- Windows 11 x64 以外の OS、3.14 以外の Python
- 無線機のすべての機能が実機と同じに動くこと
- IC-7300 については 12 の「IC-7300 で未確認のこと」

## 10. ライセンス

リポジトリ全体が **GNU 一般公衆利用許諾書 第 2 版のみ**（GPL-2.0-only）です。[LICENSE](LICENSE) を見てください（同じ全文が `emu_unicorn/COPYING` にもある）。`emu_unicorn/` は CPU エミュレーター Unicorn（GPL-2.0）とリンクするため GPL-2.0 でなければならず、残りも同じライセンスにして、全体を 1 つのライセンスにそろえました。第三者の部品：[NOTICE.md](NOTICE.md)。

いかなる保証もありません。自分の責任で使ってください。

## 11. きれいな clone での確認

2026-12-06 に、このリポジトリを空のフォルダーに clone し、日本語版 1.40 と英語版 1.41 の像（このリポジトリの外で前もって用意した物）を `work\` に置きました。Windows 11 x64、Python 3.14.3、`requirements.txt` と同じ版のパッケージです（その版の入った既存の環境を使い、`pip install` そのものは繰り返していません）。手順は書いてあるとおりに行いました。

| 手順 | 結果 |
| --- | --- |
| 2. C の部品の組み立て | OK、約 10 秒 |
| 7. `tests` | 90 件 OK |
| 4. EEPROM のための初回の起動、1.40 J | OK：36 億命令まで進む。256 KiB のうち 14,905 バイトが 0xFF 以外。4 分 11 秒 |
| 4. EEPROM のための初回の起動、1.41 E | OK：同じ。3 分 54 秒 |
| 5. `bootcheck`（51 億命令まで）、1.40 J | メイン画面、14.100.00、警告ウィンドウなし、GPU の数 12,927／13,664。38 秒（直した Unicorn） |
| 5. `bootcheck`（51 億命令まで）、1.41 E | 同じ。43 秒 |
| 7. `emu_unicorn`、PyPI の Unicorn | 37 件 OK、11 件は飛ばし（直した Unicorn が要る）、3.5 分 |
| 7. `emu_unicorn`、直した Unicorn | 37 件 OK、飛ばしなし、3 分。DLL は、同じ直し 0002〜0008 から以前に作った物。6 の組み立ては、きれいなフォルダーでは繰り返していない |
| 5. ウィンドウ（`emu_unicorn.gui`）、1.40 J | 起動し、20 秒間エラーなしで動いた（画面の絵は目で確かめていない）。同じ日の前のきれいな clone で、ウィンドウのコードは同じ |
| ウィンドウのダイヤル、1.40 J | 本物のウィンドウで、MAIN DIAL と MULTI をマウスの出来事（押す、つまみの周りをドラッグ、離す。Tk 経由で送った）で回した。周波数は 14.100.000 → 14.100.300 → 14.100.010（ドラッグは段に丸める）、MULTI で 14.105.000。同じ日で、ウィンドウとダイヤルのコードは同じ |

確かめていないこと：1.41 E でのウィンドウ、メニュー、SD カード、GPS。空の環境からの `pip install`。きれいなフォルダーでの、直した Unicorn の組み立て（6）。

## 12. IC-7300

**Icom IC-7300 の純正ファームウェア**も動かせます。同じ主プロセッサー（RZ/A1H）の上に、IC-7300 の配線と、ファームウェアが待つ相手のモデルを置いたものです（`tools/rza1h/board7300.py`、`emu_unicorn/run7300.py`）。

### 用意するもの

| もの | 入手元 | 置き場所 | 注意 |
| --- | --- | --- | --- |
| **IC-7300 の更新ファイル** `work/ic7300/7300_143.dat` | 利用者が Icom のページから自分で入手する。このリポジトリは取りに行かない | `work/ic7300/` | 難読化されていない。エミュレーターはそのまま読む。コミットしない |
| 初期化済みの EEPROM の像 `work/ic7300/eeprom_after_init.bin`（64 KiB） | エミュレーターで 1 回、初回の起動をして利用者が作る（下） | `work/ic7300/` | ファームウェアから作ったもの。手元だけに置く |

IC-705 のような 2 つめのシリアルフラッシュの像や、サブ CPU の像は要りません。

| ファームウェア | 状態 |
| --- | --- |
| 1.43 | **確認済み**：電源投入からメイン画面、前面のキーとダイヤル、メニュー、電源の切り入れ、A/B 面の切り替え（12 の試験） |
| ほかの版 | **未確認**。`emu_unicorn/run7300.py` と `bootcheck7300.py` の番地は 1.43 で見つけた物 |

### 更新ファイルの道具

```powershell
.venv\Scripts\python -m tools.ic7300dat check work\ic7300\7300_143.dat
.venv\Scripts\python -m tools.ic7300dat flash work\ic7300\7300_143.dat work\ic7300\7300_143.flash.bin
.venv\Scripts\python -m tools.ic7300dat split work\ic7300\7300_143.dat work\ic7300\split
```

`check` は長さ、4 つの MD5、縮めた中身（LZSS）を確かめます（約 1 秒）。`flash` は 16 MiB のフラッシュの像を作ります（`--sides ab` で B 面も、`--active b` で B 面を使う印も書く）。`split` は中身を分けて書き出します。どれも、書くものはファームウェアから作ったものです。`work\` の外に置かないでください。エミュレーターのコマンドとウィンドウは、更新ファイルも像もそのまま受け取ります。

### 初回の起動で EEPROM を作る（1 回だけ）

IC-7300 は、空の EEPROM から初回の起動でメイン画面まで進み、EEPROM を書きます。それを保存します（約 10 秒）。

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck7300 work\ic7300\7300_143.dat --save-eeprom work\ic7300\eeprom_after_init.bin
```

### 動かす

```powershell
.venv\Scripts\python -m emu_unicorn.gui work\ic7300\7300_143.dat --eeprom work\ic7300\eeprom_after_init.bin
```

ウィンドウは、渡したファイルが IC-7300 の物であることを、ファイルの形から見分けます（5）。電源を入れると、エミュレーターの時間で数秒でメイン画面になります。前面のキー、メインダイヤル、MULTI、TWIN PBT、AF RF/SQL はマウスで操作でき、POWER の長押しで電源が切れ、もう一度押すと入ります。TRANSMIT と TUNER は描いてあるだけで、押しても何もしません。Settings の SD カードの像は `work\emu_gui7300_sd.img` です（GPS の項目はありません）。

ウィンドウなしで、メイン画面まで進むかを確かめる（数と RAM のハッシュを表示。`--shot` で PNG を書く）：

```powershell
.venv\Scripts\python -m emu_unicorn.bootcheck7300 work\ic7300\7300_143.dat --eeprom work\ic7300\eeprom_after_init.bin --shot work\ic7300\boot
```

正しく起動したとき（1.43）：`main loop passes` と `key scans` が数千、`GPU words 9874`、`front unit frames from the program 6`、`side flag ... 1 (1 = A, 0 = B)` が出て、`GR2` の絵は上に `USB`、`FIL2`、大きな数字で **14.100.00**、`VFO A`、S メーターと Po の目盛りです（左上の赤い枠の「TX」は IC-705 と同じく、送信の意味ではありません）。

### 試験

```powershell
.venv\Scripts\python -m unittest tests.test_ic7300dat tests.test_board7300 tests.test_radio_detect
$env:IC7300_EMU = "1"; .venv\Scripts\python -m unittest emu_unicorn.test_ic7300_sides
```

1 つめはファームウェアが要りません（作り物の更新ファイル。`work\ic7300\` に利用者の更新ファイルがあれば、それも確かめる）。2 つめは更新ファイルと EEPROM の像を使い、A 面 → B 面 → A 面の切り替えを、ファームウェア自身の処理とウォッチドッグのリセットで行います（開発の PC で約 1 分）。

### エミュレートするもの、しないもの（8 との違い）

| IC-7300 の部分 | エミュレーターでは |
| --- | --- |
| 主プロセッサーと純正ファームウェア、画面とタッチパネル、EEPROM、SD カード | **エミュレートする**（IC-705 と同じモデル） |
| 前面のユニット（キー、ダイヤル、ツマミ、タッチ） | ファームウェアからの見え方のモデル（状態の表を送り返す）。キーのいくつかは働きを確かめていない（`emu_unicorn/gui_ic7300.py` の [?]） |
| 受信部、送信部、DSP／FPGA | **エミュレートしない**。DSP などの版の問い合わせには、利用者のファームウェアの中の版の文字を読んで答える（このリポジトリには入れていない） |
| CI-V の 2 本の線 | 送った字が返ってくるだけ。ほかの機器は無い |
| USB、LAN、スピーカーなどの端子 | **エミュレートしない** |
| 送信 | **機能が無い**。TRANSMIT と TUNER は何もしない。送信を頼む入力の線は「頼まない」のまま |

### 別のプログラムを入れた更新ファイル

`tools/ic7300dat` の `with_program` は、利用者の更新ファイルの Icom のプログラムの場所に、同じ長さの別のプログラムを入れた更新ファイルを作ります（同じ方式で縮め、チェックサムを付け直す。ほかの部分は利用者のファイルのまま）。無線機用のファイルを作る道具と、それを動かすエミュレーターが、同じ 1 つの処理で同じバイトを使うためのものです。これを使う道具の使い方は、その道具の説明を見てください。このリポジトリには、実機に書き込むものはありません。ファイルを無線機に入れるかどうかは、利用者が自分の責任で決めます（[NOTICE.md](NOTICE.md)）。

### IC-7300 で未確認のこと

- 1.43 以外のファームウェア
- 前面のキーのうち [?] の印のもの、SD カードの出し入れのメニュー、長い時間動かしたとき
- `with_program` で作った更新ファイルを、実機で動かすこと（このリポジトリでは試していない）
