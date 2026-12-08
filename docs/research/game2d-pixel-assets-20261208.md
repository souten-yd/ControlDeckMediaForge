# 2D ドット絵・アニメーション素材 AI の調査（2026-12-08）

利用者から受け取った調査メモ（別の AI が作成）の各候補を、一次情報（Hugging Face の API とモデルカード、GitHub の README と LICENSE、PyPI）で確かめた結果。
推測は書かない。確かめられなかったものは「確認できず」とする。重みは取得していない。サイズはカードまたは HF API の値。

調査日: 2026-12-08。GitHub API は途中で匿名の上限に当たったため、一部の「最終更新」は raw ファイルと PyPI で補った（その箇所に明記）。

## 結論（先に）

1. 第一案は「既存の FLUX.2 [klein] 4B の上に LoRA と後処理を足す」で正しい。ただし**現在のカタログは `supports_lora=false`（docs/models.md 778 行付近）**で、LoRA は「未対応」。LoRA を使う前に、klein 4B の経路で LoRA を載せる実装と R9700 での実測が要る。
2. 一番安く効くのは**後処理（グリッド復元・パレット削減）**。MIT で、CPU だけで動き、GPU を取り合わない。
3. 動画（Wan 2.2 + ドット絵アニメ LoRA）は有望だが重い。第二段。
4. メモの 28 件のうち、**名前どおりに確認できなかったもの**が複数ある（下表「確認できず」）。同名の別物が複数あるものも多い。
5. 「FLUX.3 Klein」は実在する（BFL の `flux-3-image-klein`）が、ゲート付きで独自ライセンス。メモの「Black Magik」は確認できず。

## 候補の表

凡例: ○ 確認できた / △ 一部 / × 確認できず。AMD は「根拠のある見込み」で、gfx1201 での実測があるものは無い（MediaForge 側の klein 4B 本体は R9700 で実測済み）。

### A. 統合ツール

| 候補 | 実在と URL | 最終更新 | ライセンス | 依存・AMD・CPU | 価値 |
|---|---|---|---|---|---|
| SpriteKiln（ComfyUI） | ○ `brunocpf/spritekiln`（ComfyUI ノード 41・ワークフロー 30）。**同名の別物が 3 つ**: `LucasJRamos/spritekiln`（YAML の 3D モデルから 8 方向を描画・MIT・PyPI 0.4.0）、`SeaLeee/spritekiln`（README 取得できず） | brunocpf 版は raw で確認（日付は未取得） | コード **GPL-3.0**。モデルは各自のライセンス（README の表はどれも Apache-2.0 と記載、SAM は Meta 独自、MoGe は MIT） | ComfyUI 必須。作者は Apple M5 Pro（MPS）で検証、NVIDIA は「未検証」と自ら記載。**AMD の記載なし**。モデル一式約 73 GB | 設計の読み物として価値が高い（下記）。コードは GPL なので**取り込まない** |
| Sprite Forge（ローカル MCP・Agent Skill） | △ 名前どおりの「ローカル MCP」は確認できず。近いのは (1) `0x0funky/agent-sprite-forge`（Agent Skill・MIT・6632 星・pushed 2026-12-05）、(2) spriteforge.tech（**ホスト型**・従量課金）、(3) `freema/pixelforge-mcp`（Gemini の API キーが要る） | (1) 2026-12-05 | (1) MIT | (1) の画像・動画は API キーか Codex/Grok/Antigravity の CLI 経由（ローカルのモデルではない）。後処理は Python（numpy・Pillow・scipy）+ ffmpeg | 画像モデルではなく**後処理と工程の設計**が価値（下記 Agent Sprite Forge） |
| GameAssetStudio | ○ `JaySpiffy/GameAssetStudio`（208 星・pushed 2026-12-07） | 2026-12-07 | コード MIT（LICENSE 本文で確認。API の判定は NOASSERTION）。重みは別: Wan 2.2 Apache-2.0、MiniMax H3 は**米・英・EU・韓国を除外**、Stable Audio Open Small は年商 100 万ドル未満、TangoFlux は非商用 | **NVIDIA 前提**（RTX 30/40/50・12〜16 GB 以上）。AMD・macOS は「UI だけローカルで、ComfyUI は遠隔」と README が明記。ComfyUI 必須 | メモによれば 12/06 公開の新しいツールで、実績は薄い。ツール 126 本の MCP・Godot/Unity 書き出し・47 タイル・ワークフロー分離は設計の参考。**AMD では動かない前提** |

### B. 静止画（モデル・LoRA）

| 候補 | 実在と URL | 最終更新・版 | ライセンス | サイズ | 依存・AMD・CPU | 価値 |
|---|---|---|---|---|---|---|
| Limbicnation/pixel-art-lora | ○ https://huggingface.co/Limbicnation/pixel-art-lora | 2026-05-28・`0ac8e5c3400af68228811edc324721e25fc26777` | Apache-2.0（LICENSE 同梱）。学習データは CC0 と記載 | 325,280,664 B | 基底は **FLUX.2-klein-4B（蒸留版）= MediaForge の既定と同じ**。diffusers `Flux2KleinPipeline` + `load_lora_weights`。4 step・cfg 1.0・512×512・強度 0.85〜1.4。AMD: 基底が R9700 で実測済みで、LoRA は PEFT の通常経路のため動く見込みが高い（**未実測**）。CPU は klein 4B 本体が重く非現実的 | **第一候補**。トリガー `pixel art sprite, …, game asset, transparent background`。透過は後段（BiRefNet 等）で別途要る可能性（「RGBA」とカードは書くが未検証） |
| adirik/pixel-art-lora-flux.2-klein-4B | ○ https://huggingface.co/adirik/pixel-art-lora-flux.2-klein-4B | 2026-08-04・`cb04fb378e80efc7be0450457714a50292f011d1` | Apache-2.0 | 369,644,416 B | 基底は **klein-base-4B（非蒸留）**。MediaForge の既定は蒸留版なので、載せたときの効きは**未検証**。トリガー `PXART4`。学習は 463 枚・500 step・512px | 予備。Limbicnation で足りなければ比較用 |
| RD Flow 64（271M） | ○ https://huggingface.co/Retro-Diffusion/rd-flow-64 、コード https://github.com/Retro-Diffusion/rd-flow-64 | 2026-11-25・`417cbc4a2719ea016ec2d56c75ee5092dec3985e` | **重み: 独自（rd-flow-64-model-license）= 非商用のみ**。出力は商用利用可だが**出力で他のモデルを学習するのは禁止**。サービス提供・製品への同梱・API 提供は不可。コード: MIT | 描画モデル 541,893,098 B + テキスト側（Qwen3-VL-4B の削減版・Apache-2.0）6,228,214,272 B | 64×64 を直接描く。**CPU のみで動く**（README: Xeon 10 コアで 4 枚 95 秒、RAM 7.6 GB）。GPU は 0.8 GB VRAM。PyTorch 汎用で ROCm 用の記載は無い（MPS・CUDA・CPU の記載のみ） | 小さく GPU を取り合わない。本物の 64×64・透過・パレットを直接出す。**個人利用に限れば可。MediaForge を他者へ配る・有償にするなら不可** |
| LiliPixel V1 190M | ○ https://huggingface.co/Pinkstack/LiliPixel-V1-190M | 2026-12-03・`b0a3cfa5db62396fe1537d4a48f02a00fee1f68a` | OpenMDW-1.1（HF の license 欄）。学習データに Flux 生成物の 710K 枚を含む（データセット名から）。商用の可否はライセンス全文の確認が別途要る | 762,342,688 B | 16/32/64 px。**`trust_remote_code=True` が必須**（テキスト側 voyage-4-nano を初回に自動取得）。約 1 GB で動く。CPU の記載なし | 新しく実績が少ない。任意コード実行になる設定が前提なので、使うなら隔離して中身を読んでから |
| Z-Image Turbo の Pixel Art LoRA（tarn59） | ○ https://huggingface.co/tarn59/pixel_art_style_lora_z_image_turbo | 2025-11-30・`0a5092d1619664d94a5a36784f92db84b3ae62bd` | Apache-2.0 | 170,128,328 B | 基底は Z-Image Turbo。**MediaForge に Z-Image の経路があるかは未確認**（本調査では見ていない）。無ければ経路追加が要る | 経路追加が要るので後回し |
| PIXELART REDMOND（Z-Image Turbo 版） | ○ https://huggingface.co/artificialguybr/PIXELART-REDMOND-ZIMAGETURBO | 2026-07-20・`22dbe26dfc82c03035d313ab55e740d09571d982` | Apache-2.0 | 85,094,896 B | 上と同じ。**SDXL 版 `PixelArtRedmond` もあり（creativeml-openrail-m）**で、メモの名前だけでは区別できない | 同上 |
| FLUX.3 Klein + Black Magik | △ `black-forest-labs/flux-3-image-klein` は実在（2026-11-19・**ゲート付き**・ライセンス名 flux-kommunity-license）。**「Black Magik」は HF 上に確認できず**（`blackmagikstudios.itch.io/grimoire` という別の itch 製品はあるが同一かは不明） | 2026-11-19・`3b767ff9b5261d71645e2ec49d87d298d955238d` | 独自（flux-kommunity-license。全文は未取得。Civitai の記述では非商用） | 本体 11,097,404,512 B（fp8r 6.27 GB・nvfp4 5.28 GB の変種あり）+ テキスト約 8.9 GB | 4B の 2〜3 倍近い。ゲートに利用者の同意が要る | 採らない（独自ライセンス・重い・Black Magik 不明） |

### C. アニメーション

| 候補 | 実在と URL | 最終更新・版 | ライセンス | サイズ | 依存・AMD・CPU | 価値 |
|---|---|---|---|---|---|---|
| Wan 2.2 I2V + Pixel Animate LoRA | ○ https://huggingface.co/styly-agents/Wan2-2-pixel-animate （本体は Wan-Video/Wan2.2・Apache-2.0・pushed 2026-09-21） | LoRA: 2025-12-10・`be894a86acd595f6a1b414796b0b2bfecc793872` | LoRA は Apache-2.0（HF の license 欄）。ただしカード本文は「Wan 2.2 のライセンスに従え」と書き、**欄と本文が食い違う**。本体 Apache-2.0 | LoRA 2,453,769,592 B（同サイズのファイル 2 つ: `…_epoch_95` と `…_model`） | ComfyUI 用ワークフロー付き（`PainterI2V` ノード）。学習は 226 本・600×370・最大 32 フレーム・rank 256。基底の表記がカード内で I2V-14B-480P と I2V-A14B で揺れる。**MediaForge は Wan 2.2 I2V-A14B を評価候補として既に持つ**（docs/models.md）。ROCm: TI2V-5B は R9700 で実測済み、I2V-A14B は未実測。CPU は非現実的 | **第二段**の本命。SpriteKiln は I2V-14B の Q4_K_M + 4 step LoRA で約 450 秒（Apple M5 Pro）と記載 |
| ToonCrafter | ○ https://github.com/Doubiiu/ToonCrafter （旧 `ToonCrafter/ToonCrafter` は移転）、重み https://huggingface.co/Doubiiu/ToonCrafter | コード pushed 2025-03-19、重み 2024-08-01・`7c56c5a23d9f8a9d99398e2a2491fff4bd6cffaf` | コード Apache-2.0 | model.ckpt 10,502,492,136 B（+ sketch_encoder 1.46 GB） | 実写寄りのアニメ 2 枚間補間（512×320）。1 年以上更新なし、CUDA 前提の古い実装。ドット絵向けの学習は確認できず | 採らない |
| Index-AniSora | ○ https://github.com/bilibili/Index-anisora | コード pushed 2026-07-16、重み 2025-10-31・`b134a8e677e4b22269827af7d596a4f2d9d3430a` | Apache-2.0（V3 以降） | V3.2 の high/low 各 57,155,717,592 B（約 114 GB）。12 GB 版は ModelScope の別配布 | Wan 系の派生。**アニメ（セル画調）向け**でドット絵向けではない | 採らない（重く、用途がずれる） |

### D. エージェント向け

| 候補 | 実在 | ライセンス・要点 | 判定 |
|---|---|---|---|
| Aseprite AI Artist | × この名前では確認できず。近いもの: Retro Diffusion の Aseprite 拡張（有償 65 ドル〜）、PixelAI（ローカル SD サーバー）、PixelForgeAI（クラウド） | — | 確認できず |
| Pixelbolt | △ mcpmarket.com の一覧にだけ「ゼロ依存のドット絵・アニメのツールキット（JSON レシピ・CLI・MCP・ローカル画面）」とある。公式のリポジトリは見つからず（mcpmarket は取得が 429 で本文未確認） | 未確認 | 確認できず（一覧の記述のみ） |
| Agent Sprite Forge | ○ https://github.com/0x0funky/agent-sprite-forge | MIT・pushed 2026-12-05・6632 星。Claude Code・Codex・Grok 用スキル。画像・動画は API か Codex/Grok CLI 経由（ローカルのモデルではない）。最後の手段が「コードで描く」 | **設計だけ取り込む**（下記） |
| Agent Skill Pixel Art | △ 単一のものではなく**複数**: `wanshuiyin/…/pixel-art`（SVG のドット絵）、`NousResearch/hermes-agent` の pixel-art（時代別パレット・MIT 由来）、`SpriteCook/skills`（ホスト型 API の使い方）ほか | 個別に違う | 画像モデルではない。採らない |
| Pixel Anims | × 確認できず（商用サイトと別名のツールだけ） | — | 確認できず |

### E. 後処理（AI のドット絵を本物のグリッドへ直す）

| 候補 | 実在と URL | ライセンス・版 | 依存・CPU | 判定 |
|---|---|---|---|---|
| unfake.py | ○ https://github.com/painebenjamin/unfake.py ・ PyPI `unfake` 1.0.7 | **MIT**・PyPI の最新リリースは 2025-10-11 | Python 3.10 以上・Rust 加速（任意）。CPU だけで動く。スケール検出（Kopf & Lischinski 2011）→ 量子化 → ダウンスケール（dominant/median/mode/mean/content-adaptive）・morph・jaggy 除去 | **採る（後処理の第一候補）** |
| Pixel Snapper | ○ https://github.com/Hugo-Dz/spritefusion-pixel-snapper ・ PyPI `pixel-snapper` 0.1.0（2026-06-19・MIT） | **MIT** | Rust（CLI・WASM）。CPU のみ。パレット数を指定可 | **採る（unfake と比較して 1 つに決める）** |
| Pixel Art Fixer | △ 同名が複数: TU Delft 論文の「Pixel Fixer」（帯・ピローシェーディング補正で別物）、itch.io の有償 PixelFixer、`golota60/fixelart`（npm）。メモの意図に合うものは特定できず | 未確認 | — | 確認できず（同機能は unfake / Snapper で足りる） |
| PixelDetector | × 確認できず | — | — | 確認できず |
| PixelPipeline | × 確認できず | — | — | 確認できず |
| Pixel Bench | △ 名前の一致は**ベンチマーク**（LLM が格子を直接出す評価: arXiv 2611.02540 ほか）で、後処理ツールではない | — | — | 採らない（評価の参考のみ） |
| （メモに無いが見つかった） | `proper-pixel-art`（KennethJAllen・MIT・PyPI 2.0.0・2026-10-10・Python 3.11 以上）、`perfectPixel`（FFT でグリッド検出・LICENSE は取得できず） | MIT / 不明 | CPU | 比較対象に加える |

## 採否の推奨

| 候補 | 推奨 | 理由 |
|---|---|---|
| unfake.py / Pixel Snapper / proper-pixel-art | **採る（1〜2 個に絞る）** | MIT・CPU・小さい・モデル不要。GPU を LLM や klein と取り合わない。klein の「ドット絵風」を本物の 1px = 1 ドットへ直すのが要 |
| Limbicnation/pixel-art-lora | **採る（LoRA 対応の実装後）** | 基底が既定と同じ蒸留 klein 4B・Apache-2.0・325 MB。ただし `supports_lora=false` を解く作業と実測が先 |
| Agent Sprite Forge の工程設計 | **採る（コードでなく考え方）** | 「AI にドット絵を描かせず、フラットな絵を描かせて後でドットにする（hibit）」「見本 1 枚から格子を読み戻す（pixel look）」「ループの選別・登録・リタイミング」。MIT なので小さな処理は再実装・引用が可 |
| Wan 2.2 I2V + styly Pixel Animate LoRA | **後で（第二段）** | 効果は大きいが 14B 級で重い。Apache-2.0 で LoRA は 2.5 GB。まず I2V-A14B の ROCm 実測が要る |
| RD Flow 64 | **後で（条件付き）** | CPU で動く利点は大きいが、重みは**非商用のみ**。MediaForge を配布・有償にする計画があるなら同梱不可。個人の手元の評価に限るなら可 |
| tarn59 / PIXELART REDMOND（Z-Image Turbo） | **後で** | Apache-2.0 で小さいが、Z-Image の経路追加が前提 |
| adirik の LoRA | **後で** | 基底が非蒸留で既定と合わない。Limbicnation と並べて比較する場合のみ |
| LiliPixel V1 | **採らない（今は）** | `trust_remote_code`、新しく実績なし、データの出自（Flux 生成物）の確認が要る |
| SpriteKiln（brunocpf） | **コードは採らない・設計は読む** | GPL-3.0・ComfyUI 必須・Apple 機で検証。モデルの組み合わせ（klein + LoRA、Wan + LoRA、SAM3.1、BiRefNet）と測定表が参考になる |
| GameAssetStudio | **採らない（参考のみ）** | NVIDIA 前提・AMD では遠隔 ComfyUI 扱い。MIT なので設計の読み物としては可 |
| FLUX.3 Klein | **採らない** | ゲート付き・独自ライセンス・重い。Black Magik は確認できず |
| ToonCrafter / Index-AniSora | **採らない** | ドット絵向けでない。古い・重い |
| Aseprite AI Artist / Pixelbolt / Pixel Anims / PixelDetector / PixelPipeline | **確認できず** | 実在を確かめられない。名前だけで取り込まない |

## 取り込む順番

1. **後処理を 1 つ決める**（unfake.py と Pixel Snapper を klein の出力と既存の画像 3〜5 枚で比べる）。CPU のみ・モデル取得なし・ライセンス MIT で、最も安全。
2. **klein 4B の LoRA を載せる経路**を作る（`supports_lora` を解き、R9700 で実測）。ここで初めて Limbicnation の LoRA を取得して評価する。評価は実モデル・ゲートウェイ経由（記録の決まり）。
3. **パイプラインの設計**: 「フラットな絵 → 後処理で格子化 → パレット固定 → 透過」を工程にする。Agent Sprite Forge の hibit・pixel look の考え方を使う。
4. **スプライトシート**: svntax-dev の 4 方向歩行 LoRA（`svntax-dev/pixel_spritesheet_4walk_small_lora_v1`・Apache-2.0・92,426,736 B・基底は klein-base-4B）と fal の 2×2 シート LoRA（`fal/flux-2-klein-4b-spritesheet-lora`・Apache-2.0・基底は klein-4B）は SpriteKiln の README で使われているのを見つけた。基底の違い（svntax は非蒸留）に注意。
5. **アニメ（第二段）**: Wan 2.2 I2V-A14B の R9700 実測 → styly の Pixel Animate LoRA を重ねる。
6. 必要なら RD Flow 64 を「個人の手元の評価」だけで試す。

## ライセンスの注意

- **重み・コード・出力は別に判断する**。同じ名前でも 3 つが別々のライセンスになる。
- RD Flow 64 の重みは非商用。出力は商用可だが、**出力で他のモデルを学習してはいけない**。LoRA 学習データへの転用も禁止に当たる。
- SpriteKiln（brunocpf）のコードは GPL-3.0。MediaForge に取り込むと伝播する。コードは読むだけにする。
- GameAssetStudio は MIT だが、同梱の選択肢の中に MiniMax H3（米・英・EU・韓国を除外）と TangoFlux（非商用）がある。真似るなら混ぜない。
- styly の LoRA はカードの欄が Apache-2.0、本文が「Wan 2.2 のライセンスに従え」で食い違う。採るなら著者への確認か、本体の Apache-2.0 に従う判断を記録する。
- LiliPixel の OpenMDW-1.1 は全文を確認していない。
- FLUX.3 Klein の flux-kommunity-license は全文を取得できていない。
- 各 LoRA の学習データの権利（Limbicnation は CC0、adirik は bghira/free-to-use-pixelart）はカードの記述であり、本調査では検証していない。

## 確認できなかったこと（まとめ）

- SpriteKiln は同名が 3 つ以上ある。メモが指すのは ComfyUI の `brunocpf/spritekiln` と推定したが、断定はできない。
- Sprite Forge の「ローカル MCP」、Aseprite AI Artist、Pixelbolt（一覧のみ）、Pixel Anims、PixelDetector、PixelPipeline、Pixel Art Fixer（意図に合うもの）、Black Magik。
- GitHub の API が上限に当たったため、brunocpf/spritekiln と SeaLeee/spritekiln の最終更新日は未取得。
- gfx1201 での実測はどの候補にも無い。AMD の「見込み」は、基底モデルが MediaForge で R9700 実測済みかどうかと、依存が汎用の PyTorch かどうかからの推定である。

---

# 追補（2026-12-08・VFX／スキルチームの実地確認）

前回の調査で「確認できず」とした 8 件のうち、実在・ライセンス・実行を確かめた。取得先は `/data2tb/game2d-upstream/`
（リポジトリには入れない）。外部コードは読んでから動かし、`npm ci` や install スクリプトは走らせていない
（Pixelbolt は実行時依存が 0 なので install 自体が要らない）。ネットワークを使う部分は動かしていない。

## 訂正

前回の表の最終行「Aseprite AI Artist / Pixelbolt / Pixel Anims / PixelDetector / PixelPipeline = 確認できず（実在を確かめられない）」と、
「Sprite Forge の『ローカル MCP』・Black Magik = 確認できず」は誤りだった。GitHub の匿名 API の上限に当たって検索できなかっただけで、
いずれも実在する。認証つきの `gh search repos` と `git clone` で確かめた（PixelDetector は実装チームが取得済み）。
SpriteKiln は同名が 2 つあり、後述のとおり別物。**外部ツールは Web 検索より先に `gh search repos "<名前>"` を引く。**

## 確認結果の表

| ツール | URL | commit | ライセンス | 依存 | 実行 | 判定 |
|---|---|---|---|---|---|---|
| Pixelbolt | skulitom/Pixelbolt | `60c5083fec288845f6abaf5da63ecca835653d17`（0.23.0 系） | MIT（LICENSE あり） | **実行時 0**（Node 20+ の標準 API だけ） | 実行した（下記）。CPU・GPU 不要・ネットワーク不要 | **採る**（VFX の裏方） |
| Aseprite AI Artist | with-pebbly/aseprite-ai-artist | `cd1bd2fa812b7bd2bdfb02c90462d986a33745f8` | MIT（Copyright (c) 2026 with-pebbly） | `@modelcontextprotocol/sdk`・`ws`・`zod` | 実行せず（読むだけ。Aseprite 本体は有償で入れない） | **知識と設計を採る**（コードは使わない） |
| Sprite Forge MCP（Noamcelermajer 版） | Noamcelermajer/comfyui-text-to-sprite-mcp | `3a398aa2da4fde1982061c9d9b5b5ac1aaf799e2` | MIT（モデルごとの表は THIRD_PARTY_NOTICES.md） | numpy・scipy・Pillow（CLIP 順位付けだけ任意で transformers） | 実行せず（ComfyUI・NVIDIA 前提） | **設計を採る**（土台） |
| Sprite Forge MCP（kitepon 版） | kitepon/sprite-forge-mcp | `fdb346d368fb4e79a58a3ec7845658da3ef602a4` | MIT（モデルの出典は docs/models.md。各モデルは未確認） | fastapi・fastmcp・httpx・pillow ほか。Python 3.13 | 実行せず（ComfyUI・約 30GB の GPU 前提） | **台帳の形だけ参考** |
| pixel-anims | dris1153/pixel-anims | `2e217faa5b5c75d1ab864bf21903d8c3438b72f1` | MIT | 実行時 0（site の vite は開発用） | 実行せず | **採らない**（出力が HTML。考え方だけ） |
| PixelPipeline | PeaarLi/ComfyUI-PixelPipeline | `55002622ece5153eab8d485be7a8de5bf64db5d2` | **GPL-3.0-or-later**（LICENSE 691 行。GitHub が NOASSERTION と出す理由は未確認。全文は GPL-3.0 で、先頭にプロジェクト名と著作権の行がある） | `perfect-pixel[opencv]`（PyPI。リポジトリに LICENSE が無く MIT は自己申告） | 実行せず | **コードは使わない**・設計だけ |
| SpriteKiln（LucasJRamos） | LucasJRamos/spritekiln | `17ae0ea8d822b9bb543e539118516ae37d25b114` | MIT | numpy・Pillow・PyYAML（任意で numba・rembg・mcp） | 実行せず | 3D→8 方向の道。**後の段の候補**（下記） |
| SpriteKiln（brunocpf） | brunocpf/spritekiln | 取得せず | **GPL-3.0**（★56・最終 push 2026-10-22） | ComfyUI 必須 | — | **コードは取らない**（前回の判断のまま） |
| Black Magik | blackmagikstudios.itch.io/pixelart-loras | （itch のページ） | 規約は下記 | — | 取得せず | **採らない** |

## Pixelbolt の実測

- 取得: 59MB（大半は docs・showcase・tests）。使う部分は src 3.1MB・bin 104KB・examples 1.2MB。`package.json` の `dependencies` は無い。
  `child_process`・`http`・`fetch` を使うのは MCP サーバ・スタジオ・ブラウザ用プレーヤーだけで、CLI の `compile`/`render` は使わない。
- npm の `pixelbolt@0.23.0`（sha512 `uozk4e8X…CpS2A==`）は同じ版番号でも **git の HEAD と中身が違う**（`validate.js`・`pixel-faults.js` などが無い古い版）。
  このため npm ではなく git の commit を無改変で `vendor/pixelbolt/` へ写して固定した（取得物と同梱物の `fire-explosion` の PNG は SHA-256 が一致）。
- CPU 16 コアで `compile`＋`render --gif --look` の 1 件が **0.4〜1.0 秒**（campfire・explosion・splash・fireball-explosion・fire/ice/lightning/holy-spells・
  electric-arc・healing-circle ほか 13 種）。メモリは Node 1 プロセス。同じ入力は同じ画素（2 回の出力が一致）。
- 出力: シート PNG・atlas JSON（TexturePacker 形式の `frames` ハッシュ。コマごとに `duration`、`animations`、`meta`）・`animations/<名>.png`（APNG）・`gifs/`・`frames/`・
  Godot の `.tres`・CSS・`look.png`（目視用の貼り合わせ）。
- 品質（目視と測定）: 炎・爆発・煙・呪文・氷・雷・回復の円はどれも読める形で、**ドットがそろっている**（半透明の画素が 0、パレットは 9〜10 色、陰影は 3〜4 段）。
  ループの継ぎ目（最終コマ→先頭コマ）の差は連続するコマ同士の差と同程度（campfire: 継ぎ目 62 画素・連続の平均 77 最大 97。magic-swirl: 252 対 230/273。electric-arc: 440 対 280/490）で、
  突き当たりの飛びは無い。`--size 64x64 --frames 8` で寸法と枚数を合わせると「切れた量」を警告で返し、`--expect` で合否を返す。
- 弱い所: 先に作り込まれた型（preset）が中心で、型にない VFX は `fx`/`fluid` のソース JSON を書く必要がある（スキーマは `help schema` で読める）。
  GIF は半透明を持てないので薄い煙は消える（`--background`）。シミュレーション系（fluid・powder・bodies）は小さい寸法でも枚数が多いと数秒かかりうる（実測は上限の範囲で 1 秒前後）。
  1 コマの最大寸法 1024・全体 4,194,304 画素の上限を持つ（MediaForge 側では 256・128 コマに絞った）。

## Aseprite AI Artist（要点。詳細はスキル設計の docs/skill-design-sprite.md）

- MCP 道具は README と docs/TOOLS.md の記載どおり **18**（`run_lua` は既定で隠れた 19 個目）。名詞ごとに `op` を並べる設計（`draw`・`layer`・`frame`・`palette`・`export` など）で、
  「道具を増やすと毎ターンの文脈を食う」という理由を ADR に残している。エラーは `isError` の結果で返し、`code`・`Fix:`（直し方）を付ける。
- **README の「knowledge 62 ファイル」は `rules/`（62 ファイル）のこと**で、`knowledge/` には `palettes.json`（約 2000 パレット。各項目に作者と Lospec の出典）と 5×7 フォントだけがある。
- 検査 `validate` の閾値: 孤立画素 1〜3 は警告・4 以上は誤り、半透明 1 個でも警告、縦隣り 2 色の直線境界が `max(8, 幅/3)` 以上でバンディング、`score = max(0, 100 − 15×誤り − 5×警告)`。
  目視の批評役は 10 点満点で 7 点以上を出荷可とする。
- 写すときは MIT の表示（Copyright (c) 2026 with-pebbly と LICENSE 全文）を残し、各ファイルに出どころ・commit・改変の旨を書く。`palettes.json` は作者名と出典を消さない。
  rules には書籍の数値の引用があり、再許諾は未確認なので長文の写しは避ける。

## Sprite Forge MCP 2 版の比較（要点。提案は docs/design-sprite-recipes-proposal.md）

- Noamcelermajer 版は 9 道具・プロファイル JSON 11 本・約 3,700 行で、**ドット絵の工程（格子検出・OKLab パレット・孤立画素の除去・法線・手続き的な動き・検査・atlas）が実在する**。
  kitepon 版は README が「15 道具」と書くが実際は 62 道具で、中心は Anima・JoyAI によるアニメ調キャラクターの設定画と LoRA 学習。ドット絵の工程はほとんど無い。
  → 土台は Noamcelermajer 版。kitepon 版からは「キャラクター台帳の形」と運用の原則だけを採る。
- どちらもコードは実行していない。ComfyUI・NVIDIA GPU が前提のため。

## pixel-anims

出力が Canvas を使う単一の HTML で、PNG・シートが出ない。ただし「状態機械で拍を決める（待機・溜め・解放・戻り）」「全 DUR を POSE_STEP の倍数にしてループを継ぎ目なしにする」
「パレット 16〜32 色・索引 0 を最暗」「スナップショットで確かめて最大 3 周」という作法は、Pixelbolt のレシピを書くときの手順としてスキルに写す価値がある（考え方のみ・コードは使わない）。

## PixelPipeline のライセンス

リポジトリ直下の LICENSE は GPL-3.0-or-later の全文（Copyright (C) 2026 PearLi）。README は「自分のコードは GPL-3.0-or-later」と明記する。
格子検出は PyPI の `perfect-pixel` に任せていて、そのリポジトリには LICENSE が無い（PyPI の自己申告が MIT）。**コードは使わない**。
MediaForge に入れるなら、実装チームが選んだ自作の後処理（pixelart.py）で足りる。

## SpriteKiln の 2 つ

- `LucasJRamos/spritekiln`（★202・MIT）: YAML の骨格・3D 形状・動きから、**numpy と Pillow だけ（GPU・Blender 不要）で 8 方向のドット絵アニメ**を描く。MCP あり・法線・発光層・Aseprite 形式。
  MediaForge の「手続き型」の第二の柱になりうる（キャラクターの一貫性は 3D のモデルが保証する）。コストは YAML の書き手（LLM）が要ること。今回は取り込まず、**後の段（3A 多方向）の候補として記録**する。
- `brunocpf/spritekiln`（★56・GPL-3.0・ComfyUI）: コードは取らない。

## Black Magik の規約

ページの記載（取得せず・ページの読み取りのみ）: 「Black Magik Pixel Art LoRAs」6 本（16/24/32/48/64/128 の格子）、**FLUX.3 Image Klein 用**、
「生成物は商用・非商用に自由に使える。LoRA ファイル自体は再配布できない」、価格は自由設定（Name your own price）。ライセンスの全文は無い。
→ MediaForge の既定は FLUX.2 klein で FLUX.3 は採らない方針のため**入れない**。再配布禁止なので同梱も不可。
ただし使い方に価値のある知見がある: 「VAE は 16×16 のブロックを 1 つの潜在セルにするので、格子の N に対し **N×16 の寸法で生成して 16 で最近傍に縮める**」
（16→256、24→384、32→512、48→768、64→1024）。これは LoRA の有無に関係なく、klein でドット絵を作るときの**生成寸法の決め方**として実装チームへ渡す価値がある（実測が要る）。
