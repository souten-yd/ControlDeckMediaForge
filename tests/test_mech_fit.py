"""メカ工房: 節の絵の向きの整え・継ぎ手の自動配置・動きのシートの詰め方・緑の差し引き。

目的: 実モデルの絵（GPU が要る）の代わりに、形の分かる合成の alpha で、(1) 手足・武器が主軸で縦／横へ揃うこと、(2) 継ぎ手が実画像の輪郭に合う場所
      （節の上端・下端の中央、胴の首・肩・腰・背中、頭の首、武器の握り）へ置かれること、(3) 置いた値で組むと動きの目安が機体ごとに変わること、
      (4) 動きのシートが機体を 7〜8 割まで占める大きさに詰まること。
根拠: docs/design-mech-workshop.md §10（実画像で確かめた問題 A・B・E）。
"""
from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from mediaforge import mech, mech_fit, mech_outputs, mech_rig

CAT = mech.raw_catalog()


def template(template_id):
    return mech._template(CAT, template_id)


def canvas(width, height, draw):
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw(ImageDraw.Draw(image))
    return image


def block(width, height, box, shape="rect"):
    def draw(d):
        (d.ellipse if shape == "ellipse" else d.rectangle)(box, fill=(200, 200, 210, 255))
    return canvas(width, height, draw)


def points_of(image, template_id, segment_index=0):
    part = template(template_id)
    return {p["id"]: p for p in mech_fit.place_points(image, part["segments"][segment_index], part)}


# ── 向きを揃える ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("tilt", [-35, -12, 15, 30])
def test_a_tilted_limb_is_turned_upright_by_its_principal_axis(tilt):
    bar = canvas(300, 300, lambda d: d.rectangle((140, 30, 170, 270), fill=(180, 180, 190, 255))).rotate(tilt, resample=Image.BICUBIC, fillcolor=(0, 0, 0, 0))
    angle, elongation = mech_fit.principal_axis(bar)
    assert abs(abs(angle) - 90) > 5 and elongation > 3  # 傾いて届く
    straight = mech_fit.align(mech_fit.trim(bar), "vertical")
    angle, _ = mech_fit.principal_axis(straight)
    assert abs(abs(angle) - 90) < 2.5 and straight.height > straight.width * 3


def test_a_tilted_weapon_is_turned_horizontal_and_a_round_blob_or_other_slot_is_left_alone():
    gun = canvas(300, 300, lambda d: d.rectangle((20, 130, 280, 160), fill=(90, 90, 100, 255))).rotate(-20, resample=Image.BICUBIC, fillcolor=(0, 0, 0, 0))
    flat = mech_fit.align(mech_fit.trim(gun), "horizontal")
    assert abs(mech_fit.principal_axis(flat)[0]) < 2.5 and flat.width > flat.height * 4
    ball = block(100, 100, (10, 10, 90, 90), "ellipse")
    assert mech_fit.align(ball, "vertical") is ball  # 丸い塊は主軸が定まらないので回さない
    assert mech_fit.align(gun, None) is gun


def test_prepare_segment_trims_aligns_and_fits_the_segment_box():
    bar = canvas(600, 400, lambda d: d.rectangle((250, 40, 300, 360), fill=(180, 180, 190, 255))).rotate(25, resample=Image.BICUBIC, fillcolor=(0, 0, 0, 0))
    arm = template("arm_standard")["segments"][0]
    out = mech_outputs.prepare_segment(bar, arm)
    assert out.size == (arm["width"], arm["height"]) and abs(abs(mech_fit.principal_axis(out)[0]) - 90) < 3
    box = out.getchannel("A").getbbox()
    assert box[3] - box[1] >= arm["height"] - 2  # 細い断片にならず、節の高さいっぱいに収まる


def test_prepare_segment_removes_only_a_detached_dark_translucent_floor_shadow():
    segment = next(item for item in CAT["parts"] if item["slot"] == "head")["segments"][0]
    plain = block(180, 190, (45, 20, 134, 120))
    shadow = plain.copy()
    ImageDraw.Draw(shadow).ellipse((55, 155, 125, 165), fill=(42, 28, 38, 110))
    assert mech_outputs.prepare_segment(shadow, segment).tobytes() == mech_outputs.prepare_segment(plain, segment).tobytes()
    for color in ((42, 28, 38, 255), (240, 162, 24, 120)):
        detached = plain.copy()
        ImageDraw.Draw(detached).ellipse((55, 155, 125, 165), fill=color)
        assert mech_outputs.prepare_segment(detached, segment).tobytes() != mech_outputs.prepare_segment(plain, segment).tobytes()


# ── 継ぎ手を輪郭へ置く ────────────────────────────────────────────────────
def test_a_limb_segment_gets_its_plug_at_the_top_centre_and_its_socket_at_the_bottom_centre():
    arm = template("arm_standard")["segments"][0]  # 70 x 150
    image = block(70, 150, (18, 6, 52, 144))  # 中心 x = 35 から外れた細い棒
    p = points_of(image, "arm_standard", 0)
    assert abs(p["shoulder"]["x"] - 35) <= 1 and 6 < p["shoulder"]["y"] <= 6 + 0.2 * 138  # 上端の中央・端から少し内側
    assert abs(p["elbow"]["x"] - 35) <= 1 and 144 - 0.2 * 138 <= p["elbow"]["y"] < 144
    off = block(70, 150, (30, 6, 64, 144))  # 絵が右へ寄っていても、実画像の中央へ付く
    assert abs(points_of(off, "arm_standard", 0)["shoulder"]["x"] - 47) <= 1
    assert (p["shoulder"]["angle"], p["elbow"]["arc"], p["elbow"]["accepts"]) == (80, 150, ["arm.lower"])  # 向き・範囲は目録のまま
    assert segment_ids(arm) == [q["id"] for q in mech_fit.place_points(image, arm, template("arm_standard"))]


def segment_ids(segment):
    return [q["id"] for q in segment["points"]]


def test_a_leg_chain_is_connected_top_to_bottom_and_the_foot_hangs_from_its_top():
    leg = template("leg_biped_standard")
    thigh = points_of(block(90, 190, (25, 10, 65, 180)), "leg_biped_standard", 0)
    shin = points_of(block(80, 190, (20, 10, 60, 180)), "leg_biped_standard", 1)
    foot = points_of(block(130, 56, (10, 10, 120, 50)), "leg_biped_standard", 2)
    assert thigh["hip"]["y"] < 40 and thigh["knee"]["y"] > 150 and shin["knee"]["y"] < 40 and shin["ankle"]["y"] > 150
    assert foot["ankle"]["y"] < 25 and 10 < foot["ankle"]["x"] < 120  # 足首は足の上面
    assert [s["id"] for s in leg["segments"]] == ["upper", "lower", "foot"]


def test_a_torso_gets_neck_shoulders_hips_and_back_from_its_outline():
    image = block(240, 260, (40, 20, 200, 240))  # 胴の外形（上端 20・下端 240・左端 40・右端 200）
    p = points_of(image, "torso_upright_standard")
    assert abs(p["neck"]["x"] - 120) <= 2 and 20 < p["neck"]["y"] < 20 + 0.16 * 220  # 首は上端の中央
    for name in ("shoulder", "shoulder_far"):
        assert 20 + 0.19 * 220 <= p[name]["y"] <= 20 + 0.31 * 220  # 肩は上 2〜3 割
        assert 40 < p[name]["x"] < 200
    assert p["hip"]["y"] > 240 - 0.16 * 220 and p["hip_far"]["y"] > 240 - 0.16 * 220 and p["waist"]["y"] > 240 - 0.16 * 220  # 腰は下端
    assert p["hip"]["x"] < p["hip_far"]["x"] and 40 < p["hip"]["x"] < 200  # 左右（手前・奥）
    assert p["back"]["x"] < 40 + 0.2 * 160 and p["back"]["x"] >= 40  # 背中は左の縁の内側
    assert p["top"]["y"] < 20 + 0.16 * 220
    assert all(image.getpixel((q["x"], q["y"]))[3] > 8 for q in p.values())  # どの継ぎ手も絵の上


def test_a_quadruped_long_torso_puts_two_pairs_of_hips_at_the_front_and_the_rear():
    image = block(320, 170, (10, 20, 310, 150))
    p = points_of(image, "torso_long_standard")
    assert p["hip"]["x"] > 160 > p["hip_rear"]["x"] and p["hip_far"]["x"] > 160 > p["hip_rear_far"]["x"]
    assert abs(p["hip"]["x"] - p["hip_rear"]["x"]) > 120  # 前後に離れている
    assert all(p[k]["y"] > 150 - 0.2 * 130 for k in ("hip", "hip_far", "hip_rear", "hip_rear_far"))


def test_a_head_plugs_at_the_bottom_centre_and_a_weapon_grips_at_the_lower_left():
    head = points_of(block(100, 90, (15, 8, 85, 82), "ellipse"), "head_standard")
    assert abs(head["neck"]["x"] - 50) <= 2 and head["neck"]["y"] > 60
    gun = canvas(220, 84, lambda d: (d.rectangle((10, 20, 210, 44), fill=(90, 90, 100, 255)), d.rectangle((40, 44, 60, 76), fill=(90, 90, 100, 255))))
    w = points_of(gun, "weapon_ballistic_standard")
    assert w["grip"]["x"] < 0.4 * 220 and w["grip"]["y"] > 44  # 握りは左寄りの下
    assert w["muzzle"]["x"] > 200  # 銃口は右端
    blade = canvas(250, 70, lambda d: d.rectangle((10, 25, 240, 45), fill=(200, 200, 210, 255)))
    assert points_of(blade, "weapon_melee_standard")["grip"]["x"] < 40


def test_an_empty_picture_falls_back_to_the_catalog_points():
    part = template("head_standard")
    empty = Image.new("RGBA", (100, 90), (0, 0, 0, 0))
    assert mech_fit.place_points(empty, part["segments"][0], part) == part["segments"][0]["points"]


# ── 置いた継ぎ手で組むと、動きの目安が機体ごとに変わる ──────────────────────
def record_for(template_id, shapes):
    """目録の部品の記録（template_record）へ、合成の絵から置いた継ぎ手を入れる。"""
    part = template(template_id)
    record = mech.template_record(part, "imperial", f"p_{template_id}")
    for segment, template_segment, image in zip(record["segments"], part["segments"], shapes):
        segment["hardpoints"] = mech.validate_segment_doc(mech.segment_doc({**template_segment, "points": mech_fit.place_points(image, template_segment, part)}))
    return record


def report_for(leg_width, leg_length):
    torso = record_for("torso_upright_standard", [block(240, 260, (40, 20, 200, 240))])
    head = record_for("head_standard", [block(100, 90, (15, 8, 85, 82), "ellipse")])
    leg = record_for("leg_biped_standard", [block(90, 190, (45 - leg_width, 10, 45 + leg_width, 10 + leg_length)), block(80, 190, (40 - leg_width, 10, 40 + leg_width, 10 + leg_length)), block(130, 56, (10, 10, 120, 50))])
    arm = record_for("arm_standard", [block(70, 150, (20, 6, 50, 144)), block(64, 150, (20, 6, 44, 144))])
    frame = next(f for f in CAT["frames"] if f["id"] == "biped")
    blueprint = {"version": 1, "civilization": "imperial", "frame": "biped", "motion": dict(frame["motion"]),
                 "mounts": {"torso": {"part": torso["part_id"]}, "head": {"part": head["part_id"]}, "leg": {"part": leg["part_id"]}, "arm": {"part": arm["part_id"]}}}
    value, frame = mech.validate_blueprint(blueprint)
    parts = {r["part_id"]: r for r in (torso, head, leg, arm)}
    assembly = mech.assemble(value, frame, parts)
    exported = mech.to_rig(assembly, frame, value)
    assert exported["compatible"]
    return mech.motion_report(exported["rig"], exported["arcs"])


def test_the_motion_report_follows_the_actual_joints_not_the_catalog_defaults():
    slender, stocky = report_for(12, 120), report_for(30, 170)
    assert slender == report_for(12, 120)  # 決定論
    assert slender != stocky  # 脚の形が違えば値が変わる（どの機体でも同じ値、にはならない）
    assert {r["action"] for r in slender} == set(mech_rig.ACTIONS)
    assert all(r["reach"] >= 0 and r["slip"] >= 0 for r in slender)


# ── 動きのシートの詰め方 ──────────────────────────────────────────────────
def test_the_sheet_is_cut_to_the_union_of_all_frames_so_the_machine_fills_the_cell():
    width = height = 640
    sheet = Image.new("RGBA", (width * 4, height * 4), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    for index in range(mech_rig.COUNT):  # 毎コマ少し動く小さな機体（コマの 1/4 の面積・中央付近）
        x, y = index % 4 * width, index // 4 * height
        shift = index % 4 * 6
        draw.rectangle((x + 220 + shift, y + 190, x + 400 + shift, y + 450), fill=(255, 255, 255, 255))
    assert mech_outputs.occupancy(sheet, width, height) < 0.45  # 詰める前は 1/4 ほど
    box = mech_outputs.sheet_box([(sheet, width, height)])
    cut = mech_outputs.crop_cells(sheet, width, height, box)
    cell = (box[2], box[3])
    assert cut.size == (cell[0] * 4, cell[1] * 4)
    assert 0.7 <= mech_outputs.occupancy(cut, *cell) <= 0.9  # 機体がコマの 7〜8 割
    # 全コマの機体が枠に収まり、欠けない
    for index in range(mech_rig.COUNT):
        x, y = index % 4 * cell[0], index // 4 * cell[1]
        frame = cut.crop((x, y, x + cell[0], y + cell[1])).getchannel("A")
        edge = [frame.getbbox()[0], frame.getbbox()[1], cell[0] - frame.getbbox()[2], cell[1] - frame.getbbox()[3]]
        assert min(edge) >= 1
    count = lambda image: sum(image.getchannel("A").point(lambda v: 255 if v else 0).histogram()[255:])  # noqa: E731
    assert count(cut) == count(sheet)  # 画素は 1 つも失われない


def test_an_empty_sheet_keeps_the_cell_size():
    empty = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    assert mech_outputs.sheet_box([(empty, 100, 100)]) == (0, 0, 100, 100)
