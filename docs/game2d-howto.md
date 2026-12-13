# 2D ゲーム素材の作り方（ドット絵・アニメ）

MediaForge で、ゲーム用のドット絵（スプライト）とアニメーションを作る手順。OpenCode（MCP）と CLI の呼び方、できること・できないこと。
契約の正は `docs/design-game-asset-authoring.md` §8。

## SF の原画を作り、元絵のままコマを確認する

1. 「作る」→「ゲーム素材（2D）」→「SF の原画と動作を設計」で題材を選ぶ。装甲の厚さや材質、風化の仕方、ポーズなどの希望は「追加の指定」に書く。
2. 「画像の入力欄で編集」を押す。英語の指示と追加の指定が入る。すでに下書きがあれば置き換える前に確認する。まだジョブは始まらない。
3. 原画では添付を外し、使うモデルと寸法を確認して生成する。手元の比較条件は FLUX.2 [klein] 4B・4 ステップ・ガイダンス 1、機体と生物は 768×768・seed 312、人物は 512×512・seed 113。プリセットが送るのは文章だけ。モデル・寸法・seed は上書きしない。原画は通常の画像生成なので、ドット絵用の色数や輪郭の指定は付かない。
4. 参照編集が使える環境で別ポーズを試す場合は、「真横からの立ち姿」「歩行・接地」「歩行・踏み出し」のいずれかを選び、画像の画面で同じ原画を毎回添付して「全体を直す」を選ぶ。前の生成結果を繰り返し入力すると細部の変化が累積する。姿勢の指示は試験用で、歩行の成立は保証されない。
5. 「発光アニメとコマ比較」で PNG を選ぶ。各辺 1024 px、各ファイル 8 MiB まで。1 枚だけ選ぶと、色と大きさを選び、センサーなど光らせたい場所を最大 8 か所までタップできる。発光の強さが変わる 16 コマの待機アニメを作り、再生して確認する。透明な背景は光らない。脚や胴体の姿勢は変わらない。
6. コマを比較するには同じ寸法の PNG を 2〜16 枚選ぶ。例えば 00.png、01.png と番号を付ける。先頭を重ね、脚の位置、接地、装甲の変化を確かめる。最初のコマは末尾と比較する。差分率は RGB に透明度を掛けた値またはアルファ値のいずれかが前のコマから 32/255 を超えて変わった画素の割合。背景や位置のずれにも反応する。
7. その場で歩く透過連番なら、1 コマごとの横移動を設定する。右向きの歩行で接地中の足が左へ 8 px ずつ動くなら +8。8 fps で毎秒 64 px 進める。足が地面の目盛りと一緒に動けば、ゲーム側で同じ量だけキャラクターを進めると接地中の足が止まって見える。目盛りはプレビューと HTML にだけ表示する。0 以外なら JSON の stepX に 1 コマあたりの移動量を保存する。
8. 4 枚以上では、全コマの不透明部分の最下端から 2 px 上の線を調べる。幅が近い区間の中心を追い、過半数のコマで移動量が一致すると候補ボタンが現れる。影や裾も足として拾う場合があるので再生で確かめる。
9. PNG は等寸のシート、JSON は座標・元の名前・再生速度、HTML は単体で開ける再生見本。重ねた表示は保存しない。先頭の絵も含めて出力するので、原画を除く場合は採用する連番だけを選び直す。比較はブラウザ内で完結し、画面を閉じると読み込んだコマは消える。

## 原画 1 枚と関節設定で 2D メカを動かす

1. 機体が 1 体だけ写った全身の PNG を用意する。手足が分かれていて背景が単純な絵が適する。足先や左右の関節が隠れる場合は部品の手直しが必要になる。
2. 「作る」→「ゲーム素材（2D）」→「発光アニメとコマ比較」で PNG を 1 枚読み、「関節設定から動かす」をオンにする。その画像専用の関節設定 JSON を選ぶ。元絵の輪郭と関節を指定するのは手作業。画像はサーバーに送らない。同じ寸法でも別の絵には合わせ直す。
3. 待機、歩行、攻撃、歩行しながら攻撃を選ぶ。各 16 コマ、初期値 12 fps。脚の付け根から足首までを 2 節とし、膝を曲げる方向は原画から決める。歩行は配列順に 1 本ずつ足を上げる。二脚は半周期ずつ、四脚は 1/4 周期ずつ交代する。可動範囲を超えるとつなぎ目が見えるため、歩幅や持ち上げ量を小さくして調節する。
4. 再生またはコマ送りで関節の隙間、背景の残り、足の滑りを確認する。PNG は 4 列 4 行。再生用 JSON は上記の設定 JSON と別物。walk の stepX は 1 コマごとの横移動、攻撃の releaseFrame は 0 起点で 8。ゲーム側は攻撃を 1 回再生して待機へ戻す。歩行しながら攻撃（walkAttack）は足運びと stepX が歩行と同じで、上体だけが攻撃の動きをする。JSON は loop が false、releaseFrame が 8。最初と最後のコマは歩行の同じ番号のコマと同じ絵なので、歩行の 0 コマ目の時点で差し替えて 1 回再生し、歩行の 0 コマ目へ戻す。確認用の HTML は攻撃も繰り返す。目盛りはゲーム用 PNG に入らない。

### 関節設定 v1

256 KiB 以内。原点は原画の左上、右と下が正。座標は [x,y]。単位は px。出力の各辺は margin を両側に加えて最大 1024 px。

- version は 1。width と height は原画寸法。margin は 0 以上の整数。origin は腰の回転中心、eye は発光位置。
- body は胴体の輪郭。輪郭は絶対座標の SVG パス。M で始まり Z で閉じる。線分は毎回 L、曲線は Q または C、水平と垂直は H と V を使う。複数の閉じた輪郭は偶奇規則で抜く。
- legs は 2 件または 4 件。各脚に hip、knee、ankle の座標と、upper、lower、foot の輪郭を用意する。footPivot は別の足の絵を流用する場合の元の足首座標。省略時は ankle。
- arms は 0〜4 件。各腕に shoulder、elbow の座標と upper、lower の輪郭を用意する。腕と脚はそれぞれ behind を true で胴体の奥、false で手前にする。
- step は −64〜−1 または 1〜64 の整数。負なら左へ進む。lift は 1 以上、画像の高さの 1/3 以下の整数。joint はつなぎ目の太さで 1〜80 の整数。

## 道具の選び方

| やりたいこと | 道具 | GPU |
|---|---|---|
| 文から 1 枚絵・有機的な絵（生き物・背景つきなど）を作る。**人物でない物・効果なら `subject: "object"` / `"effect"` を付ける**（既定は人物で、付けないと人物が描かれる） | `media.sprite.generate`（`kind=sprite`・`subject`） | 使う（klein） |
| 同じキャラの 4/8 方向 | `media.sprite.generate`（`kind=turnaround`） | 使う |
| 待機・上下に揺れる・点滅などの短いループ | `media.sprite.animate`（`action=idle|bob|bounce|breathe|shake|flash`） | 使わない |
| 歩く・走る・攻撃・被弾・倒れる・爆発 | `media.sprite.animate`（編集で 1 コマずつ）。決まった動き以外は `action=custom` と `poses`（コマごとの姿勢の文 2〜16 個） | 使う |
| 機体・乗り物・4/8 方向で動くキャラを、方向・コマでぶれずに描く（骨格・3D の形・材質・動きを YAML で書く） | `media.sprite.model`（`op=examples/schema/validate/render/review`） | 使わない（CPU） |
| 爆発・火・魔法などの効果 | `media.sprite.vfx`（`list=true` で一覧） | 使わない |
| 描いたキャラの「この部分だけ」描き直す（被弾・別の服など） | `media.sprite.generate`（`kind=variant`・`base_asset_id`・`region_prompt`。SAM 3 が要る: `./mf.sh sam3 build`） | 使う（klein の部分編集） |
| すでにある画像をドット絵に整える | `media.sprite.postprocess` | 使わない |

## OpenCode（MCP）からの例

1. キャラを作る: `media.sprite.generate {"prompt": "青い鎧の小さな騎士", "name": "knight", "sprite": {"size": 32, "palette": "pico8", "outline": "auto"}}`
   → `asset_ids[0]`（32×32 の PNG）と `source_asset_id`（元の大きな画像）が返る。
2. 待機: `media.sprite.animate {"base_asset_id": "<source_asset_id>", "action": "breathe", "name": "knight_idle", "sprite": {"size": 32, "palette": "pico8"}}`
3. 歩く: `media.sprite.animate {"base_asset_id": "<source_asset_id>", "action": "walk", "frames": 4, "name": "knight_walk", "sprite": {"size": 32, "palette": "pico8"}}`
4. 爆発: `media.sprite.vfx {"list": true, "find": "explosion"}` → `media.sprite.vfx {"preset": "fire-explosion", "name": "boom", "outputs": ["sheet", "gif"]}`
5. プロジェクトへ置く: `media.pack`（主の PNG と、zip の束）。

返事の `checks` に警告（ループの継ぎ目・色のぶれ・足元のずれ）があれば、`seed` を変える・`frames` を増やす・`align` を変えるなどで作り直す。

## 機体・8 方向のキャラを YAML で書く（`media.sprite.model`）

SpriteKiln（MIT）を専用の環境で呼ぶ（先に入れる: 画面の「ゲーム素材（2D）→ 道具を入れる」・`POST /api/v1/sprite/runtime/spritekiln`・`./mf.sh env build spritekiln` のどれでも同じ。版は 0.4.0 固定）。CPU だけで、同じ YAML は同じ画素になる。
1 枚絵・有機的な絵は `generate`、エフェクトは `vfx`、機体・方向で動くキャラは `model`。
手順（絵を見て直す）: `op=examples`・`op=schema`（`topic=spec` から）で書き方を読む → YAML を書く →
`op=validate`（エラーは行・桁つき）→ `op=render` を `draft=true`・`directions` を絞って → コンタクトシートを見て直す → 仕上げは全方向で `draft` なしの `render`。
絵を見られないときは `op=review`（値・コントラスト・材質ごとの画素の数値）。YAML は文字列で渡す（パスは受けない。`palette`/`extends`/`use.kit` は組み込みの名前だけ。独自の色は `ramps:`）。
出力: 主は atlas PNG（動作×方向で 1 行）。zip に Aseprite 互換 JSON（`frames` 配列・`frameTags`=`<動作>_<方向>`・足元 `meta.slices[anchor].pivot`・`spritekiln` ブロックにイベント／ソケット（銃口など）／時間）・法線・発光・QA・GIF。
権利留保の見本（templar・huntress・mine）は同梱しない。CC0 の例（knight・gargula）とテンプレート・キットは `op=examples`。 名前だけ（`example:"knight"`）でも通る。複数に当たるときは候補つきのエラー。

## 0.35.x の追加（汎用）

- **autotile**: `media.sprite.vfx` の `source` に `format: "pixelforge-autotile"` を渡すと、シート＋Aseprite JSON のほか、zip の `autotile/` に試験マップ（testmap.png）・マスク表（masks.json）・タイルのシート・Tiled `.tsx`・Godot `.tileset.tres` が入る（`ramp`・`size`・`frames` は不可）。
- **ramp**: `media.sprite.vfx` の `ramp: ["#暗", ..., "#明"]`（2〜16 色）で、出力の色を輝度の段に割り当てて塗り替える。呼び出し側のパレットへ 1 回で揃える。
- **preset**: `water-splash`（放物線のしぶき）・`bubble-pop`・`light-shaft`（上からの光条）。中立の灰色で、`ramp` で色を付ける前提（`creative/vfx-presets/`）。
- **側面の泳ぐ生き物**: `media.sprite.model` の `op=examples` に `mediaforge:side-fish`（背骨の進行波・二股の尾びれ）。
- **compare**: `media.sprite.model` の `op=compare`（`reference_asset_id`・`direction`・`pitch_correction`）。参照画像とモデルの描画を並べ、IoU と所見を返す。傾きのあるカメラの spec に真横の参照を当てるときは `pitch_correction=false`。

## CLI（サーバー・GPU 不要）

```bash
./mf.sh sprite postprocess a.png b.png c.png --out out --name walk --size 32 --palette pico8 --outputs sheet,gif,rgb565
./mf.sh sprite motion hero.png --motion breathe --frames 4 --out out --name hero_idle --size 32
./mf.sh sprite vfx --list --find explosion        # 先に Node を入れる（画面の「道具を入れる」・POST /api/v1/sprite/runtime/node・./mf.sh node build）
./mf.sh sprite vfx --preset fire-explosion --out out --outputs sheet,gif
./mf.sh sprite model validate hero.yaml           # 行・桁つきの検査
./mf.sh sprite model render hero.yaml --out out --dirs s,e --anims walk --draft
./mf.sh sprite grid image.png                     # ドットの格子を推定して表示する
```

## 出力

主の結果は PNG（スプライト、またはスプライトシート）。`sheet`（Aseprite 互換 JSON）・`gif`・`apng`・`rgb565`
（M5Stack 向け。リトルエンディアンの生バイトと寸法の JSON。透明は 0xF81F）は 1 つの zip にまとまる。

## 画面（作る → ゲーム素材（2D））

画面は `sprites.*`（WebSocket RPC。単体表示は `POST /workspace-api/sprites/<名前>`）で、候補 → 選ぶ → 動作のシート → コマの編集 → 書き出しを行う。
OpenCode・MCP で作った素材（`sprite.*` の asset）も同じ一覧に並び、ライブラリのカードから開ける。向きを 4・8 にすると向きの見本（turnaround）を作る
（動きは正面だけ）。コマの外す・並べ替えは新しい版の asset として残り、もとのシートは消えない。

## JoyAI-Image-Edit-Plus で編集する（参照 1〜6 枚・手動選択）

キャラの顔・髪・装備を保ったまま、衣装・表情・背景だけを変える編集に使う（実機で 4 例とも成功。klein の編集と同じ仕事の 2 本目ではなく、
参照が多い・同一性が要るときの追加の選択肢）。自動では選ばれない（`manual_only`）。

1. 道具を入れる: 画面の「道具を入れる」（エキスパート）の「JoyAI の画像編集に使う環境」、または `POST /api/v1/sprite/runtime/joyai-diffusers`、
   または `./mf.sh env build joyai-diffusers`。約 4.5 GB（PyPI と repo.radeon.com の固定の版・全行 sha256）。Python 3.12 が要る。
   入っていないときに JoyAI を指名すると job を作る前に 503 `runtime_not_installed` と `install`（入れ方）が返る。
2. 重みを入れる: `jdopensource/JoyAI-Image-Edit-Plus-Diffusers`（約 50 GB。管理下の取得上限を超えるので外部として HF cache に置く）。
3. 頼む: `POST /api/v1/jobs` に `operation=image.edit`・`model_policy=manual`・`model_id=jdopensource/JoyAI-Image-Edit-Plus-Diffusers`・
   `inputs` に参照（1〜6 枚）・`constraints.edit_mode=reference`・`constraints.width/height`。歩数の既定は 4（20 歩とほぼ同じ絵）。

守ること（実測で黙って壊れたので、adapter が止める）:
- **出力は正方形の 512・640・704・1024 のどれか。** 32 px 以内なら寄せる（736 → 704）。768 などは job が失敗する（理由に使える大きさを書く）。縦横が違う大きさも未確認なので断る。
  736 は絵が半分壊れ、768 は雑音になる（例外も NaN も出ない）。
- それでも歩ごとの潜在の標準偏差が下がらなければ（最後の歩で 0.83 以上。4 歩以上のとき）、保存せず失敗にする。
- 載せ方は bf16 の sequential offload（VRAM 9.4 GiB・RAM 約 49 GB・1024²・4 歩で 1 枚 約 45 秒〜初回 84 秒）。LLM（27GB）とは同居できないが、小さい LLM や他の Add-on とは同居できる。
  int8 + model offload（VRAM 28.8 GiB・RAM 64 GB）はカタログの `transformer_quantization` を `int8` にすると選べる（速さも絵も同じ）。
- job の待ち時間は 10 分以上（初回は重みの読み込みで長い）。

## できないこと（いまの段）

- 動画モデル（Wan 系）による動き、Pixel Art LoRA、タイル（継ぎ目なしの地面）、自動の見た目評価・再生成は未対応。
- キャラの一貫性は「基準画像からの編集」で取る。完全な保証ではなく、`checks` と目視で確かめる。
- 実機（klein）での画質の評価は GPU の合図の後に記録する（`docs/implementation-status.md`）。
- 自分のアイデアや規格に由来する秘密の素材は、MediaForge はローカルだけで動くので外へ出ない（クラウドは使わない）。

## 道具の入れ方（本番の bundle）

bundle には Pixelbolt 本体・SpriteKiln の例・Node と SpriteKiln の定義（固定の版・SHA-256・requirements）だけが入る。
Node.js 22（約 31 MB）と SpriteKiln の venv（約 150 MB・PyPI）は、利用者が画面（作る → ゲーム素材（2D）。
エフェクトを選んだとき、またはエキスパート）の「道具を入れる」で、feature data の `runtimes/` へ入れる
（`sprite_runtime.py`。`GET /api/v1/sprite/runtime` で状態、`POST /api/v1/sprite/runtime/{node|spritekiln|sam3|joyai-diffusers}` で開始）。
入っていないときの `media.sprite.vfx` / `media.sprite.model` は 503 と、`install`（何を入れれば使えるか）を返す。
