# sprite-forge 移植: 拡散モデル 2 本（Anima・JoyAI-Image-Edit-Plus）の設計

日付: 2026-12-08。ブランチ feat/sfport-diffusion。対象は kitepon/sprite-forge-mcp（MIT・commit fdb346d）の
`backend/workflows.py` が ComfyUI＋CUDA で回している生成 2 本。背景除去・SAM・講評は別班（feat/sfport-aux）。

## 結論

| モデル | 道 | 理由（要約） |
|---|---|---|
| Anima 2B（Base v1.0 / Turbo v1.1） | **Vulkan**（既存の sd.cpp 6dcb5bb をそのまま共有） | 上流が対応済み。新しい build も新しい道も要らない。2B で VRAM が軽い |
| JoyAI-Image-Edit-Plus 16B | **ROCm（Diffusers 0.43）** | Diffusers に入っている。sd.cpp には構造も PR も無く、Vulkan では新規実装になり、速さの利点も見えない |
| ポーズ制御（Anima-Control-Pose） | Vulkan（要パッチ・約 100〜200 行）。**第 2 段** | 制御は「VAE 潜在 → 線形 1 枚 → 画素埋め込みに加算」＋ rank16 LoRA だけ |

利用者は Vulkan を推している。Anima は Vulkan で完全にその通りにできる。JoyAI だけは根拠付きで ROCm にした
（Vulkan へ移す条件も下に書く）。

## 1. 調べたこと（一次情報）

### 1.1 Anima

- 配布: `circlestone-labs/Anima`（rev `1bb9a04f`）。2B・Cosmos-Predict2 系 DiT＋Qwen3-0.6B-Base＋Qwen-Image VAE。
  使うファイル: `anima-base-v1.0.safetensors` 4,182,218,328 B・`anima-turbo-v1.1.safetensors` 4,182,230,656 B・
  `qwen_3_06b_base.safetensors` 1,192,135,096 B・`qwen_image_vae.safetensors` 253,806,246 B（合計 9.81 GB。sha256 は catalog に固定）。
- **ライセンス: CircleStone Labs Non-Commercial License v1.2（非商用・非本番）。** 重みの利用・配布は非商用に限る。
  **生成物は商用利用できる**（2(e)）。LoRA・派生物も同じ制限。再配布は全文と Attribution Notice が要る。
  → catalog は `gated: true`。**取得はリーダーの判断を待っている（下の「判断してほしいこと」）。**
  なお vanes430/Anima-Turbo-V1.1-GGUF は Apache-2.0 と名乗るが、非商用の派生なので信用しない（使わない）。
- sd.cpp: `docs/models/anima.md` に対応が書かれ、6dcb5bb にも `src/model/diffusion/anima.hpp` がある。
  関連 issue #1245（Anima）・#1783（Anima Edit は "Supported."）はクローズ。Vulkan で Flash Attention と組み合わせたときの不具合は
  e8e012e で回避し、3973015 で ggml 更新により外れている（どちらも 6dcb5bb の祖先）。
  Turbo の既定は上流 docs で「CFG1・8〜12 歩・euler」。sprite-forge は v1.1 を 4 歩で回しているが、上流の推奨と違うので実機で比べる。
- GGUF: Bedovyy/Anima-GGUF（preview 系のみ）・EternalDragon/Anima-Turbo-V1.2b-GGUF など。v1.0 base・v1.1 turbo の公式 GGUF は無い。
  sd.cpp は safetensors を直接読むので、まず公式 safetensors を使う（量子化の品質評価は別件）。
- AMD の実測報告: Reddit・issue を検索したが Anima の AMD/Vulkan 報告は見つからなかった。**R9700 の時間・VRAM は未測定。**

### 1.2 Anima の制御（ポーズ）

- `xihye/Anima-Control-Pose`（rev `e9b32d17`、`anima_pose_preview2.safetensors` 75,051,096 B）。ライセンスは Anima 継承の非商用。
- 実体（ComfyUI ノード `AnimaControlApply`）: 骨格画像を VAE で潜在にし、`ControlEmbedder`（`Linear(64→2048)`・bias あり）を通した結果を
  **x_embedder（パッチ埋め込み）の出力へ加算**する。残りは rank16 の通常の LoRA（鍵は `diffusion_model.blocks.N....lora_A/B.weight`）。
  1018 テンソルのうち制御用は `control_embedder.proj.{weight,bias}` の 2 つだけ（shape [2048,64]・[2048]、F32）。
- 骨格の作成（DWPose＋YOLOX の ONNX と描画）は Python・CPU で足りる。ONNX は同じ repo の `detector/` にある（別班の道具と共有できる）。
- sd.cpp 6dcb5bb には Anima の制御が無い。既に `control_image → VAE 符号化 → control_latent`（`src/pipeline/image.cpp:249`）の
  配線があり、`AnimaDiffusionExtra`（`model.hpp:67`）へ載せて `AnimaNet::forward` の `x_embedder` 直後に
  `+ strength * control_embedder(control_patches)` を足せば足りる。**見積り: 100〜200 行（C++・6 ファイル）。**
  重みは LoRA ファイルの中にあるので、`control_embedder` を 2 テンソルだけ別読みする小さな読み込みが要る。
  検証は CPU の小さい解像度で可能（重みの取得後）。**既存の 6dcb5bb は壊さず、別 build（`stable-diffusion-cpp-6dcb5bb-animactl-vulkan`）として固定する。**
  上流にこの PR は無い（`gh` で anima・control を検索、open PR 約 40 件に該当なし）。第 2 段として上流へ出す価値がある。

### 1.3 JoyAI-Image-Edit-Plus

- 配布: `jdopensource/JoyAI-Image-Edit-Plus-Diffusers`（rev `c2686460`、**Apache-2.0**、公式）。MMDiT 16B（40 層・hidden 4096）＋
  Qwen3-VL-8B 系の文章/画像エンコーダ＋Wan2.1 VAE（0.25 GB）。1〜6 枚の参照。
  Diffusers 形式の合計は **50.3 GB**（transformer 32.53 GB・text_encoder 17.5 GB）。ComfyUI 形式は
  `jdopensource/JoyAI-Image-Edit-Plus-ComfyUI`（bf16 32.5 GB／int8 convrot 16.4 GB＋エンコーダ 10.1 GB）。
  GGUF は vantagewithai/JoyAI-Image-Edit-Plus-ComfyUI-GGUF（Q4_K_M 11.6 GB・Q8_0 17.7 GB。transformer のみ・ComfyUI-GGUF 形式）。
- **Diffusers には 0.43.0 の時点で `JoyImageEditPlusPipeline` が入っている**（huggingface/diffusers PR #14032・2026-07-08 マージ）。
- **sd.cpp には JoyImage が無い**（issue・PR を `joyai`/`joyimage`/`JoyAI-Image` で検索して 0 件）。Vulkan にするなら
  新しい DiT（40 層の double-stream・Wan 型の時間埋め込み・3D RoPE `[16,56,56]`）、Qwen3-VL の複数画像条件付け、
  Diffusers との数値照合が要る。構造は同じ Qwen-Image 系と近く不可能ではないが、数日〜の新規実装である。
  しかも ComfyUI の int8 convrot は Vulkan では CPU へ落ちる（6dcb5bb の `docs/int8_convrot.md`）ので速さの利点が出ない。
  Q8_0 の 16B は Qwen-Image-2.1（7B・Q8）の実測 51 秒/16 歩から見て、参照付き 30 歩×CFG2 で数分以上と見込まれ、ROCm の int8 と同等かそれ以下。
- ROCm の懸念: JoyAI を ROCm（特に gfx1201）で動かした報告は検索で見つからなかった。**未検証。** ただし MediaForge の klein は
  同じ ROCm の Diffusers で quanto int8 が動いており（int4 は HIP 拡張のビルドで失敗）、同じ道具立てで足りる。
- 採った形: `diffusers.joyimage-edit-plus`。bf16 の transformer が 32.5 GB で 32 GB の VRAM に載らないので、既定は `cpu_offload`
  ＋ quanto int8（transformer 約 16 GB・エンコーダ約 9 GB。成分ごとに VRAM へ出し入れ）。RAM は 91 GB で足りる。
  models.json に `device_mode` を書かないのは、`cpu_offload` を名乗るモデルは実測の山が必須という既存の試験の決まりのため（未測定のうちは adapter の既定 `cpu_offload` に任せ、実測後に書く）。
  int8 を一度作ったら保存して使い回す仕組み（klein の `quantized-weights`）は、効果を測ってから足す。
- **Vulkan へ移す条件**: ROCm で時間・安定性が使い物にならず（目安: 1 枚 10 分超、または gfx1201 で落ちる）、
  かつ上流が JoyImage を入れたとき。そのときはこの adapter の差し替えで済む（catalog の `runtime_adapter` だけ）。

## 2. MediaForge への載せ方（二重の道を作らない）

新しいサービス・スケジューラは作らない。既存の catalog・Broker lease・Jobs・worker の `native_child`（PDEATHSIG）に載せる。

| 仕事 | 経路 | 備考 |
|---|---|---|
| 文から 1 体（イラスト調） | `image.generate` ＋ `model_policy=manual, model_id=circlestone-labs/Anima` | 既定は変えない。`manual_only`・`state=experimental` |
| 同じ人の方向・コマ（編集） | `image.edit`（既存）。klein が既定。JoyAI は `manual` で選ぶ | Anima は編集しない（adapter が断る） |
| 差分・変種（被弾など） | `image.edit` ＋ `image.multi_reference_edit` | JoyAI は最大 6 枚（klein は 4 枚） |

- **Klein との役割**: Klein 4B（Apache・14 GB 級・測定済み）が既定のまま。Anima は「絵柄の違うイラスト生成」の追加選択、
  JoyAI は「参照が多い・同一性が要る編集」の追加選択。置き換えるかは**同じ題材で R9700 の実測を並べてから**決める
  （採用基準は `AGENTS.md` の「効果と処理時間を測って取り込む」）。測るまで `manual_only`。
- **adapter**: `worker_packs/image/adapters/native_anima.py`（新）、`diffusers_joyimage.py`（新）、共通部 `native_vulkan.py`（新・
  Qwen-Image-2.1 の実行環境検証と PDEATHSIG 起動をここへ移し、Qwen adapter も使う。挙動は不変で既存試験が通る）。
  core 側は `NATIVE_VULKAN_ADAPTERS` の 1 つの集合に畳み、`==` の比較 5 か所を置き換えた。
- **LoRA**: `supports_lora=true`・LoRA の系統 `anima` を `normalize_base_model` に追加。LoRA は `<lora:loraN:重み>` と
  `--lora-model-dir`（work 内に symlink）で渡す。上限 4 は worker 既存の決まり。
- **透過**: native Vulkan は不透明化（既存の `alpha.set_opaque`）。透過は既存の背景除去が受け持つ（別班が ToonOut を移す）。
- **Turbo と Base の切り替え**: 1 つの repo に両方あるので 1 モデルにし、歩数が 12 以下なら Turbo（CFG1）、それより多ければ Base（CFG4＋negative）。
  既定は 8 歩の Turbo。sprite-forge の `turbo: bool` は歩数で表せる。
- **sd.cpp の版**: 6dcb5bb（Qwen と共有）。`/data2tb/sfport-sdcpp/build-6dcb5bb` に Vulkan で build 済み
  （`-j 4`・nice 19・2 分程度）。実行環境は `runtime-6dcb5bb/`（バイナリの写し＋`runtime.json`）。
  build の README の例は `AI PRO` だが、この機械の実際の名前は `AMD Radeon AI Pro R9700 (RADV GFX1201)`（`--list-devices` で確認）。
  adapter は完全一致を見るので、`runtime.json` は実測の名前で書く。
- **取得の置き場**: Anima は管理下の取得（9.8 GB < 32 GB の上限）。JoyAI は 50.3 GB で上限を超えるため `ownership=external`
  （HF cache のスナップショットを読むだけ）。取得は `/data2tb/sfport-models/JoyAI-Image-Edit-Plus-Diffusers` へ nice 19 で実行中
  （rev 固定・Apache-2.0）。HF cache への登録は GPU の段で整える。

## 3. 状態（この PR の範囲）

できたもの（GPU・Anima の重み無しで検証できる範囲）:
- sd.cpp 6dcb5bb の Vulkan build（`sd-cli --list-devices` で R9700 を認識。推論はしていない）。
- `NativeAnimaAdapter`・`DiffusersJoyImageEditPlusAdapter`・共通部・catalog/models 登録・LoRA 系統。
- 試験: `tests/test_native_anima.py`（偽の sd-cli で引数・LoRA・失敗の閉じ方・worker 結線）、
  `tests/test_joyimage_adapter.py`（拒否の範囲・台帳）。

まだ無いもの:
- Anima の重みの取得（ライセンス判断待ち）、制御のパッチ。
- （JoyAI は 2026-12-10 に実機で動かし、専用 runtime に分けて組み込んだ。§3.1 に書く。）
- sprite 側の `model_id` 指定（`SpriteGenerateRequest` に任意の生成器を選ぶ項目）。実測で採否が決まってから足す。

### 3.1 JoyAI の組み込み（2026-12-10・R9700 で実測）

- **専用 runtime `joyai-diffusers`**（`runtimes/joyai-diffusers/requirements.txt`・全行 sha256）。rocm-torch は `diffusers==0.40.0`・
  `huggingface-hub==1.28.0` 固定で、0.43 とは両立しない。他のモデルを 0.43 で確かめるまで本流の固定は上げない。導入は
  `sprite_runtime.py` の 1 つの関数（画面・HTTP・`./mf.sh env build joyai-diffusers` が同じ結果）。未導入は 503 `runtime_not_installed` に `install`。
- **cuDNN/MIOpen は VAE の encode/decode の間だけ切る**（コンテキストで包み、例外でも戻す）。Wan VAE の conv3d が MIOpen で 1 枚目に 7〜9 分固まるため。
  全体で切ると transformer が 10 倍以上遅くなる。
- **出力の大きさは正方形の 512・640・704・1024 に寄せ、外は断る**。736 は半分壊れ、768 は雑音（例外なし）。さらに最後の歩の潜在の標準偏差が
  0.83 以上なら失敗にする（正常は 4 歩で 0.73〜0.76、壊れる 768 は 0.844。実地で確かめた）。
- **既定は bf16 + sequential offload**（VRAM 9.4 GiB・RAM 約 49 GB）。int8 + model offload は VRAM 28.8 GiB・RAM 64 GB で、速さも絵も同じ。
- 実測（1024²・4 歩・adapter 経由）: 初回 84 秒（重みがページキャッシュに無い）、2 枚目 45 秒。
- まだ見ていない: 参照 2 枚以上、縦横が違う出力の大きさ、4 歩と 20 歩の客観比較、klein との同題材の比較。

## 4. GPU の合図の後にやること

1. Anima: `runtime.json` の `broker_device_id`（gpu0）と Vulkan 番号 1 を Host の PCI と突き合わせる → Turbo 8 歩・Base 28 歩の 1024²
   を時間・VRAM・RSS で実測（`MIN_VRAM_BYTES` の仮値 8 GiB を実測値に置き換える）→ Turbo 4 歩（sprite-forge の値）と 8 歩を絵で比べる。
   Flash Attention 有無、`bf16: 0`（R9700 の Vulkan は bf16 無し）での型変換の品質を確かめる。
2. Anima＋LoRA（Base 用 LoRA を Turbo に載せたときの効き）。
3. 制御パッチを当てて骨格 1 枚で実測。
4. JoyAI: venv（torch ROCm・diffusers 0.43・optimum-quanto・transformers）→ int8 の初回量子化の時間と RAM 山 →
   1024²・参照 1/3/6 枚・30 歩の時間・VRAM・出来。klein の同題材と並べて採否。
5. 結果は `docs/implementation-status.md` と本書へ追記。

## 5. 判断してほしいこと

- **Anima（非商用ライセンス）の取得**: MediaForge の用途が個人・非商用で、生成物だけを使う（重みを配らない）なら条件に適合する。
  Qwen Research License のときと同じ扱い（研究・評価・個人利用で受け入れ、catalog は gated）でよいか。
  重み・LoRA・制御アダプタは同梱・再配布しない（`./mf.sh` の bundle にも入れない）。
