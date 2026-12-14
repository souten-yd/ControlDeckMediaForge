# 艦船工廠（Starship Foundry）の設計

2026-12-13 作成。ブランチ `ux1/starship-foundry`（backend・道具・CLI）と `ux1/starship-ui`（画面）。
この文書が両方の担い手の契約の正。変えるときはここを先に直す。

## 1. 目的と範囲

ゲーム用の宇宙艦船を「勢力の設計思想 × 艦級 × 視点」で揃えて作り、取り付け位置（砲塔・推進器・灯火など）を付けて
2D のゲーム素材として書き出す。画面・CLI・OpenCode（MCP の agent tool）の 3 経路が同じ backend 関数を呼ぶ。

含む（第 1 段）:
- 勢力・艦級・視点のカタログ（JSON）と、そこから指示文を組む決定論の関数
- 艦隊の一括生成（勢力 1 つ × 艦級 n × 枚数 k）。既存の image.generate job を使う
- 取り付け位置（hardpoints）の JSON 形式・検証・保存
- 書き出し: 透過 PNG（既存の matte/cutout）＋ hardpoints JSON ＋ 任意で sprite 用の縮小（既存 sprite_outputs）
- SF 原画プリセット（frontend/src/game2d-concept.tsx の originals）を同じカタログへ移す統廃合（§6）

含まない（後の段）: 4 視点の LoRA（klein の LoRA 経路が未実装）、Blender での 3D 船体、動画。

## 2. 決めたこと

- **既存作品の再現をしない。** 特定作品の艦（銀河英雄伝説・ガンダム・ヤマト等）を学習した LoRA は組み込まない。
  プリセットの文に作品名・固有名を書かない。勢力は独自の設計思想として書く。
- **生成モデル**: 原画は Z-Image Turbo（Tongyi-MAI/Z-Image-Turbo、Apache-2.0）を第一候補とし、導入済みなら
  `model_policy: "manual"` で指名する。未導入なら `auto`（既定の Klein 4B など）。公開 API ではモデル名を必須にしない
  （`model_id` は任意のヒント）。参照つきの描き直しは既存の image.edit（Klein 4B）。
- **新しい基盤を作らない**: job・batch・素材の保存・背景除去・sprite 出力は既存を使う（AGENTS.md）。
- **契約は追加のみ**: schemas/・addon.json・agent tool は追加だけ。既存の `SpriteGenerateRequest.subject` に
  `"ship"` を足すのは追加として扱う。

## 3. カタログ（creative/starship.json）

```json
{
  "version": 1,
  "factions": [{"id": "imperial", "label": {"ja": "銀河帝国型", "en": "Imperial"},
                "doctrine": {"ja": "白銀装甲・流麗な長船体・高貴な外観", "en": "..."},
                "prompt": "英語の設計思想の文（船体の言語・材質・配色・兵装の様式・推進器・発光色）",
                "palette": ["#e8e6df", "#c9a64a", "#2b3440"], "emissive": "#7fd6ff"}],
  "classes":  [{"id": "battleship", "label": {...}, "prompt": "艦級の文（長さの比・砲塔の数・艦橋・格納庫）",
                "length_m": 900, "hardpoints": {"turret": [4, 8], "engine": [3, 6], "light": [4, 12]}}],
  "views":    [{"id": "three_quarter", "label": {...}, "prompt": "...", "width": 1344, "height": 768}],
  "common":   {"prompt": "共通の後置き（original design, full ship visible, plain neutral background, no text, no planets, no other ships）"}
}
```

- 勢力 8: imperial（銀河帝国型）・federation（惑星連邦型）・dictatorship（軍事独裁型）・advanced（先進技術文明型）・
  bio（生体異星文明型）・precursor（古代超文明型）・pirate（宇宙海賊型）・machine（機械知性文明型）。
- 艦級 6: corvette・destroyer・cruiser・battleship・carrier・dreadnought（旗艦）。
- 視点 3: three_quarter（鑑賞用の斜め）・top_down（艦隊戦用の真上。艦首を上）・side（横スクロール用の真横。艦首を右）。
- 文言の鍵は ja/en を JSON に持つ（画面は locale で選ぶ）。

### 3b. 文明の目録（共通）と艦の種類（2026-12-13 追加）

**文明の目録** `creative/civilizations.json`（メカと艦で共通。`civilizations()` が検証して返す）。1 項目 =
`id`・`group`（human / future / ancient / alien）・`label`・`doctrine`（ja/en）・`palette`（3 色）・`emissive`・
`motifs`（題材を問わない造形の言葉・英語）・`ship_prompt`（艦の文）・`mech_prompt`（同じ設計思想の人型・多脚の機体の文。メカ工房が後で使う。艦工廠は使わない）。
`starship.json` の `factions` は目録の id の並びだけを持ち、中身（`prompt` = `ship_prompt`・配色・`group`）は読み込みで目録から組み立てる（重複を持たない）。
catalog の応答の勢力に `group` が付く（追加のみ）。既存 8 文明の `ship_prompt` は 1 文字も変えない（`tests/fixtures/starship/original_faction_prompts.json` で固定）。

- 人類: imperial・federation・dictatorship・pirate・frontier（辺境開拓型）・corporate（巨大企業型）
- 未来: advanced・machine・far_future（超未来型）
- 古代: precursor・ancient_colossus（古代文明型）・clockwork（機械仕掛け型）
- 異星: bio・crystalline（結晶生命型）・hive（群体型）・abyssal（深海型）・mycelial（菌糸型）・verdant（植物型）
- 独自の設計。実在の作品・会社・紋章・機体名を連想させる語は使わない（試験が目録も検査する）。

**艦の種類** `types`（艦級＝大きさの梯子とは別の軸）: space_warship（既定）・interstellar（恒星間航行艦）・lander（降下・揚陸艦）・
sky_ship（大気圏内飛行艦）・ground_battleship（地上戦艦）・mobile_fortress（移動要塞）・space_fortress（宇宙要塞・基地）・naval（水上・潜航艦）。
各種類 = `label`・`doctrine`・`prompt`（英語の断片）・`classes`（使える艦級）・`default_view`・`hardpoint_hints`（取り付け位置の種類ごとの置き場所の目安。
kind は今の 7 種のまま。地上物の engine は車輪・脚・軌道の位置、など）。
指示文は `Concept art of <勢力>. Vessel type: <種類の断片>. Ship class: …` の順。**既定の space_warship も断片を持つ**（12/14 の LoRA 比較で、どの土台も宇宙戦艦を海上の軍艦に寄せたため「宇宙空間だけの船・海上の軍艦ではない」と入れた。
それまでは空で、`type` を省いた brief は従来と同じだった）。`brief` / `fleet` / agent tool / /ws / CLI（`--type`）の要求に `type`（省略可）。
種類が許さない艦級は 422 `ship_class_not_for_type`、知らない種類は `unknown_ship_type`。fleet の job の `constraints.starship.type` は既定以外のときだけ入る。
画面は勢力の上に系統の chip（すべて・人類・未来・古代・異星）、勢力の下に種類のカード。種類を選ぶと艦級の梯子が使えるものだけになり、視点が既定へ移る。

## 4. backend（ux1/starship-foundry）

モジュール `backend/mediaforge/starship.py`（純粋関数と検証）と、既存の job/batch を呼ぶ薄い run 関数。

| 関数 | 入力 | 出力 |
|---|---|---|
| `catalog()` | — | §3 の JSON（検証済み） |
| `brief(faction, ship_class, view, extra="")` | id 3 つ＋自由文（≤1500 字） | `{"prompt", "width", "height"}`。同じ入力は同じ文（決定論） |
| `fleet_requests(faction, classes, view, count, seed=None, extra, model_id=None, batch_id=None)` | classes 1〜6（重複不可）・count 1〜4・**seed を省略すると乱数（呼ぶたびに別の絵）。使った seed は各 job と応答に残り、同じ seed を渡せば再現できる** | `FleetItem(ship_class, index, seed, request)` の列（seed は通し番号 i で seed+i。JobRequest は `constraints.starship` に勢力・艦級・視点・番号・batch_id を持つ） |
| `concept_brief(kind, stage, extra="")` | 旧 TS の briefFor と同じ | 旧 TS と同じ文（§6a。段の文と trim した extra を改行で結ぶ） |
| `validate_hardpoints(doc, width, height)` | §5 | 正規化した doc か StarshipError |

HTTP（画面用 `/api/v1/starship/*`、agent 用 `/addon/v1/agent/starship/*`、同じ本体を呼ぶ）:
- `GET  catalog` → catalog
- `POST brief` `{faction, ship_class, view, extra?}` → brief
- `POST fleet` `{faction, classes[], view, count, seed?, extra?, model_id?}` → `{batch_id, faction, view, jobs:[{ship_class, index, seed, job_id, status, asset_ids?, error?}]}`。
  画面は `image.generate` を 1 艦 1 job で投入して即返す（進みは `GET /api/v1/jobs/{id}`）。agent は generate/batch と同じく Host の lease を取って 1 件ずつ終わりまで待つ。
  batch_id は `starship_<hex>`（各 job の `constraints.starship.batch_id` にも入る。新しい台帳・スケジューラは作らない）
- `POST hardpoints` `{asset_id, doc}` → `{hardpoints(正規化), asset_ids:[PNG, zip], job_id}`。素材の MIME 表に JSON が無い（表は凍結）ので、
  元素材の子として同じ画素の PNG と `hardpoints.json` を入れた zip を `publish` で登録する（operation `starship.hardpoints`）。素材は grant ではなく自分の asset_id
- `GET hardpoints?asset_id=…` → `{hardpoints}`（その素材に保存した最新の取り付け位置。無ければ空を返さず 404 `hardpoints_not_found`、素材が無ければ 404 `asset_not_found`、asset_id 欠落は 422）。
- `POST export` `{items:[{asset_id, hardpoints?}], sizes?(長い辺の px 8..512・最大 4・既定[64]※sprite/sheet のとき), formats?(png|json|sprite|sheet・既定[png,json])}` →
  `{items:[{source_asset_id, png_asset_id, bundle_asset_id, transparency, files, job_id}]}`。`ship.png` は平らな背景を既存の `cut_out_background` で透明にした全寸、
  zip に、`sizes` があれば `ship_<size>.png`（長い辺が size・縦横比保持の透過 PNG）、`json` なら `hardpoints.json`、`sheet` なら `sheet.png`（全 size を 1 行に並べた atlas）と `sheet.json`（`{image,width,height,frames:[{size,x,y,w,h}]}`）、`sprite` なら `sprite_<size>.png`（既存の `build_outputs` のドット絵縮小。size 256 まで）。`transparency` は already_transparent / background_cut / background_not_flat。
  sprite の縮小に取り付け位置は写さない（座標は元画像の px のまま。縮小後の座標は呼び出し側が比で変える）
- **埋め込み（/ws の RPC）**: ControlDeck の埋め込みは HTTP を使えないので、`sprites.*` と同じ形で `starship.catalog` / `starship.brief` / `starship.fleet` /
  `starship.hardpoints` / `starship.hardpoints.get`（params `{asset_id}`）/ `starship.export` を足した。params と result は HTTP の body・応答と同じ（同じ関数を呼ぶ）。
  失敗は HTTP と同じ `detail.code`。`starship.fleet` は Host の lease 付きで投入だけして返す（workload_class interactive・待たない。進みは `jobs.get`）。
- `GET catalog` の `concepts`（§6a）: `{stages, extra_join:"\n", items:[{id, subject, gait, briefs:{stage: 文}}]}`。画面は `briefs[stage]` と trim した追加指定を `extra_join` で結ぶだけでよい

agent tool（addon.json に追加・schemas/starship-*.json）: `media.starship.catalog`・`media.starship.fleet`・`media.starship.export`。
CLI（`./mf.sh starship ...`、backend/mediaforge/starship_cli.py）: `catalog`・`brief --faction --class --view`・
`hardpoints validate FILE --width --height [--out]`（終了コード 0 / 誤りは 2）。生成（GPU）は CLI に出さない（既存の sprite CLI と同じ方針）。

## 5. 取り付け位置（hardpoints v1）

Pixelship（MIT）の「ポーズごとの取り付け位置」の考え方を借りる。座標は画像の左上を原点とする px、角度は度（0 が右、時計回り）。

```json
{"version": 1, "width": 1344, "height": 768, "bow": [1200, 384],
 "points": [{"id": "t1", "kind": "turret", "x": 820, "y": 300, "angle": 0, "size": 24, "arc": 270},
            {"id": "e1", "kind": "engine", "x": 140, "y": 384, "angle": 180, "size": 40}]}
```

kind は turret・missile・engine・light・bridge・hangar・shield の 7 種。points は 0〜64 件、id は英数と - _ の 1〜32 字で一意、
座標は 0 ≤ x ≤ width-1・0 ≤ y ≤ height-1（画素の位置。bow も同じ）、size 1〜512（既定 16）、arc 0〜360（turret・missile のみ。既定 360）。bow は艦首の位置（向きの基準）。
正規化: angle は四捨五入して 0〜359 の整数に畳み、x・y・size は小数 2 桁（整数なら整数）。doc の width/height は渡した画像の大きさと一致すること。
文字列・bool・NaN の数、未知のキーは拒否。

## 5b. エラーコード（`StarshipError.code`・HTTP の `detail.code`・/ws の error）

422: `invalid_starship_request`（入力の形・範囲・未知のキー）/ `unknown_faction` / `unknown_ship_class` / `unknown_view` / `unknown_concept` / `unknown_stage` /
`invalid_hardpoints`（形・型・arc の種類違い）/ `hardpoint_out_of_image` / `duplicate_hardpoint_id` / `hardpoints_size_mismatch` / `sprite_failed` /
`starship_catalog_invalid`・`starship_concepts_invalid`（同梱 JSON の誤り＝配布の不具合）。
404: `asset_not_found` / `hardpoints_not_found`。fleet は job ごとの失敗を応答の `jobs[].error.code`（`runtime_not_installed` など既存の job のコード）で返す（HTTP は 200）。
画面側の `starship_unavailable`（404）・`starship_invalid_request`（422）は画面が自分で付ける名前で、backend は上のコードを返す。画面は 404/422 の `detail.code` をそのまま出せる。

## 6. 統廃合（評価してから仕上げる）

| 既存 | 扱い | 仕上げる条件 |
|---|---|---|
| `game2d-concept.tsx` の `originals`（SF 原画 7 種の英文） | `creative/concepts.json` へ移し、`catalog` と同じ口から配る。画面は口から読む | 7 種×4 段の指示文が移す前とバイト一致（試験で比較）。画面の E2E が通る |
| `sprite_workspace.py` の ship 題材 | 生成時の様式が人物（`generate_request` の既定 "character"）になっている不具合を直し、ship は object の様式で描く | 直す前後の指示文の差を試験で固定。実生成で人物の語が消えたことを確認 |
| MCP の `subject`（character/object/effect） | `"ship"` を追加（追加のみ） | 契約の試験が通る |

実装の記録（backend 担当・2026-12-13）:
- a: `creative/concepts.json`（originals 7・poses・edit_template）と `starship.concept_brief()`。旧 TS を node で実行して取った 28 文
  （`tests/fixtures/starship/concept_briefs.json`）と 7×4×（追加指定あり/なし）でバイト一致。画面（game2d-concept.tsx）はまだ変えていない。
  画面が移設を終えたら `test_the_live_frontend_still_agrees...` は自動でスキップされる（TS に originals が無くなるため）。
- b: `sprite_workspace.STYLE_SUBJECT`（ship→ship・character→character・prop→object・effect→effect）を候補作りと動作のコマ作りに渡す。
  **設計書の範囲（ship）より広く、prop と effect も同じ不具合（人物の様式）だったので同じ表で直した。**
  ship の様式は object と同じ文（`SUBJECT_PHRASE["ship"]` は object の文）、keep の名詞だけ "ship"。
- c: `SpriteGenerateRequest.subject` と `SpriteAnimateRequest.subject` に "ship" を追加（スキーマの enum も追加のみ）。
| 2D 素材の ship の生成 | 艦船工廠の top_down の brief を使う選択肢を足す（置き換えは評価の後） | 実モデルで両方を各 4 枚作り、HTML で並べて利用者の目で選ぶ |

## 7. 画面（ux1/starship-ui・Fable）

「作る」→「ゲーム素材（2D）」の中の入口（SF 原画と並ぶボタン）から開く 1 画面。§4 の HTTP だけを使う。
流れ: 勢力を選ぶ（8 枚のカード・配色の見本）→ 艦級を選ぶ（複数・大きさの梯子）→ 視点 → 追加の指定 → 生成 →
結果の並び（艦級ごとの列）→ 1 枚を開いて取り付け位置を置く（画像の上をクリック・種類の切り替え・角度）→ 書き出し。
決まり: React + @forge/kit、frontend/src/ に新しいファイル、文は t() で日英、普段使わない設定は expert、
iframe 内で localStorage を使わない、320 px 幅で横にはみ出さない。

## 8. 完了の定義

- `./mf.sh test` と Node 試験・`node frontend/build.mjs --check` の合格
- 別ポート・別 data dir の実画面で、生成（fake worker）→ 取り付け位置 → 書き出しを 320・1280 px で通す
- 実モデル（Z-Image Turbo、未導入なら Klein 4B）で 8 勢力 × 1 艦級を作り、HTML のギャラリーで確認できるようにする
- 実測と NOT TESTED を docs/implementation-status.md に記録
