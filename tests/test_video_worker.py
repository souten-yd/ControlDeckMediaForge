"""動画 worker の境界。GPU を必要としない部分だけを見る。

生成そのものは実機で測ってある（512x320 33 frames 30 steps で 144.6 秒）。
ここで守るのは、外から渡される値を信じないことと、公開する形が 1 つに
揃っていることである。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def worker(tmp_path: Path, monkeypatch) -> object:
    from worker_packs.video import worker as module

    models = tmp_path / "models"
    work = tmp_path / "work"
    (models / "wan").mkdir(parents=True)
    (work / "job").mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(models))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work))
    return module.VideoWorker()


def request_for(tmp_path: Path, **constraints) -> dict:
    base = {"width": 512, "height": 320, "frames": 33, "steps": 30, "fps": 16}
    base.update(constraints)
    return {
        "model": {
            "id": "Wan-AI/Wan2.1-T2V-1.3B-Diffusers",
            "path": str(tmp_path / "models" / "wan"),
            "version": "1",
            "weights_hash": "sha256:" + "0" * 64,
            "license": "apache-2.0",
            "runtime_adapter": "diffusers.wan2.1-t2v",
        },
        "request": {"intent": "a small robot waves", "constraints": base},
        "worker_output_dir": str(tmp_path / "work" / "job"),
    }


def test_a_model_outside_the_boundary_is_refused(tmp_path: Path, monkeypatch):
    """path は外から来る。境界の外を指されたら読みに行かない。"""
    subject = worker(tmp_path, monkeypatch)
    payload = request_for(tmp_path)
    payload["model"]["path"] = "/etc"
    with pytest.raises(ValueError, match="model path"):
        subject.handle(payload)


def test_an_unknown_adapter_is_refused_before_anything_loads(tmp_path: Path, monkeypatch):
    subject = worker(tmp_path, monkeypatch)
    payload = request_for(tmp_path)
    payload["model"]["runtime_adapter"] = "diffusers.sdxl"
    with pytest.raises(ValueError, match="adapter"):
        subject.handle(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("width", 513),      # 奇数は正規化が拒む。ここで断る
        ("width", 4096),     # 上限の外
        ("frames", 1),       # 下限の外
        ("frames", 100000),  # 尺の上限を越える
        ("steps", 0),
        ("fps", 240),
    ],
)
def test_out_of_bound_geometry_is_refused(tmp_path: Path, monkeypatch, field, value):
    """要求どおりに走らせてから失敗させると、GPU の時間だけが消える。"""
    subject = worker(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        subject.handle(request_for(tmp_path, **{field: value}))


def test_an_empty_intent_is_refused(tmp_path: Path, monkeypatch):
    subject = worker(tmp_path, monkeypatch)
    payload = request_for(tmp_path)
    payload["request"]["intent"] = "   "
    with pytest.raises(ValueError, match="intent"):
        subject.handle(payload)


def test_the_worker_speaks_the_same_protocol_as_the_image_worker():
    """core は 1 つの規約しか知らない。行ごとの JSON で ok と error を返す。"""
    source = (Path(__file__).parents[1] / "worker_packs/video/worker.py").read_text(encoding="utf-8")
    image = (Path(__file__).parents[1] / "worker_packs/image/worker.py").read_text(encoding="utf-8")
    for token in ('"ok": True', '"ok": False', '"code": "resource_oom"', "MAX_MESSAGE_BYTES"):
        assert token in source and token in image
    # 読み込みは process が生きている間 1 度きり。コールドで 162.8 秒かかる。
    assert "self._pipeline is not None and self._pipeline_path == model_path" in source
    # 公開する形は正規化を通したものだけ。生成器の書き出しをそのまま出さない。
    assert "normalize(NormalizeRequest(" in source
    assert "probe(output)" in source


def test_core_fills_the_geometry_the_screen_does_not_send(tmp_path: Path):
    """画面は constraints: {} を送る。どのモデルが選ばれるか知らないのだから正しい。

    実機ではこれが worker の「width must be an integer」で 0.9 秒で落ちていた
    （2026-08-29、job_6bfb298d）。埋めるのは worker ではなく core である。
    worker 側に既定を置くと、モデルを増やすたびにその固定値が全部へ掛かる。
    """
    from dataclasses import replace as dataclass_replace

    from mediaforge.domain import JobRequest
    from mediaforge.jobs import JobManager
    from mediaforge.models import ModelDescriptor, ModelState
    from mediaforge.models.registry import WeightFile
    from mediaforge.store import Store

    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    model = ModelDescriptor(
        model_id="Wan-AI/Wan2.1-T2V-1.3B-Diffusers", family="wan2.1", version="1", revision="1",
        weights_hash="sha256:" + "a" * 64, license="apache-2.0",
        runtime_adapter="diffusers.wan2.1-t2v", capabilities=("video.text_to_video",),
        hardware_backends=("rocm",), state=ModelState.AVAILABLE, policy_rank={"auto": 10},
        required_files=(), weights=(WeightFile(path="w.safetensors", size_bytes=1, sha256="b" * 64),),
        installed=True, native_width=512, native_height=320, default_steps=30,
    )
    job = store.get_job(store.create_job(JobRequest(
        operation="video.generate", intent="a small robot waves", constraints={},
        output={"format": "mp4", "count": 1},
    )).id)

    resolved = manager._resolved_video_request(job, model)["constraints"]
    assert resolved["width"] == 512 and resolved["height"] == 320
    assert resolved["steps"] == 30
    assert resolved["frames"] == JobManager.DEFAULT_VIDEO_FRAMES
    assert resolved["fps"] == JobManager.DEFAULT_VIDEO_FPS

    # 指定された値は動かさない。
    asked = store.get_job(store.create_job(JobRequest(
        operation="video.generate", intent="x", constraints={"width": 384, "steps": 12},
        output={"format": "mp4", "count": 1},
    )).id)
    chosen = manager._resolved_video_request(asked, model)["constraints"]
    assert chosen["width"] == 384 and chosen["steps"] == 12
    assert chosen["height"] == 320

    # 正規化は偶数しか受けない。奇数を渡されたら生成の前に落としておく。
    odd = store.get_job(store.create_job(JobRequest(
        operation="video.generate", intent="x", constraints={"width": 385, "height": 321},
        output={"format": "mp4", "count": 1},
    )).id)
    even = manager._resolved_video_request(odd, model)["constraints"]
    assert even["width"] % 2 == 0 and even["height"] % 2 == 0

    # 寸法を持たないモデルでも、worker が落ちる値は渡さない。
    bare = dataclass_replace(model, native_width=None, native_height=None, default_steps=None)
    fallback = manager._resolved_video_request(job, bare)["constraints"]
    assert all(isinstance(fallback[key], int) for key in ("width", "height", "steps", "frames", "fps"))


def test_the_native_driver_is_invoked_the_way_the_evaluation_proved(tmp_path: Path, monkeypatch):
    """MiniMax H3 は既にある駆動系（stable-diffusion.cpp の pinned build）で動く。

    評価が実際に 640x384 の動画を作れている組み合わせを、本番でも同じに保つ。
    ここがずれると「評価は通るのに作れない」に戻る。
    """
    from worker_packs.video import worker as module

    models = tmp_path / "models"
    snapshot = models / "hub" / "models--x--y" / "snapshots" / "rev"
    snapshot.mkdir(parents=True)
    (snapshot / "vae").mkdir()
    for _, relative in module.VideoWorker.NATIVE_H3_FILES:
        (snapshot / relative).write_bytes(b"x")
    runtime = tmp_path / "runtime"
    (runtime / "build" / "bin").mkdir(parents=True)
    executable = runtime / "build" / "bin" / "sd-cli"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(models))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setenv("MEDIA_FORGE_NATIVE_RUNTIME_ROOT", str(runtime))

    subject = module.VideoWorker()
    command = subject._native_command(
        snapshot, tmp_path / "out.webm", "a robot waves", "",
        width=640, height=384, frames=5, steps=1, fps=24, seed=7,
    )

    assert command[0] == str(executable)
    assert command[1:3] == ["-M", "vid_gen"]
    for flag, _ in module.VideoWorker.NATIVE_H3_FILES:
        assert flag in command, flag
    # 言語モデルは CPU、拡散と VAE は GPU。評価がこの配分で通っている。
    assert "te=cpu,diffusion=ROCm0,vae=ROCm0" in command
    assert "--seed" in command and "7" in command

    # 駆動系が要る場所を渡さないと libomp.so が見つからず起動しない。
    env = module.VideoWorker._native_env()
    assert "/opt/rocm/lib/llvm/lib" in env["LD_LIBRARY_PATH"]


def test_a_weight_reached_through_the_hub_layout_is_still_bounded(tmp_path: Path, monkeypatch):
    """Hub では snapshot の中身が blobs/ への symlink である。

    snapshot だけを境界にすると正しい重みが「外」と判定される。境界は
    repository の根に置く。逆に、そこからも外れるものは通さない。
    """
    from worker_packs.video import worker as module

    repo = tmp_path / "models" / "hub" / "models--x--y"
    snapshot = repo / "snapshots" / "rev"
    blobs = repo / "blobs"
    snapshot.mkdir(parents=True)
    blobs.mkdir()
    (blobs / "sha").write_bytes(b"weights")
    (snapshot / "weight.gguf").symlink_to(blobs / "sha")
    outside = tmp_path / "elsewhere.gguf"
    outside.write_bytes(b"x")
    (snapshot / "escape.gguf").symlink_to(outside)

    assert module.VideoWorker._native_model_file(snapshot, "weight.gguf") == (blobs / "sha").resolve()
    with pytest.raises(ValueError, match="outside the model repository"):
        module.VideoWorker._native_model_file(snapshot, "escape.gguf")


# ── image-to-video ─────────────────────────────────────────────────────────


class _Stop(Exception):
    """probe を起動する手前で止める。GPU も ffmpeg も使わない。"""


def _wan22_payload(tmp_path: Path, image: Path | None, *, model_id: str = "Wan-AI/Wan2.2-TI2V-5B") -> dict:
    payload = request_for(tmp_path, width=384, height=256, frames=33, steps=30)
    payload["model"].update({"id": model_id, "runtime_adapter": "native.wan2.2"})
    payload["request"]["negative_prompt"] = None
    payload["request"]["constraints"]["negative_prompt"] = "blurry"
    payload["request"]["seed"] = 4242
    payload["request"]["constraints"]["seed"] = 4242
    if image is not None:
        payload["worker_inputs"] = {"source_path": str(image), "loras": []}
    return payload


def _record_probe_command(monkeypatch) -> list:
    from worker_packs.video import worker as module

    seen: list = []

    def fake_run(command, **_kwargs):
        seen.append(command)
        raise _Stop

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return seen


def test_the_probe_receives_the_image_and_the_users_prompt(tmp_path: Path, monkeypatch):
    """画像は --image で probe の generate 段へ渡る。intent も固定文に置き換わらない。"""
    subject = worker(tmp_path, monkeypatch)
    subject.wan22_source_root = tmp_path / "wan-source"
    image = tmp_path / "work" / "job" / "inputs" / "source.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"png")
    seen = _record_probe_command(monkeypatch)

    with pytest.raises(_Stop):
        subject.handle(_wan22_payload(tmp_path, image))

    command = seen[0]
    assert command[command.index("--image") + 1] == str(image.resolve())
    assert "--prompt=a small robot waves" in command
    assert "--negative-prompt=blurry" in command
    assert command[command.index("--width") + 1] == "384"
    assert command[command.index("--height") + 1] == "256"
    # job の seed が probe へ届く（以前は 260826 の固定で、seed を変えても同じ動画だった）。
    assert "--seed=4242" in command


def test_without_an_image_the_probe_is_called_for_text_to_video(tmp_path: Path, monkeypatch):
    subject = worker(tmp_path, monkeypatch)
    subject.wan22_source_root = tmp_path / "wan-source"
    seen = _record_probe_command(monkeypatch)

    with pytest.raises(_Stop):
        subject.handle(_wan22_payload(tmp_path, None))

    assert "--image" not in seen[0]


def test_an_adapter_without_image_input_refuses_instead_of_ignoring(tmp_path: Path, monkeypatch):
    """画像付きで来たのに text-to-video の動画を返すと、頼んだ絵と無関係なものが成功として残る。"""
    subject = worker(tmp_path, monkeypatch)
    image = tmp_path / "work" / "job" / "source.png"
    image.write_bytes(b"png")
    payload = request_for(tmp_path)  # diffusers.wan2.1-t2v
    payload["worker_inputs"] = {"source_path": str(image)}

    with pytest.raises(ValueError, match="cannot take an input image"):
        subject.handle(payload)


def test_a_wan22_weight_the_probe_cannot_run_refuses_the_image(tmp_path: Path, monkeypatch):
    subject = worker(tmp_path, monkeypatch)
    subject.wan22_source_root = tmp_path / "wan-source"
    image = tmp_path / "work" / "job" / "source.png"
    image.write_bytes(b"png")
    with pytest.raises(ValueError, match="cannot take an input image"):
        subject.handle(_wan22_payload(tmp_path, image, model_id="Wan-AI/Wan2.2-T2V-A14B"))


def test_an_image_outside_the_worker_boundary_is_refused(tmp_path: Path, monkeypatch):
    subject = worker(tmp_path, monkeypatch)
    subject.wan22_source_root = tmp_path / "wan-source"
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    with pytest.raises(ValueError, match="input image"):
        subject.handle(_wan22_payload(tmp_path, outside))


@pytest.mark.parametrize(
    ("size", "expected"),
    [((600, 400), (600, 400)), ((400, 400), (384, 256)), ((300, 600), (300, 200))],
)
def test_the_image_is_cropped_to_the_requested_aspect(tmp_path: Path, size, expected):
    """公式 i2v は画像の比で寸法を決めるので、頼まれた比へ中央で切り出して渡す。"""
    from PIL import Image

    from worker_packs.video.wan_ti2v_probe import _fit_image

    source = tmp_path / "in.png"
    Image.new("RGB", size, (10, 20, 30)).save(source)
    fitted = _fit_image(source, 384, 256)
    assert abs(fitted.width / fitted.height - 384 / 256) < 0.01
    assert fitted.width <= size[0] and fitted.height <= size[1]
    if size == (600, 400):
        assert fitted.size == expected  # 比が合っていれば触らない


def test_core_names_the_capability_by_the_number_of_images(tmp_path: Path):
    from mediaforge.domain import JobRequest
    from mediaforge.jobs import JobManager
    from mediaforge.store import Store

    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)

    def capability(count: int) -> str:
        request = JobRequest(
            operation="video.generate", intent="x", constraints={},
            inputs=[{"asset_id": f"asset_{index:032x}"} for index in range(count)],
            output={"format": "mp4", "count": 1},
        )
        return manager._model_capability(store.get_job(store.create_job(request).id))

    assert capability(0) == "video.text_to_video"
    assert capability(1) == "video.image_to_video"
    assert capability(2) == "video.multi_keyframe"
