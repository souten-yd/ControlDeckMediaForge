# メカ工房（Mech Workshop）の設計

2026-12-14 作成。ブランチ `ux1/mech-workshop`（画面の試作と契約。`ux1/starship-foundry` から）。
この文書が画面・backend・道具・CLI の契約の正。変えるときはここを先に直す。
前提: `docs/design-starship-foundry.md`（文明の目録・取り付け位置 hardpoints v1）、`ux1/mech-flow` の `docs/design-mech-flow.md` §7（部品の組み替え・使い分け）。

## 1. 目的と範囲

ロボ（のちに艦も）を **部品ごとに生成し、継ぎ手でつないで組み、今の 2D の関節設定（`frontend/src/game2d-rig.ts`・2 節 IK・
idle / walk / attack / walkAttack）で動かす**。部品は入れ替えられ、作った部品は在庫に残って別の機体へ使い回せる。
造形は文明（18 種・`creative/civilizations.json` の `mech_prompt` / `motifs`）で変わる。

- 遊び方（部品を組み替えて機体を作る）は採るが、**部品の名前・形・見た目は独自**。特定作品を連想させる語を目録に書かない（試験が検査する）。
  特定作品を学習した LoRA は組み込まない（艦船工廠 §2 と同じ）。
- **新しい仕組みを増やさない**: 動きは既存の `pose()`、描画は既存の `renderRig()`、継ぎ手は hardpoints v1 の拡張、job・素材・背景除去・保存は既存。
- 契約は追加のみ（§9 に一覧）。

この段で作ったもの: 目録 `creative/parts.json`、画面（backend は模擬）、組み立てと関節設定への変換（純粋な関数・試験つき）。
作っていないもの（この段）: backend の口・agent tool・CLI・実モデルでの生成。→ 2026-12-14 に backend（口・agent tool・CLI・schemas・pose/renderRig の移植）を実装した（§7・§10・§12）。実モデルでの生成は未。

### 脚の接地補正

歩行・移動攻撃では、足先の軌道・歩幅・ゲーム側の移動量を変えず、2 節が届く範囲まで腰を少し下げる。
装甲の大きさや元の絵・関節情報は変えない。脚だけでは届かない極端な歩幅は、現在と同じく「脚の届かなさ」に表示する。
画面と書き出しの計算を揃え、通常の待機や、既に届く姿勢は変えない。移動攻撃の最初・最後は引き続き歩行と同じコマ。

## 2. 言葉

| 言葉 | 意味 |
|---|---|
| 枠（slot） | 部品の種類。torso・head・arm・leg・back・weapon・turret・bio・special の 9 つ |
| 系統（family） | 作りの流儀。simple（簡易）・standard（標準）・heavy（重装）・bio（生体）・advanced（先進）・experimental（実験） |
| 型（frame） | 機体の型。biped（二脚）・reverse（逆関節）・quad（四脚）・tank（戦車）・hover（ホバー） |
| 部品の型（template） | 目録の 1 項目（枠 × variant × 系統）。文明を掛けて生成する |
| 部品（part） | 生成した 1 個（在庫の 1 件）。1〜3 枚の絵（節 = segment）と、絵ごとの継ぎ手を持つ |
| 継ぎ手（socket） | 部品の絵の上の点。**plug** = 親へ付く点、**socket** = 子を受ける点 |
| 取り付け口（mount） | 型が決める「この枠を、どの親のどの継ぎ手に付けるか」 |
| 設計図（blueprint） | どの部品をどの取り付け口へ付けたか（機体 1 つ分） |

## 3. 部品の目録（creative/parts.json）

```json
{
  "version": 1,
  "slots":    [{"id": "weapon", "label": {"ja": "武器", "en": "Weapon"}, "group": "weapon",
                "variants": [{"id": "ballistic", "label": {...}}, ...]}],
  "families": [{"id": "heavy", "label": {...}, "doctrine": {...}, "prompt": "英語の作りの文"}],
  "frames":   [{"id": "biped", "label": {...}, "doctrine": {...}, "prompt": "...", "gait": "legs",
                "canvas": {"width": 512, "height": 512, "margin": 64}, "scale": 0.6,
                "root": {"mount": "torso", "socket": "hip", "at": [250, 236]},
                "origin": ["hip", "hip_far"], "legs": ["leg", "leg_far"], "arms": ["arm", "arm_far"],
                "motion": {"step": 4, "lift": 14, "joint": 8},
                "mounts": [{"id": "torso", "slot": "torso", "z": 30, "variant": "upright", "required": true,
                            "default": {"on": true, "family": "standard"}},
                           {"id": "arm", "slot": "arm", "z": 70, "parent": "torso", "socket": "shoulder", "required": true, "default": {...}},
                           {"id": "arm_far", "slot": "arm", "z": 70, "parent": "torso", "socket": "shoulder_far", "mirror": "arm", "behind": true},
                           {"id": "weapon", "slot": "weapon", "z": 75, "parent": "arm", "socket": "hand", "variant": "ballistic", "default": {...}}]}],
  "recipes":  [{"id": "default", "label": {...}, "base": "auto", "loras": [], "template": "single", "license": "commercial", "trial": false}],
  "recipe_table": [{"slot": "*", "family": "*", "recipe": "default"}],
  "templates": {"single": "...{motifs}...{part}...{family}...{common}", "sheet": "...", "reference": "..."},
  "common":   {"prompt": "original design, strict side view facing right, ..."},
  "parts":    [{"id": "leg_biped_standard", "slot": "leg", "variant": "biped", "family": "standard",
                "label": {"ja": "標準二脚", "en": "Standard biped leg"}, "prompt": "英語の部品の文",
                "segments": [{"id": "upper", "width": 90, "height": 190, "points": [<継ぎ手 §4>]},
                             {"id": "lower", "width": 80, "height": 190, "attach": "knee", "points": [...]},
                             {"id": "foot",  "width": 130, "height": 56, "attach": "ankle", "points": [...]}]}]
}
```

- **枠 9**: torso（variant: upright・long）・head・arm・leg（biped・reverse・quad・tank・hover）・back・
  weapon（ballistic 実弾・cannon 砲・missile ミサイル・optical 光学・melee 近接）・turret・bio（tail・sac・spines）・special（resonator・anchor・rack）。
  `group` は frame / weapon / special。艦の区画（船体・艦橋・推進器）は同じ書式で枠を足せる（この段では入れていない）。
- **系統 6**。部品の型は今 66 個（枠 × variant × 系統のうち意味のある組）。
- **型 5**。`gait` は `legs`（脚を IK で動かす）か `chassis`（車台。脚の枠に 1 枚の車台が付く）。
  torso と leg の variant は型が決める（二脚の型に四脚の脚は付かない）。ほかの枠の variant は既定の候補で、利用者が変えられる。
- **mounts**: `parent` の部品の `socket` という名の継ぎ手に付く。`mirror` は反対側の写し（同じ部品を使い、`behind` なら奥に暗く描く。
  2D の paper doll の定石・mech-flow §2）。`z` は描く順の既定（大きいほど手前）。`required` でない枠は付け外しできる。
- **部品の絵は側面・右向き**（艦船工廠の side と同じ向き）。節（segments）は動きで別々に回る単位: 腕 = upper・lower、脚 = upper・lower・foot、ほかは main の 1 枚。
  2 枚目以降は `attach` で、前の節のどの継ぎ手に付くかを言う。`width`・`height` は生成後に揃える絵の大きさ（px）、`points` は継ぎ手の初期値。
- **生成の組（recipe）**: `base`（土台。`auto` は既定）・`loras`（`[{id, strength}]`・2 本まで）・`template`（指示文の型: single = 1 部品 1 枚、
  sheet = 分解図の部品シート、reference = 基準の部品を参照編集で揃える）・`license`・`trial`（非商用は試用に分ける）。
  `recipe_table` は「枠 × 系統 → 組」の使い分けの表で、**枠と系統がともに合う行 → 枠だけ → 系統だけ → `*`** の順に選ぶ（`recipeFor`）。
  今は `default` の 1 行だけ。評価（mech-flow §7b）の結果でここを埋める。画面と道具は表を読むだけ。
- **指示文**: `templates[recipe.template]` の `{motifs}` に文明の `motifs`（題材を問わない造形の言葉）、`{part}` に部品の `prompt`、`{family}` に系統の `prompt`、
  `{common}` に共通の後置きを入れる。文明の `mech_prompt` は機体全体の文なので、**全体の参照画（任意）と reference の組の基準画**に使い、部品 1 個の文には `motifs` を使う
  （全体の文を部品に入れると、部品 1 個の絵に機体全体が描かれる）。同じ入力は同じ文（決定論）。最終の言い回しは backend が決め、試験で固定する。

## 4. 継ぎ手（hardpoints v1 の拡張・追加のみ）

部品の絵 1 枚ごとに、艦船工廠と同じ入れ物を持つ: `{"version": 1, "width", "height", "bow", "points"}`。
座標は絵の左上が原点の px、角度は度（0 が右・時計回り）。**足すのは kind `"socket"` と、その点だけが持てる 3 つの鍵**:

```json
{"id": "knee", "kind": "socket", "role": "socket", "x": 45, "y": 165, "angle": 130, "size": 24, "arc": 150, "accepts": ["leg.lower"], "layer": "over"}
{"id": "hip",  "kind": "socket", "role": "plug",   "x": 45, "y": 30,  "angle": 110, "size": 24}
{"id": "eye",  "kind": "light",  "x": 78, "y": 38, "angle": 0, "size": 14}
```

| 鍵 | 意味 |
|---|---|
| `role` | `plug`（親へ付く点。**絵 1 枚に 1 つまで**。胴は土台なので持たない）か `socket`（子を受ける点）。kind が socket のとき必須 |
| `angle` | socket: 子が伸びていく向き。plug: その部品の「親の向きに合わせる軸」。**子の回転 = 親の回転 + socket.angle − plug.angle（+ 設計図の角度）** |
| `arc` | 回転の範囲（度・その向きを中心にした幅。360 は制限なし）。v1 では turret・missile だけだったのを socket にも許す |
| `accepts` | 受けられる枠（`"arm"`）か、同じ部品の節（`"leg.lower"`）。合わなければ `rejected` として知らせる |
| `layer` | 受けた子を手前（`over`・既定）に描くか奥（`under`）か |

- **発光の部位は既存の kind `light`** をそのまま使う（別の書式を作らない）。頭の `eye` が関節設定の `eye`（攻撃の発光の位置）になる。
- 検証（`validateSegment`・backend の `validate_hardpoints` に同じ範囲を足す）: v1 の決まり（id・座標は絵の中・size 1〜512・arc 0〜360）に加え、
  plug は 1 つまで、`role`・`accepts`・`layer` は socket 以外に付けない。
- 既存の 7 種（turret など）の意味・検証は変えない。艦船工廠の画面は socket を出さない（KINDS は変えていない）。

## 5. 機体の設計図（blueprint v1）と組み立て

```json
{"version": 1, "id": "…(保存後)", "name": "", "civilization": "machine", "frame": "biped",
 "mounts": {"torso": {"part": "<part_id>"}, "arm": {"part": "<part_id>", "angle": -12, "scale": 0.66, "behind": false, "z": 70},
            "turret": {"part": null}},
 "motion": {"step": 4, "lift": 14, "joint": 8}}
```

- `mounts` の鍵は型の取り付け口（写しを除く）。`part` が null の枠は付けない。`angle`（付け根の角度の足し引き・度）、`scale`（既定は型の `scale`）、
  `behind`（手足を胴の奥に描く）、`z`（描く順の上書き）は任意。写しは元の取り付け口の値を使う。
- **継ぎ手の位置・向き・回転の範囲は部品に付く値**（同じ部品を使うほかの機体にも効く）。**付け根の角度・大きさ・手前/奥・z・動きの設定は設計図の値**。
- 組み立て（`assemble(blueprint, frame, parts)`・純粋な関数）:
  1. 胴を、型の `root`（胴のその継ぎ手が canvas の `at` に来るよう）に置く。
  2. 取り付け口を親から順に: 子の plug を親の socket に重ね、回転は §4 の式、縮尺は `scale`。行列は `[a, b, c, d, e, f]`（CSS / SVG の matrix と同じ）。
  3. 部品の中の節も同じ式で鎖につなぐ（膝・足首・肘）。
  4. 出力: 置いた絵（`placed`: 行列・回転・奥/手前・明るさ・z・どの層か）、関節（`joints`: canvas の座標・回転の範囲）、発光（`lights`）、足の裏の高さ（`ground`）、問題（`problems`）。
- 問題のコード: `missing`（必須の枠が無い）・`not_ready`・`no_socket`・`no_plug`・`rejected`・`outside`（関節が canvas の外）・`uneven_feet`（脚ごとに足の高さが違う）。
  関節設定へ書くときはさらに `segments`（脚が 3 節・腕が 2 節でない）・`legs`（脚が 2 本か 4 本でない）。
  今の `assemble` が実際に出すのは `missing`・`rejected`・`outside`・`uneven_feet`。ほかは backend の検証のために名前を取ってある。
- 描く順は関節設定の描き方に合わせる: 奥の手足 → 胴まわり（z の順）→ 手前の手足。手に持つ武器は付いた前腕と一緒に動き、前腕のすぐ手前に描く。

## 6. 関節設定（Rig v1）への書き出し

`toRig(assembly, frame, blueprint)` が、既存の `Rig`（`game2d-rig.ts`）と**同じ鍵だけ**の値を作る。`parseRig` をそのまま通り、`pose()` がそのまま動かす。

| Rig の値 | 元 |
|---|---|
| `width`・`height`・`margin` | 型の `canvas` |
| `origin` | 胴の、型の `origin` に挙げた継ぎ手の平均（胴の傾きの中心） |
| `eye` | 発光の部位 `eye`（無ければ最初の light、それも無ければ origin） |
| `legs[i].hip / knee / ankle` | 型の `legs` の順に、脚の 3 節の関節の座標。`behind` は取り付け口の奥/手前 |
| `arms[i].shoulder / elbow` | 型の `arms` の順に、腕の 2 節の関節の座標 |
| `body`・`upper`・`lower`・`foot` | その層の絵の外接の箱をパスにしたもの（重なる箱は重なりの無い箱に分ける。evenodd で穴にならないように） |
| `step`・`lift`・`joint` | 設計図の `motion`（整数・既存の範囲に収める） |

- **層ごとの絵**: 関節設定 v1 は「1 枚の絵をマスクで切り抜く」ので、重なりの下の絵（胴に隠れた腿の付け根など）が無い。部品を別々に作る利点を失わないよう、
  `renderRig(source, rig, action, layers?)` に **任意の 4 つめの引数**を足した（`RigLayerImages`: body・legs[i].upper/lower/foot・arms[i].upper/lower）。
  どの層の絵も `source` と同じ大きさ・同じ座標で、その層の部品だけを描いたもの。渡した層はその絵から切り抜く。渡さない呼び出しは今までと 1 画素も変わらない。
  `toRig` は層ごとの部品の一覧（`layers`）も返し、画面（`mech-render.ts`）と backend が同じ分け方で層の絵を作る。
- 既存の v1 だけを読む相手（2D 素材の「動きを確かめる」など）には `rig.json` と、全部を重ねた `rest.png` を渡せば動く（重なりの下は失われる。これは v1 の限界）。
- 手に持つ武器は前腕の層、頭・背中・砲塔・生体・特殊は胴の層。反対側の写しの層は、作るときに暗くしておく。
- **戦車・ホバー（脚の無い型）は Rig v1 に書けない**（`parseRig` は脚 2 本か 4 本）。`toRig` は `compatible: false`・`problems: [{code: "legs"}]` を返す。
  車台は層 `chassis` に分け、各コマの奥へ動かさずに描く（ホバーは ±3 px 揺らす）。胴と腕は同じ `pose()` で動く。
  書き出しは設計図・部品・動きのコマだけ（`rig` を外す）。Rig 側を広げるか（脚 0 本を許す・`chassis` の層を足す）は §10 の決めること。
- 動きの質の目安（`motionReport(rig, arcs)`・4 動作 × 16 コマ）: `slip`（接地した足の滑り・px・目標 0）、`reach`（脚が届かない長さ。0 より大きいと関節が離れる）、
  `exceeded`（回転の範囲 `arc` を超えた関節）、`seam` / `peak`（ループの継ぎ目の動きと、ほかのコマ間の最大の動き）。

## 7. backend の口（実装済み: `backend/mediaforge/mech.py`・`mech_outputs.py`・`mech_rig.py`・`mech_cli.py`）

モジュール `backend/mediaforge/mech.py`（純粋な関数と検証）と薄い run 関数。艦船工廠と同じく、画面用 `/api/v1/mech/*`・agent 用 `/addon/v1/agent/mech/*`・
埋め込みの RPC `mech.*` が同じ本体を呼ぶ。

| HTTP | RPC | 要求 → 応答 |
|---|---|---|
| `GET catalog` | `mech.catalog` | → `parts.json` の中身 ＋ `civilizations`（id・group・label・doctrine・palette・emissive） |
| `POST brief` | `mech.brief` | `{civilization, template, extra?}` → `{prompt, width, height, recipe}` |
| `POST parts` | `mech.parts` | `{civilization, items: [{template, count 1〜3}], seed?, extra?, model_id?}` → `{batch_id, jobs: [{job_id, part_id, template, index, seed}]}`。1 部品 1 job（既存の image.generate）。`constraints.mech` に文明・型・batch_id |
| `GET part?part_id=` | `mech.part.get` | → 部品の記録（下） |
| `POST part` | `mech.part` | `{part_id, segments: [{id, hardpoints}]}` → 正規化した記録（継ぎ手の保存） |
| `GET inventory?civilization=&slot=` | `mech.inventory` | → `{parts: [記録]}`（できた部品だけ。新しい順） |
| `POST assemble` | `mech.assemble` | `{blueprint}` → `{blueprint（id 付き・正規化）, rig?, problems}`（保存と検証） |
| `POST export` | `mech.export` | `{blueprint, actions?, sizes?, formats?(blueprint・parts・rig・sheet)}` → `{bundle_asset_id, files, job_id}` |

部品の記録:
```json
{"part_id": "…", "template": "arm_heavy", "civilization": "machine", "slot": "arm", "family": "heavy", "recipe": "default", "seed": 12, "state": "ready",
 "job_id": "…", "created_at": "…", "segments": [{"id": "upper", "asset_id": "…", "attach": null, "hardpoints": {<§4>}}]}
```

- 生成の後段（job の中）: 背景を抜く（既存の cut_out）→ 節に分ける（sheet の組は離れた塊ごと、single は 1 枚）→ 目録の `width`×`height` へ揃える →
  継ぎ手は目録の初期値（`templateRecord` と同じ形）。人が画面で直す。
- 保存: 新しい台帳を作らない。部品の記録と継ぎ手は、艦船工廠の hardpoints と同じく元素材の子（operation `mech.part`）として登録し、在庫は素材の検索で出す。
- 書き出しの zip: `blueprint.json`・`parts/<mount>.<segment>.png` と `parts.json`（継ぎ手）・`rig.json`・`rest.png`・`layers/*.png`・
  `sheet_<action>.png`（16 コマ・4 列）と `sheet.json`。`sizes` があれば縮めた版。
- エラー（`detail.code`・`detail.message`。艦船工廠と同じ形）。画面は 404/422 の形の無い応答に `mech_unavailable`・`mech_invalid_request` を自分で付ける。

  | HTTP | code | いつ |
  |---|---|---|
  | 422 | `invalid_mech_request` | 入力の形・範囲の誤り（鍵の過不足・`extra` 1500 字超・`items` 1〜12・`count` 1〜3・`part_id` や `civilization` の形・ホストの path）。応答の形の無い入力も |
  | 422 | `unknown_civilization` / `unknown_part_template` / `unknown_frame` | 目録に無い id |
  | 422 | `invalid_hardpoints` | 継ぎ手の検証（§4）に通らない・絵の大きさと違う・節の指定の誤り |
  | 422 | `invalid_blueprint` | 設計図の形の誤り（未知の取り付け口・写しの取り付け口・範囲外の値）。export では、必須の枠が無い・部品が未完成・継ぎ手が無いとき（`missing`・`not_ready`・`no_socket`・`no_plug`） |
  | 422 | `mech_catalog_invalid` | 同梱の目録が壊れている（配らず拒む） |
  | 404 | `part_not_found` | その部品が無い（生成の job も無い）。継ぎ手の保存では、できていない部品（generating・failed）にも |
  | 404 | `asset_not_found` | 部品の絵の素材が無い |

  部品の記録の `state` が `failed` のとき、記録に `error: {code}` が付く（`media_job_failed` など job の失敗の code、背景を抜いたあとに何も残らなければ `part_empty`）。
- 応答の細部（実装で決まったもの）: `parts` は各件に `part_id`（`part_` + 32 桁の 16 進）・`template`・`index`・`seed`・`job_id`・`status`。agent 版は 1 件ずつ終わりまで待ち、`state` と節の `asset_id` も返す。
  `assemble` は `{blueprint, rig?, problems, asset_ids: [rest.png, zip], job_id}`（`problems` は組み立ての問題と関節設定の問題を 1 つの一覧にしたもの）。
  `export` は `{png_asset_id, bundle_asset_id, files, job_id, rig, problems}`。`brief` は `{prompt, width, height, recipe, mech_prompt}`（生成の大きさは 768×768）。
- 保存の実体（新しい台帳は無い）: 部品の節 1 枚 = 元素材（生成 job の成果物）の子の素材 2 つ（画像と、`hardpoints.json` の zip）。operation `mech.part`・`parameters.mech` に記録（部品の id・型・文明・節・版 `revision`・継ぎ手）。
  継ぎ手の保存は同じ operation の新しい版で、読むときは節ごとに最新の版・絵は最初の版の id。設計図は operation `mech.blueprint`（組んだ絵 + `blueprint.json`）、書き出しは `mech.export`。どれも部品の絵が親。
  生成 job が終わった部品は、最初の `part.get`（または agent の `parts`）で節に分けて登録する（job の中の後段ではなく、取りに来たときに 1 回だけ。同じ記録は 2 度作らない）。
- **agent tool**（addon.json・`schemas/mech-*.json`。追加のみ）: `media.mech.catalog`・`media.mech.parts`・`media.mech.assemble`・`media.mech.export`。
- **CLI**（`./mf.sh mech ...`・`backend/mediaforge/mech_cli.py`）: `catalog`・`brief --civilization --part`・`blueprint validate FILE [--out]`・`rig FILE --out`。
  生成（GPU）は CLI に出さない（艦船工廠と同じ方針）。

## 8. 画面

入口は「作る → ゲーム素材（2D）」の、艦船工廠の隣のボタン（`data-mechws-open`）。1 画面まるごと入れ替わる。手順の帯は 5 段。

1. **文明と型**: 系統の chip（人類・未来・古代・異星）→ 文明のカード（配色の見本）→ 型のカード。既定値のまま「部品を作る」を 1 回押せば部品が揃う。
2. **部品を選ぶ**: 取り付け口ごとの行（開くと、系統の chip・部品の型のカード・候補）。候補を押すと付け替わる（前の候補も残る＝入れ替え）。
   「作り直す」で候補が増える。「ロックする」と、まとめての作り直しから外れる。任意の枠は付け外しできる。「在庫から選ぶ」で在庫へ。
   横に組んだ姿（できた所から組み上がる）。候補の「拡大」で、倍率とチェッカー／黒／白の背景で見られる。
3. **組み立てる**: 組んだ姿の上に継ぎ手の印（44 px の的）。印を押して選び、ドラッグか矢印キー（Shift で 10 px）で動かす。
   動かす点は「受ける点（親）」と「付く点（子）」を切り替える。向き・回転の範囲（扇形で表示）・付け根の角度・大きさ。取り消し／やり直し。
   描く順（胴まわりの前後の入れ替え・手足を胴の奥へ）。拡大・背景・印の表示の切り替え。
4. **動きを見る**: 4 動作を `renderRig` で描いて再生。コマ送り（ボタン・つまみ・矢印キー）・速さ・ループ・拡大・背景・地面の目盛り（機体が進む分だけ流れる。
   足が滑っていないかを目で見る）・全コマの一覧。質の目安（§6）を数値と良好／要確認で出す。歩幅・足を上げる高さ・関節の太さ。
5. **書き出す**: 中身の一覧・動作の選択。エキスパートで縮小の大きさと関節設定の JSON。

**部品の在庫**（頭の右のボタン）: 文明と枠で絞り、拡大して見て、「この機体に使う」で今の機体の合う取り付け口に付ける（別の文明の部品には印）。

決まり: React + @forge/kit、文は `t("mechws.*")` で日英、普段使わないもの（seed・指示文・生成の組・縮小・関節設定の JSON）はエキスパート、
localStorage を使わない、320 px で横にはみ出さない、押す的は 44 px、キーボードで全部操作できる、色は `--fk-*`（例外は絵の背景と絵の上の印）。
艦船工廠の部品（`RadioCards`・`Palette`・`Steps`・`Num`・口の作り `endpoint`・仕事と絵 `jobsAndImages`・`.sf-*` の並べ方）を使う。

## 9. 既存への追加（どれも追加のみ）

| 場所 | 追加 | 既存への影響 |
|---|---|---|
| hardpoints v1 | kind `socket`・鍵 `role` / `accepts` / `layer`・socket の `arc` | 既存の 7 種は不変 |
| `game2d-rig.ts` | `renderRig` の任意の 4 つめの引数 `layers`・型 `RigLayerImages` | 省けば今までどおり（試験 4 本は不変で合格） |
| `starship-client.ts` | `endpoint()`・`jobsAndImages()` を外へ出した | 艦船工廠の通し試験 149 件は合格のまま |
| `starship-foundry.tsx` | `RadioCards`・`Num`・`Palette`・`Steps` を export。`Steps` に段の数と鍵の接頭辞（既定は今までの値） | 同上 |
| `creative/parts.json` | 新規 | — |

## 10. backend の引き継ぎ・決めたこと（2026-12-14 実装・状態を併記）

1. **実装済み** `mech.py`: `parts.json` の読み込みと検証、`brief`、`assemble`・`to_rig`・`motion_report` の移植。**TS の `mech-logic.ts` が正**で、
   `tests/mech-logic.test.mjs` と同じ値になること（TS で作った結果を fixture にして Python と突き合わせる。艦船工廠の concept_briefs と同じやり方）。
2. **実装済み** `validate_hardpoints` に socket を足した（§4・既存の試験は変えずに通る）。
3. **実装済み** `pose()` と `renderRig()` の Python への移植（`mech_rig.py`・Pillow だけ。Chrome との差は試験 `test_mech_render.py` で測る）（書き出しの sheet を backend で描くため）。層ごとの絵で描く。TS の pose の値を fixture にして合わせる。
4. **実装済み（2026-12-14 改・実モデルの生成で分かった問題 A・B の直し）** 生成は**節ごとに別々**（上腕・前腕・手、大腿・下腿・足を別の部品画像として作る＝節の数だけ image.generate。
   1 枚を縦に切り分ける仮の分割は廃止）。節の指示文は目録の `segments[].prompt`（手足の節は「真っ直ぐ縦・上が付け根」、武器は「水平・銃口が右」）、向きは `orient`（vertical / horizontal）。
   生成の大きさは向きで決め（縦長 576×1024・横長 1024×576・ほかは 768²）、モデルの limits（max_width / max_height / max_pixels）へ縦横比のまま縮める（`starship.fit_size`・決め打ちの上限は使わない）。
   背景は既存の後処理（`alpha_intent: required`）で抜き、そのあと `mech_outputs.prepare_segment`（切り詰め → alpha の主軸（PCA）で縦／横へ回す → 節の大きさへ収める）。
   **継ぎ手は実画像の alpha から幾何だけで置く**（`mech_fit.place_points`・LLM なし）: 節は主軸の上端の中央を plug・下端の中央を次の節の socket（端から太さの 0.35 倍だけ内側）、
   胴は首＝上端の中央・肩＝上 2〜3 割・腰＝下端（二脚は左右・四脚の胴長は前後に 2 組）・背中＝左の縁、頭は下端の中央、武器の握りは下端の左寄り（近接は左端の中央・画面で直せる）。
   ほかの点（光る点）は目録の相対位置を輪郭へ写して不透明な画素へ寄せる。置いた値は部品の hardpoints（`parameters.mech.placed = "auto"`）に保存し、画面の手直しは今までどおり新しい版で重ねる。
   目録の値は、自動で置けないとき（絵が空など）の既定。motion_report は組んだ実際の継ぎ手から計算する（機体ごとに値が変わる）。
   応答は部品 1 個につき 1 行（`job_id` は先頭の節・`job_ids` が全部の節）。part.get は全節の job が成功してから登録し、どれかが失敗なら failed・作っている間は generating。
5. **決めたこと（司令塔・実装済み）**: (a) 戦車・ホバー（脚 0 本）は Rig に入れない（`compatible: false`・書き出しから `rig.json` を外し、設計図・部品・sheet だけ）。(b) 部品の文は `motifs`、`mech_prompt` は全体の参照画と基準画（brief が別に返す）。(c) 部品の絵は canvas 512・縮尺 0.6 のまま。(d) `recipe_table` は `default` の 1 行のまま。
   旧い書き方（参考）: (a) 戦車・ホバーを Rig に入れるか。(b) 文明の `mech_prompt` を部品の文にどう使うか。
   (c) 部品の絵の大きさ（今の目録は canvas 512・縮尺 0.6 を前提にした値。実モデルの出力に合わせて直す）。(d) `recipe_table` の中身（評価の後）。
6. 目録の継ぎ手の位置は見本の絵に合わせた仮の値で、実画像には合わなかった。4 の自動配置に置き換えた（目録の値は既定へ下げた）。実モデルの絵での見た目の評価は司令塔が流す。
7. **背景の後処理（2026-12-14）**: 緑（#00b140 など）の背景は、混ぜ戻しの差し引きをやめ、縁（透明との境から 2 画素）の緑の成分を max(赤, 青) まで下げる despill（`cutout._despill_green`）。
   白系の縁が桃色・紫に寄る過補正を避ける。指示文の共通部は「床・接地の影・映り込みなし」を強めた。発光・半透明の部品（`translucent: true`）は Klein Alpha の経路の候補としての印だけ（未実装）。
8. **武器（2026-12-14）**: 「実弾」は実在の銃器に見えるため、指示文では文明ごとの架空の機構（`civilizations.json` の `projectile`・例: レールガン・質量投射器）に言い換え、全武器に「実在の武器に似せない」「水平・銃口が右」を入れた。ラベルは変えない。
9. **動きのシート（2026-12-14）**: 全動作・全コマの外接矩形の和に余白 12 %（長い辺に対して両側）を付けた枠へ全コマを切り詰める（機体がコマの 7〜8 割）。枠は全動作で共通で、sheet.json の `crop` に元のコマの座標を残す。
10. **艦の views**: 目録（1344×768 など）はそのまま、投入時にモデルの limits へ縦横比のまま縮める（Klein 4B は 1024²・max_pixels 1,048,576 で全件 resource_limit だった）。

## 11. 試験と確認

- `tests/mech-logic.test.mjs`（node・12 本）: 目録の形と禁止語、生成の組の選び方、行列、組み立て（付く点と受ける点が重なる・向き・写し・描く順）、
  設計図の値、継ぎ手を動かす計算、継ぎ手の検証、マスク、**関節設定への書き出し（鍵が既存と同じ・`parseRig` を通る・関節の座標 = 継ぎ手の座標・`pose` で 4 動作が有限で滑り 0）**、
  戦車・ホバー、動きの目安。
- `scripts/mech_workshop_ui_e2e.mjs`（Chrome・backend は page.route の模擬・別ポート）: 1280（二脚）と 320（四脚）で通し、390 の英語・ダーク（戦車 → 二脚）、口の無いサーバー。
- `node frontend/build.mjs --check`（型・辞書・成果物）、`node frontend/i18n-tool.cjs missing`。
- backend（2026-12-14）: `tests/test_mech.py`（TS の fixture `tests/fixtures/mech/logic.json` との突き合わせ・目録・指示文・socket・設計図・CLI・契約）、`tests/test_mech_render.py`（Chrome が描いた基準 `tests/fixtures/mech/render/` との画素の差）、
  `tests/test_mech_api.py`（口 3 つの同一性・fake worker での生成 → 在庫 → 継ぎ手の保存 → 組み立て → 書き出し）。fixture は `node scripts/mech_fixture.mjs`、基準画像は `CHROME_BIN=/usr/bin/google-chrome node scripts/mech_render_fixture.mjs` で作り直す（TS を変えたら作り直す。古くなると試験が落ちる）。
- `scripts/mech_workshop_live_e2e.mjs`（画面 → 本物の backend → 偽の生成器）: 部品の生成・継ぎ手の保存・組み立て・動き・書き出しを 1280 px と 320 px で通す。
- backend 追加（2026-12-14）: `tests/test_mech_fit.py`（合成の alpha で向きの整え・継ぎ手の位置・動きの目安が機体で変わること・シートの占有率）、`tests/test_cutout.py`（緑の despill）、`tests/test_starship.py`（fleet の寸法）。
- NOT TESTED: 実モデルでの部品の生成と質（継ぎ手の自動配置の見た目）、ControlDeck の埋め込み（RPC）での動作（Host stub の WebSocket のみ）、iPhone の実機、スクリーンリーダーでの読み上げ。

## 12. backend の実装メモ（2026-12-14）

- Python の assemble / to_rig / motion_report / pose は TS の写しで、同じ fixture で突き合わせる（座標は 0.011 px 以内・pose は 1e-9）。描画（renderRig）は Pillow で、Chrome とは縁の補間が違う（試験は差の平均 2.0 / 255 未満・大きな差の画素 1.5 % 未満）。
- hardpoints の検証は艦船工廠と同じ関数（`starship.validate_hardpoints`）に socket を足した。socket の `arc` は無ければ補わない（制限なし = 360 の意味）。既存の 7 種の既定は変えていない。
- 部品の登録は job の外（最初の `part.get`）で 1 回。節への分割は仮（§10 の 4）。実モデルの絵で評価してから置き換える。`recipe_table` の `sheet` / `reference` の組は文を作るだけで、部品シートの分解・参照編集はまだ繋いでいない。
- 戦車・ホバーの sheet は、Rig に無い車台を各コマの奥に描き足す（画面と同じ）。`rig.json` と `layers/` は出さない。
