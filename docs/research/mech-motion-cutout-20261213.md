# ロボットの動き・切り出し・3D 経由の調査（2026-12-13）

Claude（Sonnet 3 本・ページを読むだけ）が調べ、Opus が突き合わせた。数値は出典の主張で、自分たちの実測ではない。
「未確認」は一次情報で確かめられなかったもの。使う前に実測する。

## 動き

- 足が滑らず形を保つことを保証できるのは「部品＋関節＋IK」と「3D を経由して描き出す」。
- 編集モデルのコマ描き直しは、MediaForge の実測で四脚の姿勢が変わらず不合格（docs/implementation-status.md）。
- 格子の一括生成は、コマが進むと比率や持ち手がずれる報告がある（https://arxiv.org/html/2412.03685 ほか）。
- 動画モデルでメカを動かすと、見た目の指標は高くても部品の連動・方向・速度の制御が弱い
  （MechVerse https://huggingface.co/papers/2605.14843）。足の滑りが最も目立つ欠点とされる。→ 下書き用に限る。
- 艦・砲塔の実例:
  - Gratuitous Space Battles は、3D から描いた 2D に砲塔を重ね、損傷版も持つ（https://www.positech.co.uk/cliffsblog/?p=267）。
  - Endless Sky は engine/gun/turret（arc・blindspot）・over/under・explode を艦データに持つ
    （https://github.com/endless-sky/endless-sky/wiki/CreatingShips）。
- 足の滑りの測り方は GameAssetStudio の動作レビューを参照済み（https://github.com/JaySpiffy/GameAssetStudio）。
  FMD は足の滑りと比例しないので使わない。

## 切り出し

- 背景:
  - 単色背景で生成し、色で抜く。背景色は四隅から実測し、縁の色かぶりは despill で戻す。
    手順の出典: https://loopsprite.pages.dev/extract/guide-remove-green-background.html 、
    https://buttondown.com/spritix/archive/check-the-transparent-edge-on-a-light-background/
  - 縁と細部は高解像度の matting で仕上げる。候補: BiRefNet HR-matting（MIT）・BEN2（MIT）・ToonOut（MIT、アニメで追加学習）。
  - 商用不可なので採らないもの: RMBG-2.0（CC BY-NC）、ViTMatte の Composition-1k の重み（要確認）。
- 発光・半透明は色で抜くと混ざる。RGBA を生成する道（AlphaAnything の Qwen 版は Apache-2.0、Klein 版は非商用。
  FLUX.2 Klein Alpha の 4B は Apache-2.0）は後の段。
- 部品:
  - SAM 3 は名詞句の概念が対象で、部位レベルの文の指定が効くかは未確認。点・箱の指定と人の確認を組む。
  - Qwen-Image-Layered（Apache-2.0）は層の中身を文で制御できない。探索用。
  - See-through（アニメ人物の 19 部位）は公開物が確認できない。
- 隠れた所: inpaint で補う（Klein 4B の image.inpaint は導入済み）。反対側の脚は手前の部品を流用して暗くする。
- 回転の中心: 2D の既製品は見つからない。隣り合う部品の重なりと円弧のフィットで自作する。
- Claude の公式スキル（anthropics/skills）に、画像の切り出し用のものは見つからない。

## 3D 経由

- ロボットで 3D を経由すると良くなるという公開の実測は無い。
- 近い実例は人型の線画を扱う DrawingSpinUp（https://arxiv.org/html/2409.08615）。53 人の 5 段階評価で、画風の保存 4.53・動きの一貫性 4.55。
- 3D から 2D へ戻すと画風がずれる（ICCV 2025 の occlusion-robust stylization）。
- 部品分割（Hunyuan3D-Part・PartCrafter・OmniPart）と骨の自動推定（UniRig）は CUDA 前提で、R9700 での実績が無い。
- Hunyuan3D 2.1 は EU・英国・韓国で適用外のライセンス。
- 確実に回せるのは trellis.cpp（Vulkan、導入済み）・Blender の組み立て・正射影の描き出し。
- メカは硬い外板なので、重みの自動推定より「部品を剛体として親子付け」の方が破綻が少ない見込み（要実測）。
