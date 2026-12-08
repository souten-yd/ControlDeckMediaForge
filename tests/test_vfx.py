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
