# sprite-forge 移植: 補助の 3 つ（ToonOut・SAM・講評）と工程の設計（2026-12-08）

上流は kitepon/sprite-forge-mcp（MIT・commit fdb346d）。ComfyUI＋CUDA 前提を、この機械（R9700・gfx1201）の MediaForge へ移す。
拡散モデル（Anima・JoyAI）は別の班（feat/sfport-diffusion）。品質の関門は別の班（feat/game2d-quality-gates）。本書はそれらと重ねない。
**新しい道具・新しい VLM・新しい背景除去の道は作らない**（既存の道具の op と引数、既存のルートで足りるかを先に確かめた）。

## 1. ToonOut（アニメ調の背景除去）— 今は足さない

| 項目 | 内容 |
|---|---|
| 重み | joelseytre/toonout（MIT。BiRefNet のアニメ微調整、arXiv 2509.06839）。ONNX は sprited/birefnet-toonout-onnx（MIT）rev `2ded6fe6`、fp32 974,344,828 B（fp16 492 MB）。GGUF（vision.cpp 用、Vulkan 可）は Acly/BiRefNet-toonout-GGUF F16 440 MB |
| 既存 | `matting.py`＋`worker_packs/image/matte.py`: onnx-community/BiRefNet_lite-ONNX（MIT、224 MB、CPU） |
| 道の候補 | ONNX CPU（既存のワーカーにそのまま載る。実測済み）／vision.cpp の Vulkan（GGUF。GPU の合図の後に比べる）／ROCm PyTorch（不要） |

**同じ入力での比較**（CPU 4 スレッド・onnxruntime 1.29。入力は上流の character-bible.png から切った 6 体を 1024px にし、白地の外側だけを (a) マゼンタ単色 (b) 色の円を散らした背景へ置き換えたもの。正解は元の白地の外側の塗りつぶし。GPU は使っていない）:

| 背景 | モデル | IoU（平均） | 平均絶対誤差 | 1 枚 |
|---|---|---|---|---|
| マゼンタ単色（MediaForge の指示する背景） | lite（既存） | 0.962 | 0.0221 | 6.8 秒 |
| 同上 | ToonOut | **0.971** | **0.0151** | 9.3 秒 |
| 色の円（雑多な背景） | lite（既存） | **0.954** | **0.0257** | 7.2 秒 |
| 同上 | ToonOut | 0.847 | 0.0872 | 9.1 秒 |

見立て: 単色背景では ToonOut がわずかに良い（半透明の縁の量は 22k→15k 画素）。雑多な背景では ToonOut が色の円を前景に残し、lite のほうが良い。目視（3 体）でも両者に決定的な差は無い。
重み 4 倍（974 MB）・約 1.4 倍遅いのに見合う差ではない。**「明らかに良い」を満たさないので既存へ足さない**（決まり: 乱立させない）。
**注意（実装時の罠）**: この ONNX の出力は **すでに sigmoid 済み（0〜1）**。`matte.py` は logits 前提で sigmoid を掛けるので、足すなら「出力が確率か logits か」をモデルごとの記述にする（掛けると全面が 0.5 前後になり、今回の最初の測定はこれで壊れた）。
**再評価**: klein の実出力（GPU の合図の後）で同じ表を取り直す。そこで単色背景でも ToonOut が明確に勝つなら、`MATTING_MODEL_ID` を単一定数から「カタログの matting 用モデルの選択肢」にして足す（別の道は作らない）。

## 2. SAM（文でのマスク作り）— SAM 3 の ggml 版を CPU で、`sam3.cpp`

| 道 | 判断と根拠 |
|---|---|
| ROCm PyTorch（transformers の Sam3） | 動く見込みはあるが、重み facebook/sam3・sam3.1 は gated（手動承認）。rocm-torch ランタイムを SAM のために膨らませる必要も無い。不採用 |
| ONNX | 公開の SAM 3 の ONNX は断片的（text 版は transformers.js 向けの小規模な再配布）。確かな物が無い。不採用 |
| ggml / **sam3.cpp**（PABannier、MIT、`f7ff7d03`） | **採用**。CPU で動く（実測 1 枚約 17 秒・4 スレッド・混雑時）。CUDA/Metal の初期化しか無く **Vulkan の経路は無い**（ggml 本体には Vulkan があるので、`sam3.cpp` へ初期化を足せば可能だが、17 秒で足りるので今は足さない。GPU の合図の後に速度が要るなら検討） |

重み: PABannier/sam3.cpp `sam3-q4_0.ggml` 706,606,590 B（rev `a3892b63`）。ライセンスは **SAM License（Meta、2025-11-19）**: 商用可・再配布は同ライセンスの写しを添える・ITAR/軍事など輸出管理の用途は不可・研究公表は謝辞。
SAM 3.1 は動画の multiplex（追跡）が主で、sam3.cpp の 3.1 は検出のみ・変換が torch 経由。**静止画の「文で指す」には SAM 3 で足りる**ので 3.1 は使わない（上流が 3.1 を選んだ理由は ComfyUI の都合）。
実測（`sam3-server --nogpu`・1024px の絵・`score_threshold=0.3`）: 「red dress」1 件（ドレスだけ）・「hair」1 件・「boots」2 件（両足）・「wooden staff」1 件、いずれも目視で正しい輪郭。0.5 では「red skirt」が 0 件だったので、**既定は 0.3**、0 件は `no_detection` で落とす。
実装: `backend/mediaforge/sprite_mask.py`（検出 JSON→PNG マスク、grow・feather、`restore_outside`、loopback 限定の `detect`）。**入れ方（実装済み）**: `config/sam3-runtime.json`（sam3.cpp `f7ff7d03`・ggml `bce2c1a9` の固定 commit、重みは rev・サイズ・SHA-256 `5dafc790…`）と `scripts/sam3_runtime.py`
が、画面（Game 2D の「道具を入れる」）・`POST /api/v1/sprite/runtime/sam3`・`./mf.sh sam3 build|status` のどれからでも同じ結果で入れる（Node・SpriteKiln と同じ `sprite_runtime.py` の道）。
git・cmake・g++・make が要る。実測: build 約 4 分（4 並列・nice）＋重み 0.7GB。静的リンクの `bin/sam3-server`（3.9MB）。重みは bundle に入れず、
Meta の SAM License・sam3.cpp・ggml の MIT の写しを `runtimes/sam3/licenses/` へ置く（写しの元は `config/licenses/`、bundle に同梱）。
**起動**: `backend/mediaforge/sam3_server.py` が検出のあいだだけ子として起動する（`127.0.0.1`・空きポート・`--nogpu`・nice 5・起動 120 秒/寿命 1800 秒の上限・例外でも止める）。実測: 起動 0.6 秒＋検出 約 16 秒、終了後に子は残らない。

### 差分の版の流れ（既存の道具の中）
`media.sprite.generate` に `kind=variant`（既存の `kind` の値を 1 つ足す。**実装済み**: `sprite_recipes.run_variant`。入力 `region_prompt`・`mask_grow`・`region_threshold`。SAM が無ければ 503 `sam3_runtime_missing`＋入れ方、0 件なら 422 `no_detection`。返事に `source_asset_id`（戻し済みの版）・`mask_asset_id`・`edited_asset_id`）: `base_asset_id`＋`edit_prompt`＋`region_prompt`（「red dress」）。
1. `region_prompt` → SAM のマスク（`sprite_mask.build_mask`、`grow=2`）→ マスクの PNG asset。
2. `image.edit`（`edit_mode=inpaint`＋`strict_edit`・RGBA の `editable_mask_asset_id`・基準画像）で描き直す。**既存の編集モード**（klein が持つのは inpaint。`masked_edit` は FLUX.2-dev だけで klein では 422 になった・2026-12-08 実機）。
3. `restore_outside` で、マスクの外を基準画像の画素へ戻す（差分の版で他が動かない）。
4. 既存の `postprocess_assets` へ。`parents=[base, mask, edit]` で系譜を残す。
`region_prompt` を省くと従来の全体編集（`edit_mode=reference`）。道具は増えない。

## 3. 候補の講評（QwenVL）— 新設しない。既存の `HostCreativeEvaluator`

MediaForge には既に ControlDeck の共有ルート（`HostAIGateway` の `vision.analyze`＝`llm-addon-ai`）を使う `HostCreativeEvaluator`
（`POST /api/v1/creative/evaluate`。0..1 の点・issues・strengths・retry_suggestions、助言のみ）がある。`asset_brief.role=sprite` の評価軸（`subject_identity`）と
「小さくても輪郭が読めるか・背景に埋まっていないか」の問いも `_ROLE_SUITABILITY["sprite"]` にある。QwenVL を ComfyUI で動かす必要は無い。
足すのは使い方だけ: `media.sprite.generate` / `animate` に `candidates: 1..4`（既定 1）を足し、各候補を `evaluator.evaluate`（brief＝sprite）へ通して `rank_score` で並べ、
返事の `ranking`（asset_id・score・issues）に載せる。`vision.analyze` が無ければ `warnings` に `vision_analyzer_unavailable` を足して並べずに返す（失敗にしない）。
秘密の素材は手元の LLM だけで評価される（ControlDeck 側の区分に従う）。

## 4. 工程の対応（sprite-forge の services → MediaForge）

| sprite-forge | MediaForge | 状態 |
|---|---|---|
| idea（文→企画） | `generate` の `enhance_prompt`（`HostAIGateway`） | 既存 |
| sprite（候補を作り ToonOut で透過） | `generate`＋既存の背景除去（cutout/matting） | 既存。`candidates` と講評を足す（§3） |
| 一貫した bible（キャラ台帳・設定画） | `generate kind=turnaround`＋台帳は `base_asset_id`＋provenance の系譜（design-sprite-recipes-proposal §4） | 既存。設定画のパネル（表情・衣装）は `kind=turnaround` の `views` を増やす案（拡散班の編集モデルが決まってから） |
| 差分の版（ダメージ版など） | `generate kind=variant`（§2） | **本設計** |
| 採用の監査 | 品質の関門（別の班）＋§3 の講評。人の採用は asset の `adopted` 印（既存の library の仕組みで足りるか確認。足りなければ別途） | 関門は別班 |
| LoRA 学習（キャラ・画風） | 2A/2B（custom_models）。GPU の合図の後・人の確認 | 後 |

## 5. GPU の合図の後に残る作業
1. klein の実出力で ToonOut と lite を比べ直す（§1 の表の実画像の行）。
2. JoyAI（klein）の `masked_edit` での `kind=variant` の実機確認（拡散班と）。SAM 側（取得・起動・停止・マスク・戻し）は CPU で試験済み。
3. `candidates` の実装と、講評の点が人の目と合うかの実測。
4. 速度が要れば sam3.cpp へ ggml Vulkan の初期化を足して比較（必要なら）。

評価に使った物（取得・コード・結果）は `/data2tb/game2d-upstream/`（`models/`・`sam3.cpp/`・`aux-eval/`。取得は版を固定、`.cache` 込み。MediaForge の本番へは入れていない）。
