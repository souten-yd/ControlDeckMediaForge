---
name: controldeck-pixel-art
description: Use when making 2D pixel-art game assets with ControlDeck MediaForge — sprites, 4/8-direction characters, walk/attack animations, spell/fire/explosion effects, sprite sheets, GIF/APNG, RGB565 for M5Stack. Triggers on "pixel art", "sprite", "sprite sheet", "ドット絵", "スプライト", "アニメーション", "爆発", "エフェクト", "RGB565".
license: MIT
metadata:
  author: ControlDeck
  version: "0.1.0-draft"
  upstream: "knowledge adapted from with-pebbly/aseprite-ai-artist cd1bd2fa (MIT, Copyright (c) 2026 with-pebbly) and skulitom/Pixelbolt 60c5083 (MIT)"
---

# 2D ドット絵・アニメ素材

実行先は `media.sprite.*`（MediaForge）。GPU を使うのは生成（`generate`・`animate`）だけで、
後処理と手続き型の VFX は CPU で動く。Aseprite は使わない（入れない）。
**ここに書いてある道具と引数だけが使える。無い操作を書かない。**

## 道具を選ぶ

| やりたいこと | 道具 | GPU |
|---|---|---|
| 爆発・火・煙・水・魔法・雷・氷・回復・粒子などの**エフェクト** | `media.sprite.vfx` | 不要 |
| キャラ・アイテム・敵を**文から作る**（1 体、または 4/8 方向）。物・効果（標識・灯り・泡の輪など人物でないもの）は **`subject: "object"` / `"effect"` を必ず付ける**（既定の `character` は人物を描く） | `media.sprite.generate` | 要 |
| できた 1 体を**動かす**（歩く・攻撃・やられ…） | `media.sprite.animate` | 要 |
| 手元の画像（生成物・外から来た絵）を**ドット絵に整える** | `media.sprite.postprocess` | 不要 |

迷ったら: エフェクトは必ず `vfx`（生成モデルは爆発の継ぎ目や色数を守れない）。人や生き物は `generate`→`animate`。
**VFX は既存のモデルで作り直さない。** 先に `vfx` の preset 一覧を見る（名前と大きさと枚数が 1 行で出る）。

## 呼ぶ前に決めること（順番どおり）

1. **用途と大きさ**。決めてから呼ぶ。迷う値の既定は下の表。
2. **パレット**。素材全体で 1 つに固定する（`sprite.palette`）。アニメの全コマ・同じ世界の全素材で同じものを使う。
3. **向き**。`sprite`（1 方向）／ `turnaround` 4 または 8 方向。2D 横スクロールなら 1 方向＋左右反転で足りる。
4. **出力**。用途で選ぶ: エンジンへ渡す＝`sheet`（PNG＋JSON）、確認・共有＝`gif`、M5Stack 等＝`rgb565`。

### 大きさとパレットの既定

| 素材 | `size`（高さ px） | 色数 | 備考 |
|---|---|---|---|
| アイテム・アイコン | 16 / 24 | 8〜16 | 輪郭は 1px。細部を入れない |
| 小さい敵・NPC | 24 / 32 | 8〜16 | 頭は 4px 以上（顔の目鼻が読める最小） |
| 主人公・普通の敵 | 32 / 48 | 12〜24 | 一番使う大きさ |
| 大型の敵・ボス | 64 / 96 / 128 | 16〜32 | 陰影の段を増やす |
| エフェクト | 32〜96（広がる物は大きく） | 5〜12 | 暗→明の 1 本のランプ（例: 暗赤→橙→黄→白） |
| M5Stack の画面 | 画面に合わせる（135×240 など） | 16 でも RGB565 で出る | 出力 `rgb565`。透明は 0xF81F |

パレットは `pico8`・`gameboy` か `["#rrggbb", ...]`。素材ごとに 3〜5 段の陰影（影は寒色寄り、光は暖色寄りに色相をずらす）。
黒でなく暗い有彩色を最暗にする。同じ素材に近い色を重ねない（見分けがつかない色は減らす）。

## エフェクト（`media.sprite.vfx`）の手順

1. `{"list": true, "find": "fire"}` で preset を探す（`campfire`・`explosion`・`fire-explosion`・`splash`・`fire-spells`・`ice-spells`・`lightning-strike`・`healing-circle`…）。
2. 近い物があれば `{"preset": "<名前>", "size": [64,64], "frames": 8}` で寸法と枚数を合わせる。**寸法を変えると切り取られる。返事の warnings を読む**。
3. 近い物が無いときだけ `source`（`format` を持つ JSON）を書く。`fx`（粒子・呪文の形）、`fluid`（炎・煙・水）。最初から書かず、近い preset のソースを取って直す。
4. 返った `look`（貼り合わせの画像）を**必ず見る**。2 周は直す: 主題は読めるか／動きは意図どおりか／大きさ・色は依頼どおりか。
5. ループなら最終コマ→先頭コマが滑らかか。単発（爆発など）は最後が空になっているか。
6. 後処理（パレット固定・透過）と出力は `media.sprite.*` の共通の段が行う。`sprite.palette` を渡して他の素材と色をそろえる。

## 人・生き物（`generate` → `animate`）

- `generate` の prompt は「何が・どの向きで・どんな色か」だけ。「ドット絵風」の語を重ねない（後処理が格子にそろえる）。背景は平らに。
- 8 方向が要らなければ `sprite`。まず 1 体を作り、**見てから**動かす（顔や持ち物が崩れた基準は動かすほど悪くなる）。
- `animate` の `action` は `idle|walk|run|attack|hit|die`。決まった動きに無いものは `custom` と `poses`（コマごとの姿勢を 1 文ずつ・2〜16 個）。`custom` に `frames` だけ渡すと断られる。コマ数の目安: idle 2〜4、walk 4 または 6〜8（偶数・ループ）、attack 3〜6、die 4〜6。
  全コマを**同じ格子・縮尺・パレット・足元の点**で整える（`animation.align: "foot"`）。ずれはちらつきになる。
- 歩きは 4 つの姿勢（接地・通過・反対の接地・通過）が最小。足の接地コマは歩幅が身長のおよそ 1/3。

## 品質の確かめ方

返事の `report.warnings` と `checks[]` を読む。次が出たら直す:

- 半透明の画素が残る／孤立した 1 画素が多い（不透明の 2% 超）→ `sprite.colors` を減らす、`outline` を足す
- 端に接している（欠け）／ほぼ単色／物体が複数 → 作り直す（seed を変える）
- `frame_size_mismatch`・足元のずれ → `animation.align` と `canvas_height` を見直す
- 1 倍で見て主題が読めない → 大きさを上げるか、細部を減らす（**1 倍と 1 色のシルエットで確かめる**）
- 目視は最後に必ず行う。機械の合格は「良い絵」を意味しない。7/10 に満たない物は出さない（シルエット→明暗差→陰影→パレット→線の順で直す）

## してはいけないこと

- ControlDeck の外へ画像・プロンプトを送らない。
- 生成のたびにモデルを選ばせない（`model_id` は既定のまま）。
- `vfx` で作れる物を `generate` で作らない。
- パレット・格子を素材ごとにばらばらにしない。
