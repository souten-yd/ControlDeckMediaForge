# 2D スプライトのレシピ設計への提案と、スキル・MCP の設計メモ（VFX／スキルチーム・2026-12-08）

実装チームの契約（`docs/design-game-asset-authoring.md` §8）への**提案**。契約は変えない。採る・採らないは実装チームとリーダーが決める。
調査の根拠は `docs/research/game2d-pixel-assets-20261208.md` の追補。

## 1. VFX の入口（`media.sprite.vfx`）

契約で「予約」とされた道具の具体案。**別の入口・別の asset 基盤は作らない。**

```json
{"list": false, "find": null,
 "preset": "fire-explosion", "source": null,
 "size": [64, 64], "frames": 8, "seed": null,
 "name": "boom", "sprite": {}, "animation": {}, "outputs": []}
```

- `preset` と `source`（`format` を持つ Pixelbolt のソース JSON）は排他。`list: true` は preset の名前→1 行説明を返すだけ（job を作らない）。
- 中身は `mediaforge.vfx.render_vfx` → `vfx.load_frames` → 実装チームの `spritesheet.process_frames` → `sprite_outputs.publish`。
  同じ共通入力 `sprite`・`animation`・`outputs` をそのまま受ける（パレット固定・RGB565 が VFX にも効く）。
- VFX は GPU も Broker lease も使わない。job は `lease` なしの CPU worker 扱い（`vfx.render_vfx` は subprocess を 1 つ起こすだけで 0.4〜1.0 秒）。
- エラーは契約の 422 `code` に合わせ、`vfx_runtime_missing`（`./mf.sh node build` が未実行）・`vfx_failed` を足す。
- 決定論: 同じ preset・size・frames は同じ画素。provenance の `parameters` に preset 名・size・frames・Pixelbolt の commit を残せば再現できる。
- Pixelbolt の `--expect` と `check`（寸法・枚数・色数・透過の不一致と直し方）は、`report.warnings` へ写す価値が高い。

## 2. 後処理・検査の閾値の出発点

A（Noamcelermajer/comfyui-text-to-sprite-mcp）の `score.py`／`pixel.py` と、Aseprite AI Artist の `validate` で一致している値。実測で調整する前提。

| 検査 | 出発点の閾値 | 出どころ |
|---|---|---|
| 半透明の画素 | 1 個でも警告（ドット絵は alpha が 0 か 255） | Aseprite AI Artist `validate` |
| 孤立した 1 画素 | 不透明画素の 2% 超で不可（1〜3 個は警告・4 個以上は誤り） | A `pixel_problems` ／ Aseprite AI Artist |
| 欠け（端に接する） | 不透明画素の 2% 超 | A `problems_of` |
| 背景残り | 不透明の割合が 93% 超 | A |
| ほぼ単色 | 色の分散 0.035 未満 | A |
| 複数の物体 | 12% 以上の連結成分が 2 つ以上 | A |
| バンディング | 縦隣り 2 色の直線境界の連続が max(8, 幅/3) 以上 | Aseprite AI Artist |
| 同一人物か | CLIP 類似 0.75 未満は別人、0.985 超は動いていない | A（CPU で動く） |
| 点数 | `max(0, 100 − 15×誤り − 5×警告)`、誤り 0 で合格 | Aseprite AI Artist |

MediaForge 向けの追加: **ループの継ぎ目**（最終コマ→先頭コマの差が、連続するコマ同士の差の最大を超えない）。Pixelbolt の出力で
campfire は 62（連続の最大 97）、magic-swirl は 252（273）、electric-arc は 440（490）で、この基準を満たす。

## 3. 生成プロファイルの案（A の形をレシピの項目として）

A の `profiles/*.json` は「解像度・候補数・格子・色数・パレット・縁・tier（VRAM 別の制限）・preset（fast/standard/max）」をそのまま
レシピの項目にしている。MediaForge の `generate` が持つとよい**既定のプロファイル**:

| プロファイル | 用途 | 生成寸法 | 後処理の既定 |
|---|---|---|---|
| `sprite` | 1 体・正面か 3/4 | 下記の「格子×16」 | 格子検出→パレット固定→透過→足元の点 |
| `turnaround` | 4/8 方向 | 1 向きずつ基準画像から編集 | 全向きで同じ格子・パレット・身長。左 3 方向は右の鏡像 |
| `animation` | 動作のコマ | 基準画像から key pose ごとに編集 | 全コマで格子・パレット・足元を共有、シートに組む |
| `tile` | 地面・壁 | 継ぎ目なし（半分ずらしてブレンド） | 継ぎ目の検査（端の差/内側の差が 1 前後） |
| `vfx` | **手続き型へ回す**（生成モデルでは作らない） | — | — |
| `icon` | アイテム | 16/24 格子 | 輪郭 1px |

**生成寸法の決め方**（Black Magik の LoRA ページの知見。LoRA の有無に依らず klein の VAE が 16px ブロックを 1 セルにする性質による。要実測）:
目標の格子 N に対して、N×16 の正方形で生成し、後処理で 1/16 に最近傍で縮める（16→256・24→384・32→512・48→768・64→1024）。
これで「にじんだ大きなドット」が少なくなり、格子検出が楽になる。実装チームの `size` 引数の既定に織り込み、実測してほしい。

A から移すと価値が高い工程（実装チームの `pixelart.py` が既に持つものは除く）:
1. **手続き的な動き**（bounce・bob・breathe・shake・pulse・flash）: 編集モデルでなく決定論の最近傍変形。色が増えず安い。`media.sprite.animate` の `action` に
   `idle` 用の簡易版を足す案。足りない動きだけ編集モデルへ回す。
2. **ドット絵のアニメ化の手順**: 元の格子の整数倍へ拡大し、余白付きのキャンバスで編集し、元のパレットへ最近傍で固定し、全コマの和集合で 1 回だけ切る。
3. **key pose 表**（walk 4・run 4・idle・attack・jump・hurt・death・cast）と「同じキャラクター・服・色・比率を保て」という固定の編集指示。
4. **シート出力**: `frameTags`（Aseprite 風）と `duration` を入れた atlas。契約の Aseprite 互換 JSON と同じ。

## 4. キャラクターの台帳（kitepon/sprite-forge-mcp の形から）

`character.json` 1 つで持つ項目: `name`・`key`（ASCII）・`trigger`・`char_desc`・`samples[]`（画像ごとの説明）・`lora_name`・`character_strength`・
`style`・`style_strength`・採用した設定画のパネル。MediaForge に取り込む形:

- まず A 方式（**基準画像から編集して一貫性を取る**。LoRA 学習なし）。台帳は `{id, name, description, seed, base_asset_id, direction_asset_ids, palette, size}` で足りる。
  asset の parent で系譜が追える（契約どおり）。
- LoRA 学習（B 方式）は別の段。学習は GPU を長く占有するので、勝手に回さず人が確認する段にする（B の運用と同じ）。
- B の原則: 「画風は画像と LoRA で決め、プロンプトに語句を埋め込まない」「失敗を黙って握りつぶさない」。レシピの原則として採る。
- B は MCP が 62 道具に膨らみ、README の 15 が古い。**道具は名詞ごとの `op` に畳む**（Aseprite AI Artist は 18 道具で全機能）。
  MediaForge の `media.sprite.*` 4 本はこの方針に合っている。道具を増やす前に既存の `op`・引数で足りないか確かめる。

## 5. MCP の道具設計に反映する点（Aseprite AI Artist から）

- エラーは `isError` の結果で返し、`code`・直し方（`Fix:`）・「ディスクを直接編集して逃げるな」を付ける（契約の 422 `code` に `hint` を足す案）。
- 引数に `tuple`（固定長の配列スキーマ）を使わない。GLM などの厳しい OpenAI 互換が拒否する。長さ 2 の配列にする（`size: [w, h]` はこの形）。
- 見る手段を 2 つ用意する: 画像（貼り合わせ。GIF は先頭 1 枚しか見えないモデル向けにコマの並び）と、見えないモデル向けのテキスト（行ごとのパレット記号の格子）。
  `media.sprite.*` の返事に `look`（貼り合わせの asset）を足す案。
- 検査と採点は機械分（`checks[]`）と目視を分け、目視の合格基準（7/10）はスキルに書く。

## 6. スキルの置き場と配り方（ControlDeck 側の変更。**この PR では書かない**）

ControlDeck は `backend/app/skills/bundled/<id>/SKILL.md` に同梱スキルを置き、`backend/app/skills/catalog.py` に 1 件ずつ登録している
（`controldeck-image`・`controldeck-3d-scene`・`controldeck-music` ほか。MediaForge 由来の `adapters/mediaforge-blender/blender-director` もある）。同じ流儀で:

1. `docs/skills/controldeck-pixel-art/SKILL.md`（この PR のドラフト）を `backend/app/skills/bundled/controldeck-pixel-art/SKILL.md` へ置く。
2. `catalog.py` の `_bundled_root()` を使う登録を 1 件足す（`source="bundled"`・他の 7 件と同じ形）。
3. 道具名の確定: `media.sprite.vfx` の入出力は実装チームの契約に合わせて最終化する（スキルは本ドラフトの `list`・`preset`・`size`・`frames` を仮定）。
4. 配布の経路（箱の Claude・Codex・OpenCode への写し）は既存の `skills/delivery.py` が担う。frontmatter は `name`・`description`・`license`・`metadata` だけ（仕様外のキーを使わない）。
5. 知識の写しの表示: SKILL.md の `metadata.upstream` に出どころと commit を書いた。Aseprite AI Artist の `rules/` の本文を写すときは、その LICENSE 全文
   （Copyright (c) 2026 with-pebbly）を同じフォルダへ置く。今回のドラフトは数値と考え方の要約で、文章の写しは入れていない。
