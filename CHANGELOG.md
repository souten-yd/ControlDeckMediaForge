# CHANGELOG

MediaForge の変更の記録（新しい順）。0.33.24 までの各版は `docs/release-v*.md` にある。0.35.0 以降は版ごとの記録を `docs/release-v*.md` にも置く。

## 0.38.1（2026-12-18）

- メカの動きの流れは、エージェントの道具の start 1 回で裏で最後（または候補選び）まで進むようにしました（#720）。Animate-2 を同じ process で続けて作っても VRAM 不足で落ちないようにしました（#721）。詳しくは `docs/release-v0.38.1.md`。

## 0.38.0（2026-12-18）

- 画像 1 枚 + 動きの手本の動画 → 動画（Wan2.2 Animate-2・`video.character_animate`・#717）と、メカの動きの流れ（簡易図形 → 肉付け → 動画 → コマ → シート・道具 `media.mech.flow.*`・#718）。詳しくは `docs/release-v0.38.0.md`。

## 0.37.5（2026-12-16）

- ゲーム素材（2D）のメカ歩行で、接地中の足の滑りと関節の伸びを抑えるようにしました（#715）。詳しくは `docs/release-v0.37.5.md`。

## 0.37.4（2026-12-15）

- ゲーム素材（2D）に艦船PNGの動きプレビューを追加（#713）。横から見た透過PNG 1枚を選び、待機・巡航・加速で推進光を確認して、現在のモードの透過PNGを保存できます。画像はブラウザ内で処理し、ライブラリやサーバーへは登録しません。詳しくは `docs/release-v0.37.4.md`。

## 0.37.3（2026-12-14）

- おすすめの台帳（config/model-recommendations.json）が配布物に入っておらず、本番でおすすめが空だった。同梱し、配布物の中の場所（_MEIPASS）から読む。backend が読む config がすべて同梱されているかを試験で確かめる。

## 0.37.2（2026-12-14）

評価前でも土台があれば使える・おすすめの印・評価の CLI（#706）。版ごとの説明は `docs/release-v0.37.2.md`。

- 評価に合格しなくても、取り込んだモデル・LoRA は基盤（導入済み・土台あり）があれば使える。指名（manual）では断らず、自動では評価済みを優先し、評価済みが無いときだけ評価前を使う。実測が無い間は安全側の見積もり（重みの合計から多め・cpu_offload・confidence low）で Host に申告する。`healthy` の意味は変えず、別の条件 `usable_unevaluated` / `selectable` で判断。画面・API は「評価前（未計測）」を残す。
- おすすめの印: 台帳 `config/model-recommendations.json`（追加のみ）と、評価に合格した取り込みの自動の印。理由の短い文と、おすすめとは別の欄の商用可否を、設定の表・取り込み画面・生成の選択・API・`./mf.sh model list` に出す。
- `./mf.sh models import --accept-license` も稼働中のサーバーへ頼む（`/local/v1/models/import`）。別 process で Store を開くと稼働中の job が失敗になるため。`--direct` は応答しない隔離 data dir 専用。
- `./mf.sh models evaluate <id>...`: 稼働中のサーバーへ評価を頼む（別 process で data dir を開かない）。口は loopback 限定＋ data dir の鍵（0600）。Host の lease を要る評価は受けない。`--direct` は隔離 data dir 用。
- 試験: Z-Image の取り込みが `diffusers.sdxl`（AutoPipeline）で ZImagePipeline・bf16・guidance 0・9 歩の道を通ることを固定。

## 0.37.1（2026-12-14）

モデル・LoRA を探して取り込む画面（#704）、CLI の取り込み（#702）、Civitai の版つき ID・上限 64GB・キャッシュの再利用（#703）、柔らかいマスクの切り抜きの直し（#701）。版ごとの説明は `docs/release-v0.37.1.md`。

## 0.37.0（2026-12-13）

どの配布元・どの系統のモデルと LoRA でも取り込めるように（#699）し、2D のメカを原画と関節設定から動かせるようにした（#692・#695〜#698）。版ごとの説明は `docs/release-v0.37.0.md`。

### どのモデル・LoRA でも取り込める（#699）

- 配布元の鍵（Civitai・Hugging Face）を `<data_dir>/secrets/<名前>_token`（0600・親 0700）に保存。API は configured だけを返す。env が優先。鍵はその配布元にだけ送る。
- 系統の判別を Z-Image・klein 4B/9B・FLUX.1・Anima・Qwen・Hunyuan ほかへ拡張。土台の無い系統も保存して状態で知らせる。VAE・embedding を種類として保存。
- Z-Image・klein の adapter で LoRA（2 本まで）。Z-Image の既定を bf16・guidance 0・9 歩に。
- jobs が worker へ base_model を送っていなかった不具合を修正。

### 2D のメカ（#692・#695〜#698）

- 原画と関節設定から二脚・四脚の idle・walk・attack・walkAttack を生成。足元の移動量の推定と接地の目盛り。SF 原画の指示・発光アニメ・コマ比較。autotile・ramp・preset・側面の生き物・compare。

## 0.36.0（2026-12-10）

Anima 2B を手動で選んで使えるように（#691）し、JoyAI-Image-Edit-Plus 16B の画像編集を組み込んだ（#693）。版ごとの説明は `docs/release-v0.36.0.md`。

### Anima 2B を available へ（#691）

- R9700 の実測（Turbo 8 歩 1024² 約 16 秒・VRAM 約 15.7 GiB）を台帳へ入れ、state を available（manual_only は維持）にした。以前は experimental のため、manual で指名しても routing が model_unavailable で断っていた。

### JoyAI-Image-Edit-Plus 16B の組み込み

- 専用 runtime `joyai-diffusers`（Diffusers 0.43.0・全行 sha256・Python 3.12）。導入は画面・`POST /api/v1/sprite/runtime/joyai-diffusers`・`./mf.sh env build joyai-diffusers` で同じ結果。未導入なら 503 `runtime_not_installed` に `install`。rocm-torch の固定（diffusers 0.40.0）は上げていない。
- adapter: VAE の encode/decode だけ cuDNN を切る（1 枚目 7〜9 分の固まりを避ける）・出力は正方形 512/640/704/1024 へ寄せて外は断る・潜在 std の停滞（最後の歩で 0.83 以上）を失敗にする・既定は bf16 sequential offload（VRAM 9.4 GiB）。
- 台帳: available・measured・manual_only。job の timeout は 10 分以上。詳細は `docs/release-v0.36.0.md`。

## 0.35.1（2026-12-09）

ChaosDiving の素材づくりで見つかった不具合の直しと、画像から動画（Wan2.2-TI2V-5B）。版ごとの説明は `docs/release-v0.35.1.md`。

### Wan2.2-TI2V-5B の画像から動画（image-to-video）

- `video.generate` に入力画像が 1 枚あれば capability を `video.image_to_video` にし、TI2V-5B（`native.wan2.2`）へ routing する（以前は常に `video.text_to_video` で、画像付きでも画像を使わない動画が返り得た）。2 枚以上は `video.multi_keyframe` を名乗り、持つ runtime が無いので `capability_unavailable`。capabilities の `video.image_to_video` も実態から出す（固定の `video_runtime_not_adopted` をやめた）。
- probe（`wan_ti2v_probe.py`）に `--image` を足し、generate 段で公式の `WanTI2V.i2v` へ渡す。公式の出力寸法は画像の縦横比と `max_area` だけで決まるため、画像を頼まれた縦横比へ中央切り出しし `width*height` を `max_area` に渡す（返る寸法は 32 の倍数へ切り下がり、最後の normalize が頼まれた寸法へ揃える）。encode と generate を別 process に分ける作りは変えていない。
- probe に `--prompt` / `--negative-prompt` も足し、worker が job の intent と negative_prompt を渡す（以前は評価用の固定文が encode にも generate にも使われ、intent が反映されていなかった）。
- 画像を受けない adapter（diffusers.wan2.1-t2v・MiniMax H3）や TI2V-5B 以外の重みへ画像付きで来たら、黙って無視せず worker が断る。
- schemas/job-request.json・docs/api.md・g7-video-runtime.md に「inputs に画像 1 枚で i2v」を追記。

### スプライトの前置きが物・効果まで人物にする不具合（AI-017）

- `STYLE` に「one character centered, full body」が入っていて、generate・edit・variant のすべてに付くため、星灯標・ホログラム標識・泡の輪のような物・効果を頼んでも人物が描かれた（実機で 11 枚中 6 枚）。
- `STYLE` から人物の語を外し「one subject centered, whole subject visible」にした。`media.sprite.generate` に任意の `subject: "character" | "object" | "effect"`（既定 `character`・今までの文面と同一）を足し、object は「one object centered, whole object visible」、effect は「…, no people, no character」を前置きする。`media.sprite.animate` にも同名の `subject` を足した（基準と同じ値を渡す）。`kind=turnaround` は character 固定で、他の値は 422。
- 物・効果には `subject` を付ける旨を schemas・docs（design-game-asset-authoring・game2d-howto・controldeck-pixel-art）へ追記。

### `media.sprite.animate` の custom が 1 コマしか作らない不具合（AI-013）

- `action: "custom"` に `frames: 6` を渡しても 1 コマだけ作り、エラーも warning も出なかった。`poses`（各 1〜500 文字、2〜16 個）を足し、コマごとにその姿勢で同じ基準・同じ seed から描く。`description` は全コマへの共通の追記になる。
- custom で `poses` が無く `frames` がある要求は、黙って 1 コマにせず 422 で断る（「custom はコマごとの姿勢を poses で渡す」）。custom 以外の action に `poses` を渡しても断る。`poses` も `frames` も無い custom は従来どおり 1 コマ。

### スプライト後処理の不具合 3 件（ChaosDiving の素材づくりで見つかった AI-002・006・011）

- **横長の絵が右へはみ出して黙って切れる**（`pixelart.place_on_canvas`）: `anchor="center"` は横も外接矩形の中心で置く（足元＝最下段 2 行の中心では、横に泳ぐ絵の体が片側へはみ出していた）。
  どの anchor でも canvas から切れた画素は数え、`report.clipped_pixels`・`report.warnings` の `sprite_clipped:N`・`checks` の `sprite.clipped` に出す。
- **暗い絵で格子が検出できず `grid_not_detected`**: 同じ要求の他のコマで検出できた幅があれば、それで切り、warning は `grid_estimated_from_other_frames:N`（推定値を使った旨）にする。どのコマでも検出できないときは、生成時の寸法からは推定せず（klein の 1024px は 5px などで式と合わない。誤った幅は絵を黙って壊す）、従来どおり `grid_not_detected`・格子で切らない。`grid_pitch_hint` で `sprite.grid_pitch` の指定を案内する。
- **画像 worker を単体で呼ぶと、描き終えてから `'version'` で落ちる**: 入口で `version`・`weights_hash`・`license` を検査し、欠けていれば生成の前に `worker model is missing required fields: …` で断る。

## 0.35.0 — ゲーム素材（2D）: ドット絵のスプライト・アニメーション・エフェクト・3D モデルからの絵

ゲーム用の 2D 素材を作る機能を足した。画面は 作る → **ゲーム素材（2D）**。OpenCode・MCP からも同じ道具で使える。
既存の画像・3D・動画の機能、公開契約（addon.json の contribution・schemas・asset / provenance）は変えていない。
DB の変更は無く、0.34.0 へ戻しても作った素材は残る。

### できること
- **ドット絵のスプライトを作る**（画面・`media.sprite.generate`）: 説明の文から候補を作り、気に入った 1 枚を選ぶ。
  大きさ・パレット（同梱・自動・自分の色）・向き（1 / 4 / 8）・輪郭線・ディザを選べる（細かい設定はエキスパート）。
  GPU が要る（画像生成と同じ。LLM が GPU を使っているときは順番を待つ）。
- **動きを付ける**（`media.sprite.animate`）: 選んだ 1 枚から、歩く・待つ・攻撃などの動作ごとのコマを作る。
  手続きで作る動きは GPU が要らない。キーフレームから絵を直して作る動きは GPU が要る。コマの並び替え・外す・長さ・ループを画面で直せる。
- **既存の画像をドット絵に整える**（`media.sprite.postprocess`、CPU だけ）: 大きさ・パレット・輪郭・ディザ、
  シート PNG・JSON（Aseprite 形式）・GIF・APNG・RGB565（M5Stack などの小さな画面向け）・zip で書き出す。
- **手続き型のエフェクト**（`media.sprite.vfx`、CPU だけ・Pixelbolt）: 爆発・炎・水などの preset（124 種）と、JSON のレシピから、同じ入力なら同じ画素で作る。
- **3D モデルからドット絵**（`media.sprite.model`、CPU だけ・SpriteKiln）: YAML で書いた 3D モデルを 8 方向・横向きで描く。
  CC0 の見本（knight・gargula）と書き方の手引きを引ける。
- 作ったものには**品質の関門**がかかる（色数・大きさ・透明・コマの揃いなどを数値で確かめ、外れは警告として残す）。

### 入れ方（本番）
- **Node.js 22（約 31 MB）と SpriteKiln の環境（約 150 MB・PyPI から）は、最初から入っていない**。
  画面の ゲーム素材（2D）で、エフェクトを選んだとき（またはエキスパート）に出る「道具を入れる」から入れる。
  MediaForge の中（feature data の `runtimes/`）だけに入り、取得は固定の版・SHA-256 を確かめてから使う。
- 入れる方法は 3 つで同じ結果になる: 画面、`POST /api/v1/sprite/runtime/node`・`/spritekiln`（状態は `GET /api/v1/sprite/runtime`）、
  ソースの checkout の `./mf.sh node build`・`./mf.sh env build spritekiln`。
- 入っていないときの `media.sprite.vfx`・`media.sprite.model` は 503 と、何を入れれば使えるか（`install`）を返す。
- SpriteKiln の環境づくりにはシステムの Python 3.11 以上と、PyPI へつながるネットワークが要る。

### GPU が要るもの・要らないもの
- 要る: スプライトの候補づくり（画像生成）、キーフレームの動き。
- 要らない（CPU だけ）: 整える（postprocess）・エフェクト（vfx）・3D モデル（model）・手続きの動き。

### まだのもの
- **Anima**（アニメ調の画像モデル、Vulkan）: カタログには載っているが、ライセンスの同意が済むまで入れられない（gated）。
- **JoyAI**（ROCm・実験的）・**ドット絵の LoRA**・**SAM 3 によるマスク**: 部品とカタログはあるが、実機での測定が済んでおらず、既定では使わない。
  SAM 3 のモデルは未配線。

## 0.34.0 — 画面の刷新（共通の UI キット・SonicForge と同じ形）

SonicForge 0.7.0 と同じ共通の UI キット（Forge UI Kit 1.0.0）に載せ替え、2 つの Add-on を
同じ見た目・同じ言葉・同じ挙動にそろえた。公開契約（addon.json の contribution・agent tool・
workflow executor・schemas・asset / provenance）は変えていない。モデル・runtime・DB の変更も無い。

### 画面の構成
- 上の段は **作る / ライブラリ / 状況** と、歯車の **設定**、**エキスパート** のスイッチ。携帯は下のタブ。
  以前の「簡易 / 詳細」「素材スイッチ（絵だけの 4 ボタン）」「設定」「下タブ 4 つ」を 1 つの殻にまとめた。
- 「作る」の入口は目的ごとに **画像を作る / 画像を直す / 3D**（＋エキスパートで **動画を作る**）。
  絵と名前で出し、何をする所かを 1 行で添える。
- **3D の入口は 1 つ**（作る → 3D）。以前はヘッダの素材スイッチと下タブの 2 か所にあった。
  旧い URL `/web-blender` は残し、3D の入口を開く。
- 普段は使うものだけを見せる。演出・シーンと見せ方・キャラと画風・使うモデル・LoRA・細かい設定は
  **エキスパート** で開く（隠したものの名前を 1 行で知らせる）。隠した設定を既定から変えてあるときは
  「エキスパートの設定が効いています」と必ず出し、その場で「おまかせに戻す」を押せる。
- 実験的なものは既定で隠す: 試験中の動画の入口、実験的なモデルを含む絞り込み（画像候補・動画候補・すべて）、
  モデルを探して追加、配布用にまとめる、ライブラリのファイル形式での絞り込み（GLB / Blender）。
- **日本語 / 英語**の両方に対応（以前は 3D の一部だけ）。ControlDeck の言語に従い、設定で自分で選ぶこともできる。
- 色・角・間隔・密度・動きは ControlDeck のテーマをそのまま使う（独自の緑はやめた）。

### 整理したもの
- 「GLB を配布用に整える」（旧「3D プロジェクト用に整える」）を、画像を作る画面から 3D の「ファイルを取り込む」へ。
- 「キャラ・画風の登録」を、設定から、使う場所（作る → キャラ・画風）へ。
- 設定は 表示言語 → 画像・動画モデル → Blender の順。モデルの絞り込みは普段「導入済み」「おすすめ」だけ。
- 保存の言葉を分けた: **ダウンロード**（この端末へ）と **書き出し**（ControlDeck のプロジェクトへ）。
- 作った画像の下に「ダウンロード」「この画像を直す」「詳細」。「この画像を直す」はその画像を持って
  「画像を直す」へ移る（以前は「ライブラリから選び直してください」と文を出すだけだった）。
- 旧い 5 タブ時代の `/jobs` `/models` `/profiles` を外した（画面に無い場所を同じ HTML で返していた）。
- 状況は、実行中（進捗・中止・待ちの理由）と履歴に分けた。履歴を消す前に確認を挟む。

### 直した不具合
- **順番待ちの間のホストの 409 を「失敗」にしていた**。ホスト側で Job が先に終わっていたとき
  （ホストの画面で中止したなど）は、失敗ではなく「中止」として閉じる。ログも ERROR にしない。
- **順番待ちの poll が 1 回切れただけで失敗（host_unreachable）にしていた**。音楽の生成が GPU を使っている間に
  画像を頼むと落ちた件の MediaForge 側。一時的な不達（届かない・5xx）は 90 秒まで待ち続ける。
- **待ちの理由を画面が一度も読んでいなかった**。job に `wait`（理由・順番・見込み・使用中の相手）を持たせ、
  キットの JobCard が日本語 / 英語で出す。Add-on の中の順番待ち（前の処理が終わるのを待つ）も区別して出す。
  待ちが許可なしで終わったときは、時間切れ（`resource_wait_expired`）と拒否（`resource_rejected`）を分ける。
- **ControlDeck への書き出しが一度も通っていなかった**。`host.files.export`（複数形）はホストに無い。
  `host.file.export` に直し、名前も空では送らない。
- **「写真を直す」の入口を覚えなかった**。好みの許される値に入っておらず、保存が黙って断られていた。
- **単体表示では好みを何も覚えなかった**（保存の口が無く、メモリだけだった）。
- 表に無い失敗の符号を「うまくいきませんでした」で潰していた。共通の辞書に文があればそれを出す。
- 単体表示のモデル一覧で、実測値の鍵が重複していた（ビルドの警告）。

### 中身
- フロントはビルドする形になった: `node frontend/build.mjs`（`--check` で型・辞書・成果物の古さを検査）。
  esbuild・typescript・playwright は ControlDeck 本体の `frontend/node_modules` への symlink で足り、取得は要らない。
  成果物（`frontend/app.js` `app.css`）はコミットする。three-viewer.js は従来どおり別のビルドで、触っていない。
- 殻・入口・状況・進捗・待ち・確認はキットの React 部品。作る・ライブラリ・設定・3D・ビューア・マスクの中身は
  `frontend/src/legacy/workspace.js`（素の DOM）のまま、キットの色・部品の形に載せてある。
- 橋（handshake・テーマ・安全域・nonce）と通信の張り直しはキットへ寄せ、通信の口は `call()` の 1 つにした
  （ControlDeck の中は WebSocket の RPC、単体表示は同じ名前を HTTP へ読み替え。失敗はどちらも同じ形）。
- 文の日英: 殻は鍵の辞書（`src/messages.ts`）、中身は日本語の文を鍵にした辞書（`src/legacy/en.ts` 890 件 +
  サーバーが返す選択肢 111 件）。`frontend/i18n-tool.cjs` が漏れを見つける。
- 初期 HTML は約 795KB（以前 780KB。キットの React が入った分と、中身を縮めた分がほぼ相殺）。
- 試験: 文字列の一致を見ていた `tests/test_frontend_contract.py`（141 件）を、同じ目的の不変条件
  `tests/test_ui_redesign.py`（19 件）と実ブラウザの `scripts/ui_e2e.mjs`（191 項目）に置き換えた。

### 戻すとき
0.33.24 へ戻しても、作った素材・シーン・好みは残る。0.34.0 で保存した `expert` `locale` の好みは
0.33.24 では読まれない（消えはしない）。
