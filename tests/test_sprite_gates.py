"""2D スプライトの品質の関門（決定論・CPU・合成画像だけ）。

目的: 画像モデルがスプライトで起こす失敗を、機械で検知・補修する。根拠: kitepon/sprite-forge-mcp
（MIT・fdb346d）の README が挙げる失敗（閉じた背景の漏れ・差分の版のずれ・透過の角・様式落ち）。
考え方だけを取り込み、コードは写していない。既存の検査（foot_drift 等）は重複させない。
"""
import pytest
from PIL import Image, ImageDraw

from mediaforge import cutout, pixelart as pa
from mediaforge import spritesheet as ss
from mediaforge.sprite_recipes import STYLE, edit_request, generate_request, style_conflicts, style_for, variant_request

MAGENTA = (255, 0, 255, 255)


def ring_on_key(halo=True):
    """マゼンタ背景に、穴の空いた輪（穴の中もマゼンタ）。穴の縁に混ざり色の輪を付ける。"""
    im = Image.new("RGBA", (200, 200), MAGENTA)
    d = ImageDraw.Draw(im)
    d.ellipse((40, 40, 160, 160), fill=(40, 80, 200, 255))
    if halo:
        d.ellipse((89, 89, 111, 111), fill=(150, 40, 227, 255))  # 1 画素幅の混ざり色（鍵との差が 40 超 120 以内）
    d.ellipse((90, 90, 110, 110), fill=MAGENTA)
    return im


def test_cutout_clears_enclosed_hole_and_its_halo(tmp_path):
    """閉じた穴の中だけでなく、穴の縁の混ざり色の輪も消える（以前は輪が残った）。"""
    path = tmp_path / "a.png"
    ring_on_key().save(path)
    assert cutout.cut_out_background(path)
    out = Image.open(path).convert("RGBA")
    assert out.getpixel((100, 100))[3] == 0
    assert out.getpixel((89, 100))[3] < 255  # 輪が半透明へ（以前は 255 のまま）
    assert out.getpixel((60, 100))[3] == 255  # 被写体は残る


def test_cutout_keeps_subject_interior_without_background_pixels(tmp_path):
    """穴に接さない、背景に似た被写体内部（渦）は触らない。"""
    im = Image.new("RGBA", (200, 200), MAGENTA)
    d = ImageDraw.Draw(im)
    d.ellipse((40, 40, 160, 160), fill=(40, 80, 200, 255))
    d.ellipse((90, 90, 110, 110), fill=(150, 40, 227, 255))
    path = tmp_path / "b.png"
    im.save(path)
    assert cutout.cut_out_background(path)
    assert Image.open(path).convert("RGBA").getpixel((100, 100))[3] == 255


def matted_with_leak():
    """すでに透過のある画（matting 済み）。腕と胴の間にマゼンタが不透明で残っている。"""
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle((16, 8, 47, 55), fill=(40, 80, 200, 255))
    d.rectangle((28, 20, 35, 27), fill=MAGENTA)
    return im


def test_key_leak_is_counted_and_cleared():
    im = matted_with_leak()
    assert pa.key_leak_pixels(im) == 64
    out, n = pa.clear_key_leaks(im)
    assert n == 64 and pa.key_leak_pixels(out) == 0
    assert out.getpixel((30, 22))[3] == 0 and out.getpixel((20, 40))[3] == 255


def test_inspect_flags_leak_and_opaque_corner():
    clean = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(clean).rectangle((16, 8, 47, 55), fill=(40, 80, 200, 255))
    checks = {c["validator"]: c for c in ss.inspect_frames([clean, matted_with_leak()])}
    assert checks["sprite.enclosed_background"]["status"] == "failed"
    assert checks["sprite.transparent_corners"]["status"] == "passed"
    full = Image.new("RGBA", (64, 64), (10, 10, 10, 255))
    checks = {c["validator"]: c for c in ss.inspect_frames([full, full])}
    assert checks["sprite.transparent_corners"]["status"] == "warning"
    assert checks["sprite.enclosed_background"]["status"] == "passed"


def test_process_sprite_clears_leak_in_already_transparent_input():
    out, report = pa.process_sprite(matted_with_leak(), pa.SpriteOptions(size=32))
    assert pa.key_leak_pixels(out) == 0
    assert any(w.startswith("enclosed_background_cleared") for w in report["warnings"])


def body(dx=0, dy=0, wide=0):
    im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle((20 + dx, 10 + dy, 43 + dx + wide, 55 + dy), fill=(200, 60, 60, 255))
    return im


def test_variant_within_one_pixel_passes_and_three_pixels_fails():
    base = body()
    ok = {c["validator"]: c for c in ss.inspect_variants(base, [body(1, 0)])}
    assert ok["sprite.variant_alignment"]["status"] == "passed"
    bad = {c["validator"]: c for c in ss.inspect_variants(base, [body(4, 0)])}
    assert bad["sprite.variant_alignment"]["status"] == "failed"
    wrong = {c["validator"]: c for c in ss.inspect_variants(base, [Image.new("RGBA", (32, 32))])}
    assert wrong["sprite.variant_canvas"]["status"] == "failed"


def test_align_variant_moves_by_whole_pixels_and_refuses_far_shift():
    base = body()
    moved, shift = ss.align_variant(base, body(4, -2))
    assert shift == (-4, 2)
    assert ss.variant_offset(base, moved) == (0.0, 0.0)
    assert ss.align_variant(base, body(30, 0))[1] == (0, 0)   # 別物の絵は動かさない
    assert ss.align_variant(base, body(1, 0))[1] == (0, 0)    # 許容内は触らない


def test_style_phrase_is_always_prepended_and_conflicts_reported():
    assert generate_request("a knight", 1, 512).intent.startswith(style_for("character"))
    assert style_for("character") in edit_request("asset_" + "0" * 32, "walking", 1, 512).intent
    assert style_conflicts("anime knight, smooth shading") == ["anime", "smooth shading"]
    assert style_conflicts("a knight with a red cape") == []


def test_subject_phrase_selects_what_is_drawn_and_default_is_unchanged():
    """AI-017: STYLE に人物の語を入れると物・効果まで人物になった。題材は subject で選ぶ（GPU 不要・文面だけ）。"""
    old = ("Pixel art game sprite, flat colors, a limited palette, hard pixel edges, no anti-aliasing, "
           "no gradients, no outline glow, one character centered, full body, plain background")
    assert style_for("character") == old                     # 既定は今までと同じ文面
    assert generate_request("a knight", 1, 512).intent == f"{old}. a knight"
    assert "one object centered, whole object visible" in generate_request("a lamp", 1, 512, "object").intent
    effect = generate_request("a ring of bubbles", 1, 512, "effect").intent
    assert "one effect centered, whole effect visible, no people, no character" in effect
    for word in ("character", "full body"):                   # 人物の語は STYLE 本体にも object に入らない
        assert word not in STYLE
        assert word not in generate_request("a lamp", 1, 512, "object").intent
    base = "asset_" + "0" * 32
    assert "character" not in edit_request(base, "glowing", 1, 512, "", "object").intent
    assert "same object" in edit_request(base, "glowing", 1, 512, "", "object").intent
    assert "no people" in variant_request(base, base, "red", "lamp", 1, "effect").intent
    assert "same character" in edit_request(base, "walking", 1, 512).intent


def test_subject_request_validation():
    from pydantic import ValidationError
    from mediaforge.sprite_requests import SpriteAnimateRequest, SpriteGenerateRequest
    assert SpriteGenerateRequest(prompt="x").subject == "character"
    assert SpriteGenerateRequest(prompt="x", subject="effect").subject == "effect"
    assert SpriteAnimateRequest(base_asset_id="asset_" + "0" * 32).subject == "character"
    with pytest.raises(ValidationError):
        SpriteGenerateRequest(prompt="x", subject="person")
    with pytest.raises(ValidationError):
        SpriteGenerateRequest(prompt="x", kind="turnaround", subject="object")
