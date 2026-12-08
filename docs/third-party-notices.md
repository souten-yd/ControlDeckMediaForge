# Third-party notices

## Three.js

Media Forge includes a bundled subset of Three.js 0.185.1 (`three`, `GLTFLoader`,
and `OrbitControls`) for the local GLB viewer.

Copyright © 2010-2026 three.js authors

Licensed under the MIT License. The upstream license is included verbatim in
[`frontend/vendor/three-LICENSE.txt`](../frontend/vendor/three-LICENSE.txt).

Source: <https://github.com/mrdoob/three.js/tree/r185>

## Pixelbolt（`vendor/pixelbolt/`）

手続き型 2D ドット絵・VFX の生成器。https://github.com/skulitom/Pixelbolt の commit
`60c5083fec288845f6abaf5da63ecca835653d17`（0.23.0 系）の一部を無改変で同梱する。実行時依存なし。
MIT License・Copyright (c) 2026 PixelForge contributors。全文は
[`vendor/pixelbolt/LICENSE`](../vendor/pixelbolt/LICENSE)、同梱範囲は
[`vendor/pixelbolt/NOTICE.mediaforge`](../vendor/pixelbolt/NOTICE.mediaforge)。

## Node.js（`runtimes/node-22.23.3/`、`./mf.sh node build`）

Pixelbolt を動かす実行環境。nodejs.org の公式 linux-x64 を manifest（`config/node-runtime.json`）の
サイズ・SHA-256 で固定して取得し、リポジトリには入れない。MIT License（Node.js contributors）。

## SpriteKiln（`runtimes/spritekiln/`、`./mf.sh env build spritekiln`）

YAML の 3D モデルを 8 方向／横向きのドット絵に描く CPU のツール。https://github.com/LucasJRamos/spritekiln
の PyPI 0.4.0 を、専用の venv（MediaForge 本体の venv とは別）へ版固定（`runtimes/spritekiln/requirements.txt`）で
入れ、リポジトリには入れない。MIT License・Copyright (c) 2026 Lucas Ramos。依存（numpy・Pillow・PyYAML・numba・llvmlite）は
BSD 系／MIT。同梱するのは CC0-1.0 の例 2 つだけ（`vendor/spritekiln-examples/`、同梱範囲は `NOTICE.mediaforge`）。
権利留保（LicenseRef-Showcase）の見本は入れない。
## sprite-forge-mcp（考え方のみ・コードは同梱しない）

2D スプライトの品質の関門（閉じた背景の漏れ・差分の版の位置合わせ・透過の角・様式の固定・採用の記録）の
考え方を、https://github.com/kitepon/sprite-forge-mcp の commit `fdb346d`（MIT License）から参考にした。
コードは写していないので LICENSE の同梱は要らないが、出どころとして記す。詳細は
`docs/design-game-asset-authoring.md` §8.8。
