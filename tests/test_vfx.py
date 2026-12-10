"""手続き型 VFX（Pixelbolt）の裏方の試験。目的: 固定した Node の manifest が境界を守ること、
同梱 Pixelbolt が CPU だけで決まった形の素材（シート・atlas・APNG・GIF）を同じ画素で出すこと、
不正な入力を実行前に断ること。Node の runtime が無い環境では実行の試験だけ飛ばす。"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path

from PIL import Image
import pytest

from mediaforge import vfx
from scripts import node_runtime

needs_node = pytest.mark.skipif(
    not (vfx.NODE_EXECUTABLE.is_file() and vfx.PIXELBOLT_CLI.is_file()),
    reason="./mf.sh node build が未実行",
)


def test_manifest_is_pinned() -> None:
    spec = node_runtime.load_spec(node_runtime.DEFAULT_MANIFEST)
    assert spec.version == vfx.NODE_VERSION
    assert spec.archive_url.startswith("https://nodejs.org/dist/")
    value = json.loads(node_runtime.DEFAULT_MANIFEST.read_text())
    for key, bad in (("archive_url", "https://example.com/node.tar.xz"), ("executable", "node"),
                     ("archive_sha256", "0" * 63), ("version", "20.0.0")):
        with pytest.raises(node_runtime.NodeRuntimeError):
            node_runtime.validate_spec({**value, key: bad})
    with pytest.raises(node_runtime.NodeRuntimeError):
        node_runtime.validate_spec({**value, "extra": 1})


def test_vendored_pixelbolt_keeps_its_license() -> None:
    root = vfx.PIXELBOLT_CLI.parents[1]
    assert "MIT License" in (root / "LICENSE").read_text()
    assert "60c5083fec288845f6abaf5da63ecca835653d17" in (root / "NOTICE.mediaforge").read_text()
    assert json.loads((root / "package.json").read_text()).get("dependencies") in (None, {})


@pytest.mark.parametrize("kwargs", [
    {}, {"preset": "a", "source": {}}, {"preset": "../x"}, {"preset": "Fire"},
    {"preset": "campfire", "size": (0, 8)}, {"preset": "campfire", "size": (999, 8)},
    {"preset": "campfire", "frames": 0}, {"preset": "campfire", "frames": 9999},
])
def test_bad_input_is_refused_before_running(tmp_path: Path, kwargs: dict) -> None:
    with pytest.raises(vfx.VfxError):
        vfx.render_vfx(out_dir=tmp_path / "o", **kwargs)


@needs_node
def test_render_preset_is_deterministic_binary_alpha_small_palette(tmp_path: Path) -> None:
    a = vfx.render_vfx(out_dir=tmp_path / "a", preset="campfire")
    b = vfx.render_vfx(out_dir=tmp_path / "b", preset="campfire")
    assert (a.width, a.height, a.frames) == (32, 48, 24)
    assert hashlib.sha256(a.sheet.read_bytes()).digest() == hashlib.sha256(b.sheet.read_bytes()).digest()
    atlas = json.loads(a.atlas.read_text())
    assert len(atlas["frames"]) == 24 and all("duration" in f for f in atlas["frames"].values())
    sheet = Image.open(a.sheet).convert("RGBA")
    colors = sheet.getcolors(1 << 16)
    assert len(colors) <= 16
    assert all(p[3] in (0, 255) for _, p in colors)  # 半透明の画素が無い（ドットがそろっている）
    assert a.gifs and a.apngs and Image.open(a.apngs[0]).n_frames == 24


@needs_node
def test_size_and_frames_fit_the_request(tmp_path: Path) -> None:
    r = vfx.render_vfx(out_dir=tmp_path / "o", preset="fire-explosion", size=(64, 64), frames=8, gif=False)
    assert (r.width, r.height, r.frames) == (64, 64, 8)
    assert r.gifs == []


@needs_node
def test_source_json_and_presets_listing(tmp_path: Path) -> None:
    presets = vfx.list_presets("fire")
    assert "fire-explosion" in presets
    src = json.loads((vfx.PIXELBOLT_CLI.parents[1] / "examples" / "water.fx.json").read_text())
    r = vfx.render_vfx(out_dir=tmp_path / "w", source=src, gif=False)
    assert r.frames > 1 and r.sheet.is_file()


@needs_node
def test_nonempty_output_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "keep").write_text("1")
    with pytest.raises(vfx.VfxError):
        vfx.render_vfx(out_dir=tmp_path / "x", preset="campfire")


@needs_node
def test_load_frames_gives_rgba_frames_and_durations(tmp_path: Path) -> None:
    r = vfx.render_vfx(out_dir=tmp_path / "s", preset="fire-spells", gif=False)
    frames, durations = vfx.load_frames(r)
    assert len(frames) == len(durations) == r.frames and frames[0].mode == "RGBA"
    assert frames[0].size == (r.width, r.height)
    name = next(iter(json.loads(r.atlas.read_text())["animations"]))
    some, some_d = vfx.load_frames(r, name)
    assert 0 < len(some) <= len(frames) and len(some) == len(some_d)
    with pytest.raises(vfx.VfxError):
        vfx.load_frames(r, "no-such-animation")


# ---- 0.35.2 ゲーム素材の足りなかった機能（autotile の配布物・ramp・MediaForge 側の preset）

def _frame(colors: list[tuple[int, int, int, int]]) -> Image.Image:
    image = Image.new("RGBA", (len(colors), 1))
    image.putdata(colors)
    return image


def test_ramp_assigns_steps_by_luminance_and_keeps_shape_and_alpha() -> None:
    """目的: 輝度の最小〜最大を等分して ramp の段へ割り当て、透明と元のα値は変えない（効果を世界のパレットへ 1 回で揃える根拠）。"""
    frame = _frame([(0, 0, 0, 255), (90, 90, 90, 255), (150, 150, 150, 128), (255, 255, 255, 255), (9, 9, 9, 0)])
    (out,) = vfx.apply_ramp([frame], ["#000010", "#003366", "#66ccff"])
    px = vfx._pixels(out)
    assert [p[:3] for p in px[:4]] == [(0, 0, 16), (0, 0x33, 0x66), (0x00, 0x33, 0x66), (0x66, 0xCC, 0xFF)]
    assert [p[3] for p in px] == [255, 255, 128, 255, 0]
    assert px[4] == (9, 9, 9, 0)  # 透明の画素は触らない
    assert vfx._pixels(out) == list(vfx._pixels(vfx.apply_ramp([frame], ["#000010", "#003366", "#66ccff"])[0]))


def test_ramp_uses_the_whole_effect_range_and_refuses_bad_colors() -> None:
    """目的: 段の割り当ては全コマで 1 つの範囲（コマごとに正規化するとちらつく）。不正な色・段の数は実行前に断る。"""
    dim, bright = _frame([(10, 10, 10, 255)]), _frame([(200, 200, 200, 255)])
    a, b = vfx.apply_ramp([dim, bright], ["#111111", "#eeeeee"])
    assert a.getpixel((0, 0))[:3] == (0x11,) * 3 and b.getpixel((0, 0))[:3] == (0xEE,) * 3
    single = vfx.apply_ramp([dim], ["#111111", "#abc", "#eeeeee"])[0]  # 1 色だけなら中央の段
    assert single.getpixel((0, 0))[:3] == (0xAA, 0xBB, 0xCC)
    for bad in (["#fff"], ["red", "#fff"], ["#ggg", "#fff"], ["#12345", "#fff"], ["#fff"] * 17):
        with pytest.raises(vfx.VfxError):
            vfx.apply_ramp([dim], bad)


def test_local_presets_are_listed_and_described_and_files_are_valid_json() -> None:
    """目的: MediaForge 側の preset（水しぶき・泡の弾け・光の筋）が一覧に出て、実ファイルと台帳が食い違わない。Node 不要。"""
    local = vfx.local_presets()
    assert {"water-splash", "bubble-pop", "light-shaft"} <= set(local)
    for name in local:
        document = json.loads((vfx.LOCAL_PRESET_DIR / f"{name}.fx.json").read_text(encoding="utf-8"))
        assert document["format"] == "pixelforge-fx" and document["name"] == name
    on_disk = {p.name[: -len(".fx.json")] for p in vfx.LOCAL_PRESET_DIR.glob("*.fx.json")}
    assert on_disk == set(local)  # 台帳に無い preset を置かない


def test_local_preset_names_do_not_shadow_vendored_presets() -> None:
    """目的: vendor（固定の版）の preset と同じ名前を MediaForge 側に置いても、vendor が先で上書きしない。"""
    assert not set(vfx.local_presets()) & vfx._vendor_preset_names()


@needs_node
def test_local_presets_render_deterministically_with_the_declared_shape(tmp_path: Path) -> None:
    shapes = {"water-splash": ((64, 56), 14), "bubble-pop": ((40, 40), 10), "light-shaft": ((48, 96), 16)}
    listed = vfx.list_presets("splash")
    assert "water-splash" in listed and "crate-splash" in listed  # vendor と合流して絞り込める
    for name, (size, count) in shapes.items():
        a = vfx.render_vfx(out_dir=tmp_path / f"{name}-a", preset=name, gif=False)
        b = vfx.render_vfx(out_dir=tmp_path / f"{name}-b", preset=name, gif=False)
        assert ((a.width, a.height), a.frames) == (size, count)
        assert hashlib.sha256(a.sheet.read_bytes()).digest() == hashlib.sha256(b.sheet.read_bytes()).digest()
        frames, _ = vfx.load_frames(a)
        assert any(px[3] for f in frames for px in vfx._pixels(f))  # 何かが描かれる
        assert {px[3] for f in frames for px in vfx._pixels(f)} <= {0, 255}


GROUND = vfx.PIXELBOLT_CLI.parents[1] / "examples" / "ground.autotile.json"


@needs_node
def test_autotile_source_returns_testmap_masks_tsx_and_tres(tmp_path: Path) -> None:
    """目的: autotile を渡すと frames だけでなく、試験マップ・マスク表・Tiled .tsx・Godot .tres・タイルのシートも出る。"""
    result = vfx.render_vfx(out_dir=tmp_path / "t", source=json.loads(GROUND.read_text()), gif=False)
    assert set(result.autotile_files) == {
        "autotile/testmap.png", "autotile/masks.json", "autotile/ground.png", "autotile/ground.atlas.json",
        "autotile/ground.tsx", "autotile/ground.tileset.tres"}
    assert Image.open(result.autotile_files["autotile/testmap.png"]).size[0] > 16
    assert "<tileset" in result.autotile_files["autotile/ground.tsx"].read_text()
    assert result.autotile_files["autotile/ground.tileset.tres"].read_text().startswith("[gd_resource")
    assert json.loads(result.autotile_files["autotile/masks.json"].read_text())
    with pytest.raises(vfx.VfxError, match="autotile"):
        vfx.render_vfx(out_dir=tmp_path / "u", source=json.loads(GROUND.read_text()), size=(8, 8))
