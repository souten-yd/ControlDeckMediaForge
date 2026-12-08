"""ドット絵の後処理（決定論・CPU）。目的: AI 画像の滲んだ大きなドットを正しい格子へ戻し、
大きさ・パレット・透過・足元・シート出力を保証する。根拠: docs/design-game-asset-authoring.md の 2D の章。
実機の画像は GPU 合図後に別途（この試験は合成画像だけ）。"""
import io
import random

from PIL import Image, ImageDraw, ImageFilter

from mediaforge import pixelart as pa
from mediaforge import spritesheet as ss


def sprite(n=24, arm=0):
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((8, 4, 15, 11), fill=(230, 190, 150, 255))
    d.rectangle((6, 12, 17, 20), fill=(40, 80, 200, 255))
    d.rectangle((7, 21, 9, 23), fill=(90, 50, 20, 255))
    d.rectangle((14, 21, 16, 23), fill=(90, 50, 20, 255))
    d.point((10, 7), fill=(0, 0, 0, 255))
    d.point((13, 7), fill=(0, 0, 0, 255))
    if arm:
        d.rectangle((18, 12, 18 + arm, 14), fill=(230, 190, 150, 255))
    return im


def ai_like(sp, pitch, width=1024, blur=1.2, noise=6, seed=1):
    rnd = random.Random(seed)
    big = Image.new("RGB", (width, width), (255, 0, 255))
    r = sp.resize((int(sp.width * pitch), int(sp.height * pitch)), Image.Resampling.NEAREST)
    big.paste(r, (130, 70), r)
    big = big.filter(ImageFilter.GaussianBlur(blur))
    px = big.load()
    for y in range(width):
        for x in range(width):
            v, g, b = px[x, y]
            px[x, y] = (max(0, min(255, v + rnd.randint(-noise, noise))), g, b)
    return big


def test_grid_is_recovered_for_blurred_fractional_dots():
    sp = sprite()
    for pitch in (6.5, 8.3, 10.0, 12.7):
        grid = pa.detect_grid(ai_like(sp, pitch))
        assert grid.detected, pitch
        assert abs(grid.x.pitch - pitch) < 0.4, (pitch, grid.as_dict())


def test_snap_returns_the_original_cells():
    sp = sprite()
    img = ai_like(sp, 8.3)
    cells = pa.snap_to_grid(img, pa.detect_grid(img))
    # 背景（マゼンタ）以外の範囲を、元のスプライトの外接枠と比べる
    box = sp.getchannel("A").getbbox()
    truth = sp.crop(box)
    found = None
    for ox in range(cells.width - truth.width + 1):
        for oy in range(cells.height - truth.height + 1):
            crop = cells.crop((ox, oy, ox + truth.width, oy + truth.height))
            if all(abs(a - b) < 48 for pa_, pb in zip(pa.pixels(crop), pa.pixels(truth))
                   if pb[3] for a, b in zip(pa_[:3], pb[:3])):
                found = (ox, oy)
                break
        if found:
            break
    assert found is not None


def test_a_photo_like_gradient_is_not_called_a_grid():
    img = Image.radial_gradient("L").convert("RGB").resize((256, 256))
    assert not pa.detect_grid(img).detected


def test_process_sprite_target_size_palette_and_foot():
    img = ai_like(sprite(), 8.3)
    out, report = pa.process_sprite(img, pa.SpriteOptions(size=32, palette="pico8", outline="auto"))
    assert out.size == (32, 32)
    allowed = {pa.parse_palette("pico8")[i] for i in range(16)}
    used = {p[:3] for p in pa.pixels(out) if p[3] == 255}
    assert used <= allowed | {pa.darkest(list(allowed))}
    assert {p[3] for p in pa.pixels(out)} <= {0, 255}
    box = out.getchannel("A").getbbox()
    assert box[3] == 31  # 足元は下端から margin 1
    assert report["grid"]["detected"]


def test_auto_palette_merges_noise_into_few_colours():
    out, report = pa.process_sprite(ai_like(sprite(), 8.3, noise=10), pa.SpriteOptions(size=32))
    assert report["palette_size"] <= 8


def test_dither_modes_only_use_palette_colours():
    gradient = Image.linear_gradient("L").convert("RGBA").resize((16, 16))
    palette = pa.parse_palette(["#000000", "#ffffff"])
    for mode in ("none", "bayer", "floyd"):
        out, _ = pa.apply_palette(gradient, palette, dither=mode)
        assert {p[:3] for p in pa.pixels(out)} <= {(0, 0, 0), (255, 255, 255)}


def test_bad_palette_is_rejected():
    for bad in (["#12345"], ["red", "blue"], ["#000000"]):
        try:
            pa.parse_palette(bad)
        except pa.PixelArtError as exc:
            assert exc.code.startswith("invalid_palette")
        else:
            raise AssertionError(bad)


def test_frames_share_scale_palette_and_foot():
    frames = [ai_like(sprite(arm=a), 8.3) for a in (0, 2, 4)]
    placed, report = ss.process_frames(frames, pa.SpriteOptions(size=32))
    assert {f.size for f in placed} == {(32, 32)}
    assert len({pa.foot_anchor(f)[1] for f in placed}) == 1
    assert report["palette_size"] <= 8


def test_sheet_json_is_aseprite_shaped_and_exports_decode():
    frames = [ai_like(sprite(arm=a), 8.3) for a in (0, 2, 0)]
    placed, _ = ss.process_frames(frames, pa.SpriteOptions(size=16))
    sheet, doc = ss.build_sheet(placed, columns=2, names=["w 0", "w 1", "w 2"], durations_ms=120,
                                tags=[ss.Tag("walk", 0, 2)], pivot={"x": 8, "y": 14})
    assert sheet.size == (32, 32)
    assert doc["frames"][2]["frame"] == {"x": 0, "y": 16, "w": 16, "h": 16}
    assert doc["meta"]["frameTags"][0] == {"name": "walk", "from": 0, "to": 2, "direction": "forward"}
    assert doc["meta"]["slices"][0]["keys"][0]["pivot"] == {"x": 8, "y": 14}
    gif = Image.open(io.BytesIO(ss.render_gif(placed, 120)))
    assert gif.n_frames == 3
    apng = Image.open(io.BytesIO(ss.render_apng(placed, 120)))
    assert apng.n_frames == 3


def test_rgb565_is_little_endian_with_a_transparent_key():
    im = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
    im.putpixel((1, 0), (255, 0, 0, 255))
    data, meta = ss.render_rgb565(im)
    assert data == (0xF81F).to_bytes(2, "little") + (0xF800).to_bytes(2, "little")
    assert meta["bytes"] == 4 and meta["format"] == "RGB565_LE"
    magenta = Image.new("RGBA", (1, 1), (255, 0, 255, 255))
    assert ss.render_rgb565(magenta)[0] != (0xF81F).to_bytes(2, "little")


def test_inspect_flags_a_jumping_loop_seam():
    a = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    a.paste((200, 0, 0, 255), (2, 2, 6, 7))
    b = a.copy()
    b.paste((0, 0, 0, 0), (2, 2, 6, 7))
    b.paste((200, 0, 0, 255), (0, 0, 8, 8))
    ok = {r["validator"]: r["status"] for r in ss.inspect_frames([a, a.copy(), a.copy()])}
    assert ok["sprite.loop_seam"] == "passed"
    # a→a→a→b: 隣り合う差の中央値は 0 なのに、b→a の継ぎ目だけが大きく跳ぶ
    bad = {r["validator"]: r["status"] for r in ss.inspect_frames([a, a.copy(), a.copy(), b])}
    assert bad["sprite.loop_seam"] == "warning"


def test_cli_writes_sheet_gif_and_rgb565(tmp_path):
    """目的: ./mf.sh sprite postprocess が、サーバー無しでファイルを書く。"""
    from mediaforge import sprite_cli
    paths = []
    for index, arm in enumerate((0, 2)):
        path = tmp_path / f"f{index}.png"
        ai_like(sprite(arm=arm), 8.3).save(path)
        paths.append(str(path))
    out = tmp_path / "out"
    code = sprite_cli.main(["postprocess", *paths, "--out", str(out), "--name", "w", "--size", "16",
                            "--outputs", "sheet,gif,rgb565"])
    assert code == 0
    assert {p.name for p in out.iterdir()} >= {"w.png", "w.json", "w.gif", "w_000.rgb565", "w.rgb565.json"}
    assert sprite_cli.main(["postprocess", str(tmp_path / "nope.png"), "--out", str(out)]) == 2


def swimmer():
    """横に泳ぐ絵: 最下段（足ひれ）が左端にあり、体は右へ伸びる（AI-006）。"""
    im = Image.new("RGBA", (40, 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((6, 4, 38, 11), fill=(40, 120, 200, 255))
    d.rectangle((0, 12, 3, 15), fill=(200, 80, 40, 255))
    return im


def test_center_anchor_places_wide_sprite_by_bbox_without_clipping():
    """AI-006: anchor=center は外接矩形の中心で置く。足元で合わせると右へはみ出して切れていた。"""
    placed, point, clipped = pa.place_with_clip(swimmer(), (48, 48), anchor="center")
    box = placed.getchannel("A").getbbox()
    assert clipped == 0
    assert abs(box[0] + box[2] - 48) <= 1  # ほぼ左右対称（奇数幅は 1 画素のずれ）
    out, report = pa.process_sprite(swimmer(), pa.SpriteOptions(size=48, anchor="center", grid_pitch=0))
    assert report["clipped_pixels"] == 0
    assert not any(w.startswith("sprite_clipped") for w in report["warnings"])


def test_foot_anchor_clipping_is_counted_and_warned():
    """AI-006: 足元で置いてはみ出すなら、切れた画素数を数えて警告する（黙って切らない）。"""
    _placed, _point, clipped = pa.place_with_clip(swimmer(), (48, 48), anchor="foot")
    assert clipped > 0
    out, report = pa.process_sprite(swimmer(), pa.SpriteOptions(size=48, anchor="foot", grid_pitch=0, margin=0))
    assert report["clipped_pixels"] > 0
    assert f"sprite_clipped:{report['clipped_pixels']}" in report["warnings"]


def dark_sprite():
    """暗い藍の濃淡だけの絵（AI-011）。縁の山が立たず、格子が検出できない。"""
    im = Image.new("RGB", (512, 512), (10, 12, 24))
    d = ImageDraw.Draw(im)
    d.rectangle((160, 96, 352, 416), fill=(14, 16, 30))
    d.rectangle((200, 140, 312, 200), fill=(12, 14, 27))
    return im


def test_undetected_grid_falls_back_to_size_estimate():
    """AI-011: 検出に失敗したら、生成時の寸法（512px → 4px）で切り、推定値を使った旨の警告にする。"""
    image = dark_sprite()
    assert not pa.detect_grid(image).detected
    assert pa.estimate_pitch_from_size(image.size) == 4.0
    _out, report = pa.process_sprite(image, pa.SpriteOptions(size=32, remove_background=False))
    assert "grid_not_detected" not in report["warnings"]
    assert "grid_estimated_from_size:4" in report["warnings"]
    assert report["grid"]["pitch_x"] == 4.0


def test_frames_without_grid_use_other_frames_pitch_then_size():
    """AI-011: 同じ要求のほかのコマで検出できたらその幅、どれも検出できなければ寸法からの推定。"""
    lit = ai_like(sprite(), 8.0, width=512)
    dark = dark_sprite()
    detected = pa.detect_grid(lit)
    if detected.detected:
        _placed, report = ss.process_frames([lit, dark], pa.SpriteOptions(size=32, remove_background=False))
        assert any(w.startswith("grid_estimated_from_other_frames:") for w in report["warnings"])
        assert "grid_not_detected" not in report["warnings"]
    _placed, report = ss.process_frames([dark, dark_sprite()], pa.SpriteOptions(size=32, remove_background=False))
    assert "grid_estimated_from_size:4" in report["warnings"]
    assert "grid_not_detected" not in report["warnings"]
