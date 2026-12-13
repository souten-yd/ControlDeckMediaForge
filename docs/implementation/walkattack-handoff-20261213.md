# 引き継ぎ：2D メカの「歩行しながら攻撃（walkAttack）」

> **2026-12-13 21:40 時点の更新（最新の状態はこの枠が正）**
>
> PC 側の Claude が f413cdc・f82b3e5 を push し、以下の項目は完了した。
> - §6 の懸念は解決。walkAttack の脚の付け根を胴体に追従させ（`hip = anchor(l.hip)`）、足先は歩行の軌道のまま膝を解き直す形にした。
>   実原画での修正前のずれは白 11.2 px（8 コマ目）・琥珀 12.9 px（6 コマ目）で、関節の丸（半径 18・13.5 px）に隠れて隙間は見えていなかった。修正後は 0 px（記録は `docs/implementation-status.md`）。
> - クラウド側でも f82b3e5 で単体テスト 7 件成功、§6 の計算スクリプトでずれ 0.0 px（256・512 px、二脚・四脚）を確認。
> - §8 の手順 2〜4 は完了：文書 3 か所の追記、PC での `node frontend/build.mjs --check` 合格、`./mf.sh test` 2608 件成功・29 件スキップ・3 件失敗
>   （時間待ち・SIGTERM の試験で、単独でも落ちる。Python は変更なし）、`scripts/mech_ui_e2e.mjs` 両幅成功。
> - §8 の手順 5 も完了：PR #698 を作成し、#697・#698 は `ux1/carrier-walk` へマージ済み。続けて #695・#696 を main へマージする。
> - 残りはゲーム側で歩行の 0 コマ目から差し替えて再生したときの継ぎ目の確認（NOT TESTED）。
>
> 以下の本文は 21:10 ごろの状態のまま残している（経緯の記録として）。

作成 2026-12-13 21:10 JST ごろ。クラウド側の Claude セッション「2Dドット絵とキャラクター動き生成」が、
Codex の作業（トークン切れで中断）を読み取ってまとめた。**この文書を読めば、Codex の会話ログを見なくても再開できる**ことを目標にしている。

記録の規約は AGENTS.md に従う。下の「確認済み」は実行したコマンドと観測した結果だけ、
「未確認」は NOT TESTED。推測には「（推測）」と付けた。

---

## 1. 結論（最初に読む）

- Codex の 2D メカ作業は **4 本のブランチが積み重なった状態**。上 3 本は PR 済み、4 本目（walkAttack）は WIP。
- walkAttack のコードはほぼ完成。単体テスト 7 件成功・型検査成功。
- **未解決の懸念が 1 つ**：walkAttack の 8 コマ目（放つ瞬間）に、胴体と脚の付け根が最大約 11 px 離れる計算になる（§6）。
  実際の出力画像で隙間が見えるかを、まず目で確かめる。
- 残りは「隙間の確認と修正 → 文書 3 か所の追記 → PC での build --check・./mf.sh test・mech_ui_e2e → PR」（§8）。

---

## 2. ブランチと PR の積み重なり

すべて `main` の 5c2e5eb（#692 のマージ）が起点。下ほど新しく、各ブランチは 1 つ上を含む。

| 順 | ブランチ | 先頭 | PR | base | 内容 |
|---|---|---|---|---|---|
| 1 | `ux1/mech-motion` | a3b1ca5（18:47） | [#695](https://github.com/souten-yd/ControlDeckMediaForge/pull/695) | main | SF 原画の指示、PNG 1 枚から 16 コマの発光アニメ、連番のコマ比較（シート・JSON・単体 HTML） |
| 2 | `ux1/carrier-walk` | 2b83ad4（19:20） | [#696](https://github.com/souten-yd/ControlDeckMediaForge/pull/696) | ux1/mech-motion | 透過連番の足元から横移動量を推定し、目盛りで接地を確認 |
| 3 | `ux1/mechamix-rig` | 5a9dd93（19:52） | [#697](https://github.com/souten-yd/ControlDeckMediaForge/pull/697) | ux1/carrier-walk | 原画 1 枚 + 関節設定 JSON から二脚・四脚の待機・歩行・攻撃（各 16 コマ） |
| 4 | `ux1/moving-attack` | ffe3a0f（20:54） | なし | （予定）ux1/mechamix-rig | **walkAttack（WIP）** |

- #695〜#697 は 2026-12-13 時点で open・未マージ・`mergeable_state: clean`。マージは 1→2→3 の順。
- 4 の WIP コミットは、Codex 停止後に利用者が PC の worktree から手で作って push したもの
  （コミットメッセージ「WIP: 歩きながら攻撃（walkAttack）の作りかけ。Codex のトークン切れで中断した時点の状態」）。

### PC 上の場所

| もの | パス |
|---|---|
| メインの clone（main・作業なし） | `/data1tb/ControlDeck/addons-src/ControlDeckMediaForge` |
| walkAttack の worktree（ブランチ `ux1/moving-attack`） | `/data1tb/ControlDeckMediaForge-wt/mech-motion`（フォルダ名とブランチ名が違うので注意） |
| 生成物（git の外） | `/data1tb/ControlDeck/output/mediaforge-mech/` |

worktree の一覧（利用者の PC で `git worktree list` の結果）には他に animate-poses・game2d-ext・rel-0351・
sprite-fixes・sprite-subject・wan-i2v があるが、メカ作業とは無関係。

### 生成物（`/data1tb/ControlDeck/output/mediaforge-mech/`）

| フォルダ | 中身 | 時刻 | 対応（推測） |
|---|---|---|---|
| `alien-motion/` | `alien.mp4` ほか | 不明 | #695 の発光アニメ |
| `walker/` | `walk.mp4` ほか | 不明 | #696 の四脚歩行 |
| `mechamix-motion/` | `motion.mp4` ほか | 不明 | #697 の関節リグ |
| `motion-lab-2/` | amber・white の 2 機体 × idle・walk・attack・walkAttack のシート PNG（各フォルダに `motion.png`・`motion.html`、直下に `<機体>-<動作>.png` の写し）、`index.html`（約 1 MB）、`motion.mp4`（2,250,164 B）、`movie/` に連番 PNG（0〜123 番前後） | すべて 19:59 | **walkAttack の WIP で作った確認用一式**。#697 の push（19:52）より後 |

各機体の原画と関節設定 JSON がどこにあるかは未確認（`motion-lab-2` 内か、別の場所）。§8 の手順 1 で探す。

---

## 3. 関節リグ（#697）の仕組み

実装は `frontend/src/game2d-rig.ts`（ブラウザ内で完結。画像生成モデル・サーバー API は使わない）。
画面は「作る → ゲーム素材（2D）→ 発光アニメとコマ比較 →『関節設定から動かす』」（`frontend/src/game2d-review.tsx` の `RigEditor`）。

- 入力：原画 PNG 1 枚 + その原画専用の関節設定 JSON（v1、256 KiB 以内）。形式の正は `docs/game2d-howto.md`「関節設定 v1」。
  - `width`・`height`（原画寸法と一致必須）、`margin`、`origin`（腰の回転中心）、`eye`（発光位置）、`body`（胴体の輪郭 SVG パス）
  - `legs` 2 件か 4 件：`hip`・`knee`・`ankle` と `upper`・`lower`・`foot` の輪郭、任意で `footPivot`、`behind`
  - `arms` 0〜4 件：`shoulder`・`elbow` と `upper`・`lower`、`behind`
  - `step`（±1〜64、負なら左へ）、`lift`（足の持ち上げ）、`joint`（つなぎ目の太さ 1〜80）
- 出力：16 コマ（`count = 16`）、4 列 4 行のシート PNG、再生用 JSON、確認用 HTML。初期 12 fps。
- `pose(rig, action, frame)` が各コマの姿勢を返す：`root`（胴体の位置）、`pitch`（傾き）、`legs`（hip・knee・foot と角度）、`arms`、`eye`、`power`（発光の強さ）。
  - 脚は 2 節の逆運動学（IK）。歩行は配列順に 1 本ずつ足を上げ、二脚は半周期、四脚は 1/4 周期ずつずらす。
  - 攻撃は `prep`（溜め、0〜6 コマ）→ `release = 8` で放つ → `recoil`（戻り）。最初と最後の姿勢は一致。
- `renderRig()` が原画を輪郭で切り抜き、各部品を回転して canvas に描く。関節の上には `link()` で丸いつなぎ目
  （直径 `joint × 1.5`）を描いて隙間を隠す。

#697 時点の Codex の記録（`docs/implementation-status.md`）：別ポート 19148 の Chrome で二脚 320 px・四脚 1280 px を試験、
`scripts/mech_ui_e2e.mjs` 両幅成功、`./mf.sh test` 2611 件成功・29 件スキップ。
実機スマホ・固定版 three・ControlDeck 埋め込み・ゲーム実行は未検証。**部品の自動切り抜きは未対応**（輪郭は手作業）。

---

## 4. walkAttack（WIP ffe3a0f）の変更内容

5 ファイル、+56 / −20。

### `frontend/src/game2d-rig.ts`
- `actions` に `"walkAttack"` を追加。判定を関数にした：`walks(a)`＝walk か walkAttack、`attacks(a)`＝attack か walkAttack。
- `pose()` の変更：
  - `sway`（歩行の揺れ）を attack 以外で入れる。`pitch = sway + dir*(prep*.12 − recoil*.076) * (walking ? .75 : 1)`。
  - `base`（歩行だけの腰位置）と `root`（攻撃の前進を足した胴体位置）を分けた。攻撃の前進は歩行中 `.36` 倍に弱める。
  - **歩行中の hip は `move(l.hip, origin, base, sway)`、つまり攻撃の前進・傾きに追従しない**（§6 の懸念の原因）。
  - 腕の振り：歩行中は walkAttack でも `.19` の振りを残し、その上に攻撃の角度を足す。
  - コメント：「歩容はそのままに、上半身だけの短い動作を重ねる。最初と最後のコマは歩行と同じコマに一致させる」。
- `walk` 単体の動きは変わらない（`root` と `base` が一致するため、hip の計算は旧 `anchor(l.hip)` と同値）。

### `frontend/src/game2d-review.tsx`
- 保存する JSON：`loop` は `!attacks(motion)`（walkAttack は `false`）、`releaseFrame: 8` を attack・walkAttack に付ける、`stepX` は `walks(motion)` のとき rig.step。

### `frontend/src/messages.ts`
- `mech.rig.walkAttack`：「歩行しながら攻撃」/「Moving attack」。

### `tests/game2d-rig.test.mjs`
- 新しいテスト「moving attacks preserve the full leg pose and blend at the walk boundaries」：
  二脚・四脚 × step ±2 で、全コマの `legs` が walk と完全一致、0 コマ目と 15 コマ目は姿勢全体が walk と一致、
  8 コマ目は `power === 1` で腕が walk と異なる。

### `frontend/app.js`
- ビルド成果物の更新（16 行）。ソースと合っているかは PC で要確認（§5）。

---

## 5. 確認済み（クラウド側で実行・観測したこと）

環境：Linux のクラウドコンテナ、Node v22.23.5。GPU・ControlDeck・PC のデータは無し。
リポジトリの `.venv` と `node_modules` は `/data1tb` を指す symlink で、クラウドには実体が無い。

1. 単体テスト
   ```
   node --experimental-strip-types --test tests/game2d-rig.test.mjs tests/game2d-difference.test.mjs
   ```
   → **7 件成功・0 件失敗**（walkAttack の新テストを含む）。#697（5a9dd93）でも 6 件成功を確認済み。
2. 型検査・辞書（リポジトリを汚さないよう scratch に `git archive` で展開し、そこにだけ依存を入れた。
   esbuild 0.28.2・typescript 5.9.3・@types/react 18・react 19 ほか）
   ```
   node frontend/build.mjs --check
   ```
   → 型検査は合格、「辞書の検査: 文 890 件・訳 890 件・過不足なし」。
   ただし「コミット済みの成果物がソースと合っていません: app.js, app.css」と出た。
   **同じ表示が #697（Codex が --check 合格を記録した版）でも出る**ため、クラウドとの依存の版違いが原因で、
   WIP の成果物が古いかどうかはここでは判定できない。→ PC で再確認が必要。
3. 胴体と脚の付け根のずれの計算（§6）。

### 未確認（NOT TESTED）
- PC での `node frontend/build.mjs --check`・`./mf.sh test`・`scripts/mech_ui_e2e.mjs`
- walkAttack の実画面操作、出力 PNG・HTML の目視
- ControlDeck 埋め込み、実機スマホ、ゲーム内再生

---

## 6. 懸念：walkAttack で胴体と脚の付け根が離れる

### 何が起きるか
- 胴体（`body`）は `root`・`pitch` で描かれ、攻撃に合わせて前に出て傾く。
- 脚の上端（`upper` の回転中心 = `v.hip`）は歩行の `base`・`sway` に固定。
- そのため放つ瞬間に、胴体側の付け根の位置と、脚が描かれる位置がずれる。
  つなぎ目の丸（半径 `joint × 0.75`）より大きくずれると、胴体と太ももの間に隙間が見える（推測。原画の輪郭の重なり次第）。

### 計算結果
テストと同じ形の仮の骨格を 256 px・512 px に拡大し、`joint = 8`、`step = −4` で、
胴体の `hip` を `root`・`pitch` で動かした位置と、`pose()` が返す `legs[0].hip` の距離を全 16 コマで測った。

| 原画 | 脚 | 最大のずれ | コマ |
|---|---|---|---|
| 256 px | 2 / 4 | 5.7 px | 8 |
| 512 px | 2 / 4 | 11.4 px | 8 |

つなぎ目の丸の半径は `joint = 8` で 6 px。**512 px では丸で隠しきれない**。ずれは原画の大きさに比例する（`scale = min(w,h)/512`）。

測定に使ったスクリプト（`pose` と `parseRig` を読むだけ。node 22 で `--experimental-strip-types` を付けて実行）：

```js
// node --experimental-strip-types seam.mjs <repo>/frontend/src/game2d-rig.ts
const { pose, parseRig, count } = await import(process.argv[2]);
const mask = "M0 0L10 0L10 10Z";
for (const size of [256, 512]) for (const n of [2, 4]) {
  const s = size / 96, P = p => [Math.round(p[0]*s), Math.round(p[1]*s)];
  const leg = { hip:P([34,26]), knee:P([18,50]), ankle:P([38,78]), upper:mask, lower:mask, foot:mask, behind:false };
  const rig = parseRig(JSON.stringify({ version:1, width:size, height:size, margin:16, joint:8, step:-4,
    lift:Math.round(9*s), body:mask, origin:P([48,24]), eye:P([35,18]), legs:Array(n).fill(leg), arms:[] }), size, size);
  const rot = (p,o,a) => { const c=Math.cos(a), si=Math.sin(a), x=p[0]-o[0], y=p[1]-o[1]; return [x*c-y*si, x*si+y*c]; };
  let worst = 0, at = -1;
  for (let i = 0; i < count; i++) {
    const p = pose(rig, "walkAttack", i), v = rot(leg.hip, rig.origin, p.pitch);
    const d = Math.hypot(p.root[0]+v[0]-p.legs[0].hip[0], p.root[1]+v[1]-p.legs[0].hip[1]);
    if (d > worst) { worst = d; at = i; }
  }
  console.log(`size=${size} legs=${n}: max gap ${worst.toFixed(1)} px at frame ${at}`);
}
```

### 確かめ方
`motion-lab-2/white-walkAttack.png` と `amber-walkAttack.png` を開き、8 コマ目（3 段目の左端）とその前後（7・9 コマ目）で、
胴体と太ももの間に背景が見えていないかを見る。同じ機体の `-attack.png` の 8 コマ目（脚が胴体に追従する）と比べると分かりやすい。

### 隙間が見えた場合の修正案
1. walkAttack では `hip` を `anchor(l.hip)`（胴体に追従）にする。
2. 足先 `foot` は walk と同じ軌道のまま、IK で膝を解き直す。接地点は変わらないので足は滑らない。
3. 胴体が前に出て脚が届かなくなる場合に備え、IK の `d` の上限（全長）に当たるコマが無いかを確認する。
   届かない場合は攻撃の前進（`.36`）をさらに弱めるか、腰を下げる。
4. テストを「`legs` 全体の一致」から「全コマで `foot` が walk と一致」「0・15 コマ目は姿勢全体が walk と一致」に変える。
   §6 の計算をテストに入れ、ずれが `joint × 0.75` 以下であることも確かめる。

隙間が見えなければ、修正せずにこの節の計算と目視の結果を `docs/implementation-status.md` に記録して進める。

---

## 7. ゲーム側の扱い（文書に書く内容）

`docs/game2d-howto.md` の「原画 1 枚と関節設定で 2D メカを動かす」の手順 3・4 に追記する案：

- 動作は「待機・歩行・攻撃・歩行しながら攻撃」の 4 つ。walkAttack も 16 コマ。
- walkAttack の JSON は `loop: false`、`releaseFrame: 8`、`stepX` あり。
- 0 コマ目と 15 コマ目は歩行と同じ姿勢なので、**歩行のループの途中から 0 コマ目に入り、15 コマ目のあと歩行に戻す**。
  歩行の何コマ目から入れるかはゲーム側の都合で、0 コマ目に合わせるのが最も自然（推測）。
- 移動は歩行と同じく 1 コマごとに `stepX`。確認用 HTML は繰り返し再生する。

---

## 8. 残りの作業（順番どおり）

作業場所は PC の worktree `/data1tb/ControlDeckMediaForge-wt/mech-motion`（ブランチ `ux1/moving-attack`）。
最初に `git pull` で ffe3a0f 以降を取り込む。

1. **素材の場所を確認**：amber・white の原画 PNG と関節設定 JSON の場所を探す
   （`motion-lab-2/` の中、または `find /data1tb/ControlDeck -newermt '2026-12-13 19:00' -name '*.json'`）。
   試験素材として後で使うので、場所を `docs/implementation-status.md` に書く。
2. **§6 の目視確認**。隙間があれば §6 の修正案で直す。
3. **文書 3 か所**（AGENTS.md の規約）
   - `docs/game2d-howto.md`：§7 の内容
   - `docs/implementation-status.md`：先頭に「2026-12-13 歩行しながら攻撃（ux1/moving-attack）」として、実行したコマンド・観測値・NOT TESTED
   - `docs/implementation/ux1-handoff.md`：先頭に 3〜4 行の要約とこの文書へのリンク
4. **PC での検査**
   ```bash
   node frontend/build.mjs          # 成果物を作り直す（--check で古いと出た場合）
   node frontend/build.mjs --check
   node frontend/i18n-tool.cjs missing
   ./mf.sh test
   ```
   画面の通し試験は、稼働中の 9130 と ControlDeck に触らず、別ポート・空の data dir・fake worker で起動してから：
   ```bash
   MEDIA_FORGE_DATA_DIR=<空> MEDIA_FORGE_MODEL_STORE_ROOT=<空> HF_HOME=<空> \
   MEDIA_FORGE_MODEL_MANIFEST=<全モデルを experimental にした models.json> MEDIA_FORGE_CONTROLDECK_URL=http://127.0.0.1:9 \
   PYTHONPATH=backend:. .venv/bin/python -m mediaforge --port 19148
   ```
   ```bash
   CHROME_BIN=/usr/bin/google-chrome node scripts/mech_ui_e2e.mjs http://127.0.0.1:19148/
   ```
   `mech_ui_e2e.mjs` は現状、関節リグ（walkAttack を含む）を操作しない（ffe3a0f で `rig`・`walkAttack` の語が出てこないことを確認）。walkAttack を選んで PNG・JSON を保存し、
   JSON の `loop:false`・`releaseFrame:8`・`stepX` を確かめる項目を足す。`playwright install` はしない。
5. **コミットと PR**：WIP を整理（squash してよい）し、`./mf.sh test` 通過後にコミット・push。PR は base を `ux1/mechamix-rig` にする。
   ```bash
   gh pr create --base ux1/mechamix-rig --head ux1/moving-attack --title "2D メカの関節設定に歩行しながら攻撃を追加"
   ```

### その後の候補（Codex の記録より）
- #697：機体ごとの部品の自動切り抜き（今は輪郭を手で書く）、隠れた関節の見え方。
- #696：足元に影がある素材、二脚の接地での移動量推定。
- #695：同じ原画と接地点を指定した参照編集で、支持脚のずれと装甲の変形をコマ別に評価（四脚の参照編集では接地姿勢が変わらず、歩行は未採用だった）。

---

## 9. 守ること（AGENTS.md から抜粋）

- 1 PR 1 スライス、ブランチは `ux1/<slug>`。止めるときは必ず commit と push（未 commit は引き継げない）。
- 記録は実測のみ。NOT TESTED を正しく書く。lint・型検査・ビルド・テスト成功は「動く」証拠にならない。
- 新しい画面は `frontend/src/` に React + キット。画面の文は必ず日英（`messages.ts` の鍵）。
- 試験は別ポート・別 data dir・fake worker。稼働中の 9130 と ControlDeck に向けない。`playwright install`・npm の取得はしない。
- public 契約（`schemas/`・`addon.json` など）は追加のみ。関節設定 JSON はブラウザ内の形式で、`schemas/` には入っていない（`schemas/scene-rig-request.json` は 3D モデル用の別物）。
