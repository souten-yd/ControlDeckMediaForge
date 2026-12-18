"""寸法と定数。評価（whole-first）で使った値のまま。"""

from __future__ import annotations

W, H = 768, 512            # 休み姿勢の絵・手本の動画の寸法（16 の倍数・Wan2.2 が受ける）
MARGIN = 128               # 動きの余白（rig の margin。W + 2*MARGIN = 1024 が上限）
GROUND = 462               # 足の接地の y
BG = (0, 177, 64)          # #00b140 の緑の背景（背景除去の鍵）
BG_HEX = "#00b140"
FPS = 16
FRAME_COUNT = 49           # 4n+1。Wan2.2 の生成の長さ（約 3 秒）
CYCLE = 16                 # 歩きの 1 周のコマ数（rig の COUNT）
ACTIONS = ("idle", "walk", "attack", "walkAttack")
SYSTEMS = ("far_future", "clockwork", "ancient")
TYPES = ("biped", "quad", "reverse")
