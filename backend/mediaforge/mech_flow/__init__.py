"""メカの動きを一続きで作る流れ（mech motion flow）。

簡易図形の機体（proxy）→ 画像編集で肉付け（design）→ 候補から 1 枚（pick）→ 動画（animate）
→ 背景除去のコマ（frames）→ スプライトシート・透過動画（sheet）。

部品を組み立てる旧方式（`mech*.py`・PR #712）には依存しない。実行は既存の job（image.edit・video.generate）を
そのまま使い、ここが持つのは順番・各段の生成物・その由来（provenance / lineage）である。
"""
