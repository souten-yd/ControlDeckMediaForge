# MediaForge 0.38.0

## 画像 1 枚 + 動きの手本の動画 → 動画（#717）
- `video.generate` に「画像 1 枚 + 動画 1 本」を渡すと、画像の見た目のまま、手本の動きをなぞった動画を作ります（`video.character_animate`）。モデルは Wan2.2 Animate-2 14B 蒸留版（Apache-2.0）。
- 実測（R9700）: 768x512・49 コマ・10 steps で約 4.5 分、VRAM の最大は約 21GiB。
- 既存の diffusers 0.43 の runtime（joyai-diffusers）で動きます。新しい runtime の導入は要りません。重み（約 46GB）は共有のモデル置き場に置きます。

## メカの動きの流れ（#718）
- 系統（超未来・軍用重装・古代文明）×型（二脚・四脚・逆関節）×動きを選ぶと、簡易図形 → 肉付け（Klein 4B・候補から選ぶ）→ 動画（Animate-2）→ 背景を抜いたコマ → スプライトシート・透過動画まで一続きで作ります。
- 武器は実在の銃に似せない、系統ごとの架空のものにしています。
- エージェントの道具 `media.mech.flow.start` / `status` / `pick`、HTTP `/api/v1/mech-flows`、CLI `./mf.sh mech-flow` から使えます。生成の開始は GPU の貸し出しが要るため、エージェントの道具から行います（CLI は状態の確認・選択・取り消し）。

公開 API・道具・スキーマは追加のみです。データベースには `mech_flows` 表が加わります。
