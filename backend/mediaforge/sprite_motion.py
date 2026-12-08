"""手続き的な動き（GPU・モデル不要・決定論）。整えたドット絵 1 枚から、待機などの短いループを作る。

編集モデルで 1 コマずつ描くと色も形もぶれる。上下に揺らす・息づかい・揺れ・点滅のような動きは、
整った 1 枚を整数ドットでずらすだけで足りるので、ここで作る（色は増えない・費用ゼロ）。
足りない動き（歩く・殴る・倒れる）だけを編集モデルへ回す（sprite_recipes）。
"""

from __future__ import annotations

from PIL import Image

from .pixelart import ALPHA_THRESHOLD, PixelArtError, pixels

MOTIONS = ("bob", "bounce", "breathe", "shake", "flash")


def _shift(image: Image.Image, dx: int, dy: int) -> Image.Image:
    out = Image.new("RGBA", image.size, (0, 0, 0, 0))
    out.alpha_composite(image, (max(dx, 0), max(dy, 0)), (max(-dx, 0), max(-dy, 0), image.width, image.height))
    return out


def _flash(image: Image.Image, amount: float) -> Image.Image:
    """明るくして、元の色の中で最も近いものへ戻す（新しい色を作らない）。"""
    colours = sorted({p[:3] for p in pixels(image) if p[3] >= ALPHA_THRESHOLD})
    if not colours:
        return image
    out = image.copy()
    src, dst = image.load(), out.load()
    cache: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    for y in range(image.height):
        for x in range(image.width):
            r, g, b, a = src[x, y]
            if a < ALPHA_THRESHOLD:
                continue
            target = tuple(round(c + (255 - c) * amount) for c in (r, g, b))
            if target not in cache:
                cache[target] = min(colours, key=lambda c: sum((u - v) ** 2 for u, v in zip(c, target)))
            dst[x, y] = (*cache[target], 255)
    return out


def motion_frames(base: Image.Image, motion: str, count: int) -> list[Image.Image]:
    """base（RGBA・整形済み）から count コマの 1 周のループ。1 コマ目は base そのまま。"""
    if motion not in MOTIONS:
        raise PixelArtError("unknown_motion", f"motion は {MOTIONS} のどれか")
    if not 2 <= count <= 32:
        raise PixelArtError("invalid_frame_count", "コマ数は 2〜32")
    frames = []
    for i in range(count):
        phase = i / count
        wave = 0.5 - 0.5 * __import__("math").cos(2 * 3.141592653589793 * phase)  # 0→1→0
        if motion == "bob":
            frames.append(_shift(base, 0, -int(wave >= 0.75)))
        elif motion == "bounce":
            frames.append(_shift(base, 0, -int(2 * wave + 0.5)))
        elif motion == "shake":
            frames.append(_shift(base, (1, 0, -1, 0)[i % 4] if count >= 4 else (1, -1)[i % 2], 0))
        elif motion == "flash":
            frames.append(_flash(base, 0.55 * wave) if wave > 0.01 else base.copy())
        else:  # breathe: 上半分だけが 1 ドット持ち上がる
            top = base.getchannel("A").getbbox()
            if top is None:
                raise PixelArtError("empty_sprite", "不透明な画素が無い")
            split = top[1] + (top[3] - top[1]) * 6 // 10
            frame = Image.new("RGBA", base.size, (0, 0, 0, 0))
            frame.alpha_composite(base.crop((0, split, base.width, base.height)), (0, split))
            lift = int(wave >= 0.75)
            frame.alpha_composite(base.crop((0, 0, base.width, split)), (0, -lift) if lift == 0 else (0, 0),
                                  (0, lift, base.width, split))
            frames.append(frame)
    return frames
