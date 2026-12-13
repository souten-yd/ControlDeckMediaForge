"""メカ工房の絵（backend/mediaforge/mech_outputs.py の描画・分割と mech_rig.render_rig）。

目的: 書き出しの動きのシート（sheet）を backend で描いても、画面（Chrome の canvas で動く renderRig / renderMotion）と同じ絵になること。
      TS と同じ入力（同じ部品の絵・設計図・動作）の画素の差が小さいこと。生成した 1 枚が節ごとの絵へ分かれること。
根拠: docs/design-mech-workshop.md §6・§10 の 3。基準は node scripts/mech_render_fixture.mjs が Chrome で描いた tests/fixtures/mech/render/（正は TS 側）。
      Chrome と Pillow は縁の補間が違うので、差の平均と大きな差の割合で測る（画素単位の一致は求めない）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from mediaforge import mech, mech_outputs, mech_rig

ROOT = Path(__file__).parents[1]
DIR = ROOT / "tests/fixtures/mech/render"
FIXTURE = json.loads((ROOT / "tests/fixtures/mech/logic.json").read_text(encoding="utf-8"))
INDEX = json.loads((DIR / "index.json").read_text(encoding="utf-8"))
CAT = mech.raw_catalog()


def build(item):
    case = FIXTURE["cases"][item["key"]]
    frame = next(f for f in CAT["frames"] if f["id"] == case["frame"])
    assembly = mech.assemble(case["blueprint"], frame, case["parts"])
    exported = mech.to_rig(assembly, frame, case["blueprint"])
    images = {asset: Image.open(DIR / file).convert("RGBA") for asset, file in item["assets"].items()}
    return assembly, exported, images


def difference(reference: Image.Image, mine: Image.Image) -> tuple[float, float, float]:
    """(平均の差 0〜255・大きな差（どれかのチャンネルが 48 を超える）の画素の割合・絵のある範囲の食い違い（不透明度の差が 128 超の割合））。premultiplied で比べる。"""
    diff = ImageChops.difference(reference.convert("RGBa"), mine.convert("RGBa")).convert("RGBA").tobytes()
    count = reference.width * reference.height
    mean = sum(diff) / (4 * count)
    big = sum(1 for i in range(0, len(diff), 4) if max(diff[i:i + 4]) > 48) / count
    alpha = ImageChops.difference(reference.getchannel("A"), mine.getchannel("A")).point(lambda v: 255 if v > 128 else 0).tobytes()
    return mean, big, sum(1 for v in alpha if v) / count


@pytest.mark.parametrize("item", INDEX, ids=[f"{i['key']}:{i['action']}" for i in INDEX])
def test_the_sheet_drawn_by_the_backend_is_close_to_the_one_chrome_draws(item):
    assembly, exported, images = build(item)
    sheet, width, height = mech_outputs.render_motion(assembly, exported, images, item["action"], item["hover"])
    reference = Image.open(DIR / item["sheet"]).convert("RGBA")
    assert (width, height) == (item["width"], item["height"]) and sheet.size == reference.size == (width * 4, height * 4)
    mean, big, shape = difference(reference, sheet)
    # 実測（biped 1.06・quad 0.57・hover 0.44 / 大きな差 0.74・0.41・0.37 % / 形の食い違い 0.1 % 未満）の約 2 倍を上限にする
    assert mean < 2.0, mean
    assert big < 0.015, big
    assert shape < 0.003, shape
    # 描かれているものが空でないこと（差が小さいのは両方が空だから、を排す）
    assert reference.getchannel("A").getbbox() and sheet.getchannel("A").point(lambda v: 255 if v > 128 else 0).getbbox()


def test_a_worse_sheet_would_be_caught_by_the_measure():
    """測り方が鈍くないこと: 1 コマ分ずらした絵・別の動作の絵は、上の上限を超える。"""
    item = INDEX[0]
    assembly, exported, images = build(item)
    sheet, _, _ = mech_outputs.render_motion(assembly, exported, images, item["action"], item["hover"])
    reference = Image.open(DIR / item["sheet"]).convert("RGBA")
    shifted = ImageChops.offset(sheet, 6, 0)
    assert difference(reference, shifted)[1] >= 0.015
    other, _, _ = mech_outputs.render_motion(assembly, exported, images, "idle", False)
    assert difference(reference, other)[1] >= 0.015


def test_layers_keep_the_picture_under_an_overlap_and_a_layer_left_out_falls_back_to_the_flat_image():
    """層ごとの絵を渡すと、その層だけの絵から切り抜く（重なりの下の絵を失わない）。渡さない層は全部を重ねた絵から切り抜く。"""
    item = INDEX[0]
    assembly, exported, images = build(item)
    flat = mech_outputs.compose_layer(assembly, None, images)
    body = mech_outputs.compose_layer(assembly, exported["layers"]["body"], images)
    layers = {"body": body}
    with_layer, _, _ = mech_rig.render_rig(flat, exported["rig"], "idle", layers)
    without, _, _ = mech_rig.render_rig(flat, exported["rig"], "idle", None)
    assert with_layer.size == without.size and with_layer.tobytes() != without.tobytes()
    # 全部を同じ 1 枚にしたとき、層の指定の有無で絵が変わらない（層を省いた呼び出しは今までどおり）
    same, _, _ = mech_rig.render_rig(flat, exported["rig"], "idle", {"body": flat})
    assert same.tobytes() == without.tobytes()


def test_the_far_side_copy_is_drawn_darker_and_keeps_its_alpha():
    item = INDEX[0]
    assembly, _, images = build(item)
    far = next(p for p in assembly["placed"] if p["shade"] < 1)
    near = {**far, "shade": 1}
    bright, dark = Image.new("RGBA", (assembly["width"], assembly["height"])), Image.new("RGBA", (assembly["width"], assembly["height"]))
    mech_outputs.draw_piece(bright, near, images[far["asset_id"]])
    mech_outputs.draw_piece(dark, far, images[far["asset_id"]])
    assert bright.getchannel("A").tobytes() == dark.getchannel("A").tobytes()
    assert sum(sum(p[:3]) for p in dark.getdata() if p[3] == 255) < sum(sum(p[:3]) for p in bright.getdata() if p[3] == 255)


def test_a_sheet_can_be_shrunk_frame_by_frame():
    item = INDEX[0]
    assembly, exported, images = build(item)
    sheet, width, height = mech_outputs.render_motion(assembly, exported, images, "idle", False)
    small = mech_outputs.fit_cell(sheet, width, height, 64)
    assert small.width % 4 == 0 and max(small.width // 4, small.height // 4) == 64 and small.getchannel("A").getbbox()


# ── 生成した 1 枚 → 節ごとの絵 ─────────────────────────────────────────────
def template(part_id):
    return next(p for p in CAT["parts"] if p["id"] == part_id)


def picture(size=(300, 500), box=(40, 20, 260, 480)):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    image.paste(Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), (200, 40, 40, 255)), box[:2])
    return image


def test_a_one_segment_part_is_trimmed_and_fitted_to_the_segment_size():
    (piece,) = mech_outputs.split_part(picture(), template("head_standard"))
    segment = template("head_standard")["segments"][0]
    assert piece.size == (segment["width"], segment["height"]) and piece.getchannel("A").getbbox()


def test_a_multi_segment_part_is_split_by_the_segment_heights_into_the_segment_sizes():
    pieces = mech_outputs.split_part(picture(), template("leg_biped_standard"))
    sizes = [(s["width"], s["height"]) for s in template("leg_biped_standard")["segments"]]
    assert [p.size for p in pieces] == sizes and all(p.getchannel("A").getbbox() for p in pieces)


def test_an_empty_picture_is_refused():
    with pytest.raises(mech.MechError) as caught:
        mech_outputs.split_part(Image.new("RGBA", (64, 64), (0, 0, 0, 0)), template("head_standard"))
    assert caught.value.code == "part_empty"
