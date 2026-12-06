# License: the choice and the options that were considered / ライセンス：決めたことと、比べた案

**Decided on 2026-12-06 by the owner: option A, GPL-2.0-only for the whole repository** (`LICENSE`).
The options below are kept as the record of the choice.

**2026-12-06 に持ち主が決めた：案 A、リポジトリ全体を GPL-2.0-only**（`LICENSE`）。以下は、選んだときの記録として残す。


`emu_unicorn/` must stay **GPL-2.0-only**: it links Unicorn (GPL-2.0) and the Unicorn patches are
derived from Unicorn. The choice is about the rest: `tools/rza1h/` (the peripheral models, Python and C),
`tests/`, and the documents.

`emu_unicorn/` は **GPL-2.0-only** のまま（Unicorn とリンクし、直しは Unicorn の派生物）。決めるのは残りの部分です。

| Option | What it means | Effect |
| --- | --- | --- |
| **A. GPL-2.0-only for the whole repository** | one `LICENSE` (the same text as `emu_unicorn/COPYING`) at the top | Simplest and consistent: anyone who redistributes any part must give source under GPL-2.0. Nobody can reuse the models in closed software. `tests/test_license_boundary.py` is still useful but no longer needed for licensing. |
| **B. MIT (or BSD-2/Apache-2.0) for `tools/` and `tests/`, GPL-2.0-only for `emu_unicorn/`** | the split the original project used | The peripheral models and the program-image reader can be reused under a permissive license, for example with another CPU emulator. The boundary test keeps GPL code out of them. Two licenses to explain. Apache-2.0 adds an explicit patent grant and a NOTICE requirement; MIT is shorter. |
| **C. GPL-2.0-or-later for the new code** | allows GPLv3 users to combine it | Unicorn itself is GPL-2.0 (QEMU parts mostly "or later"), so the combined program stays GPL-2.0; "or later" only matters for parts used without Unicorn. |

日本語の要約：A は全体を GPL-2.0-only にする（いちばん単純。周辺モデルも閉じたソフトには使えない）。B は `tools/` と `tests/` を MIT など寛容なライセンスにする（元のプロジェクトと同じ分け方。モデルを別の CPU エミュレーターでも使える。説明するライセンスが 2 つになる）。C は新しいコードを「GPL-2.0 またはそれ以降」にする（Unicorn と組み合わせた全体は GPL-2.0 のまま）。

