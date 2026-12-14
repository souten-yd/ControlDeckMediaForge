from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from worker_packs.image.adapters import ImageGenerationResult
from worker_packs.image import worker as image_worker


def payload(model_path: Path, output_dir: Path) -> dict:
    return {
        "model": {
            "id": "owner/model",
            "path": str(model_path),
            "version": "1",
            "weights_hash": "sha256:" + "a" * 64,
            "license": "Apache-2.0",
            "runtime_adapter": "diffusers.flux2-klein",
        },
        "request": {
            "operation": "image.generate",
            "intent": "a blue robot",
            "constraints": {"width": 256, "height": 256, "steps": 4, "seed": 7},
            "output": {"format": "png", "count": 1},
        },
        "worker_output_dir": str(output_dir),
    }


def test_image_worker_rejects_model_and_output_path_escape(monkeypatch, tmp_path):
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model_root.mkdir()
    work_root.mkdir()
    model = model_root / "model"
    model.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    worker = image_worker.ImageWorker()

    with pytest.raises(ValueError, match="model path"):
        worker.handle(payload(outside, work_root / "job" / "outputs"))
    with pytest.raises(ValueError, match="output directory"):
        worker.handle(payload(model, outside / "outputs"))


def test_image_worker_returns_bounded_model_metadata_and_per_output_seed(monkeypatch, tmp_path):
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    output_dir = work_root / "job" / "outputs"
    model.mkdir(parents=True)
    output_dir.parent.mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))

    class Adapter:
        def __init__(self, _path, *, device_mode, disable_mmap):
            assert device_mode == "cpu_offload"
            assert disable_mmap is True
            self.load_sec = 1.25
            self.last_generation_sec = None
            self.placement = {
                "component_devices": {"transformer": "cuda:0"},
                "device_maps": {"pipeline": {"": "cuda"}},
                "offload_hooks": [],
                "non_gpu_devices": {},
                "non_gpu_map_targets": [],
            }

        def generate(self, request):
            request.output_path.write_bytes(b"png")
            self.last_generation_sec = 0.5
            return ImageGenerationResult(request.output_path, request.seed)

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    monkeypatch.setattr(image_worker.importlib.metadata, "version", lambda _name: "test-runtime")
    request = payload(model, output_dir)
    request["model"]["runtime_options"] = {"device_mode": "cpu_offload", "disable_mmap": True}
    request["request"]["output"]["count"] = 2
    result = image_worker.ImageWorker().handle(request)

    assert [item["seed"] for item in result["outputs"]] == [7, 8]
    assert result["model"]["id"] == "owner/model"
    assert "path" not in result["model"]
    assert result["runtime_metrics"] == {
        "load_sec": 1.25,
        "generation_sec": 1.0,
        "device_mode": "cpu_offload",
        "disable_mmap": True,
        # 枠を渡されていない実行。渡されたぶんは worker が自分を縛る。
        "vram_budget_bytes": 0,
        "placement": {
            "component_devices": {"transformer": "cuda:0"},
            "device_maps": {"pipeline": {"": "cuda"}},
            "offload_hooks": [],
            "non_gpu_devices": {},
            "non_gpu_map_targets": [],
        },
    }


def test_image_worker_has_no_process_override_and_rejects_unknown_mode(monkeypatch, tmp_path):
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model_root.mkdir()
    work_root.mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))

    worker = image_worker.ImageWorker()
    assert worker.device_mode_override is None
    assert worker.disable_mmap_override is None
    monkeypatch.setenv("MEDIA_FORGE_IMAGE_DEVICE_MODE", "dynamic")
    with pytest.raises(ValueError, match="must be one of cpu, cpu_offload, direct_device_map, full_device"):
        image_worker.ImageWorker()
    monkeypatch.setenv("MEDIA_FORGE_IMAGE_DEVICE_MODE", "full_device")
    monkeypatch.setenv("MEDIA_FORGE_IMAGE_DISABLE_MMAP", "yes")
    with pytest.raises(ValueError, match="must be 0 or 1"):
        image_worker.ImageWorker()


def test_image_worker_rejects_fractional_and_boolean_numeric_constraints(monkeypatch, tmp_path):
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root.mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    worker = image_worker.ImageWorker()

    fractional = payload(model, work_root / "fractional")
    fractional["request"]["constraints"]["width"] = 256.5
    with pytest.raises(ValueError, match="width must be an integer"):
        worker.handle(fractional)
    boolean = payload(model, work_root / "boolean")
    boolean["request"]["constraints"]["seed"] = True
    with pytest.raises(ValueError, match="seed must be an integer"):
        worker.handle(boolean)


def test_image_worker_rejects_edit_source_and_mask_path_escape(monkeypatch, tmp_path):
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root.mkdir()
    outside = tmp_path / "outside.png"
    Image.new("RGBA", (256, 256), "white").save(outside, format="PNG")
    inside = work_root / "inside.png"
    Image.new("RGBA", (256, 256), "black").save(inside, format="PNG")
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    worker = image_worker.ImageWorker()

    source_escape = payload(model, work_root / "source-escape")
    source_escape["request"]["operation"] = "image.edit"
    source_escape["request"]["constraints"]["strict_edit"] = True
    source_escape["worker_inputs"] = {"source_path": str(outside), "mask_path": str(inside)}
    with pytest.raises(ValueError, match="source image is outside"):
        worker.handle(source_escape)

    mask_escape = payload(model, work_root / "mask-escape")
    mask_escape["request"]["operation"] = "image.edit"
    mask_escape["request"]["constraints"]["strict_edit"] = True
    mask_escape["worker_inputs"] = {"source_path": str(inside), "mask_path": str(outside)}
    with pytest.raises(ValueError, match="edit mask is outside"):
        worker.handle(mask_escape)

    reference_escape = payload(model, work_root / "reference-escape")
    reference_escape["request"]["operation"] = "image.edit"
    reference_escape["request"]["constraints"].update({
        "strict_edit": False,
        "edit_mode": "multi_reference",
    })
    reference_escape["worker_inputs"] = {
        "source_path": str(inside),
        "reference_paths": [str(outside)],
    }
    with pytest.raises(ValueError, match="reference image is outside"):
        worker.handle(reference_escape)


def test_every_routable_model_has_an_adapter_the_worker_implements():
    """カタログが名乗る runtime_adapter と、worker が実装している名前が
    食い違っていた。"diffusers.stable-diffusion" という誰も宣言しない名前で
    実装され、カタログの "diffusers.sdxl" は実装が無いまま並んでいた。

    experimental は測っていないという表明なので、まだ実装が無くてよい。
    available は「これで作れる」という表明なので、無いと嘘になる。
    """
    import json

    root = Path(__file__).parents[1]
    manifest = json.loads(
        (root / "worker_packs/image/models.json").read_text(encoding="utf-8")
    )
    # available は「これで作れる」という表明である。作るのが画像 worker とは
    # 限らないので、実装している側を全部足して見る。切り抜きは生成の worker
    # とは別の入口（worker_packs/image/matte.py）を持つので、そちらも数える。
    from worker_packs.video import worker as video_worker

    from mediaforge.models.adapters import MATTING_ADAPTERS

    implemented = (
        set(image_worker.ADAPTERS) | set(video_worker.ADAPTERS) | set(MATTING_ADAPTERS)
    )
    routable = {
        model["model_id"]: model["runtime_adapter"]
        for model in manifest["models"]
        if model.get("state") == "available"
    }
    assert routable, "available なモデルが 1 件も無い"
    missing = {
        model_id: adapter
        for model_id, adapter in routable.items()
        if adapter not in implemented
    }
    assert not missing, f"実装の無い adapter を available として出している: {missing}"


def test_the_worker_refuses_an_adapter_it_does_not_implement(tmp_path: Path, monkeypatch):
    """実装の無い adapter は、静かに何かで代用せず、その場で落ちる。"""
    model_root = tmp_path / "models"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root = tmp_path / "work"
    (work_root / "job" / "outputs").mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    body = payload(model, work_root / "job" / "outputs")
    body["model"]["runtime_adapter"] = "diffusers.qwen-image"
    assert "diffusers.qwen-image" not in image_worker.ADAPTERS
    with pytest.raises(ValueError, match="unsupported"):
        image_worker.ImageWorker().handle(body)


def test_a_single_file_checkpoint_needs_its_family_declared(tmp_path: Path):
    """1 つの safetensors は自分がどの系統か名乗らない。当てて読むと、落ちるか、
    もっと悪いことに静かに違う絵が出る。"""
    from worker_packs.image.adapters.diffusers_single_file import DiffusersSingleFileAdapter

    checkpoint = tmp_path / "model.safetensors"
    checkpoint.write_bytes(b"weights")

    with pytest.raises(ValueError, match="base model"):
        DiffusersSingleFileAdapter(checkpoint)._pipeline_class()
    assert DiffusersSingleFileAdapter(
        checkpoint, base_model="SDXL 1.0"
    )._pipeline_class() == "StableDiffusionXLPipeline"


def test_the_declared_family_survives_the_ways_a_site_writes_it():
    """Civitai は同じ系統を "SD 1.5" とも "SD 1.5 Hyper" とも書く。"""
    from worker_packs.image.adapters.diffusers_single_file import normalize_base_model

    assert normalize_base_model("SD 1.5") == normalize_base_model("SD 1.5 Hyper") == "sd15"
    assert normalize_base_model("SDXL 1.0") == "sdxl"
    # 知らない系統を既定に丸めない。丸めると違う pipeline で読むことになる。
    # FLUX.1 は系統として名前は持つが、単一ファイルを読む pipeline は無い。
    assert normalize_base_model("Flux.1 D") == "flux1d"
    from worker_packs.image.adapters.diffusers_single_file import (
        DiffusersSingleFileAdapter, SINGLE_FILE_PIPELINES,
    )
    assert "flux1d" not in SINGLE_FILE_PIPELINES
    assert normalize_base_model("なんだこれ") == ""


def test_a_directory_with_two_checkpoints_is_refused(tmp_path: Path):
    """どれが本体か分からないものを当てて読むと、VAE や refiner を本体として
    読み込むことになる。"""
    from worker_packs.image.adapters.diffusers_single_file import DiffusersSingleFileAdapter

    (tmp_path / "a.safetensors").write_bytes(b"a")
    (tmp_path / "b.safetensors").write_bytes(b"b")

    with pytest.raises(ValueError, match="identifiable"):
        DiffusersSingleFileAdapter(tmp_path, base_model="SDXL 1.0")._checkpoint()


def test_the_sd_adapter_asks_for_the_variant_that_is_on_disk(tmp_path: Path):
    """実機で判明: カタログは fp16 の variant だけを落とす。variant を渡さないと
    diffusers は model.safetensors を探し、落としていないファイルが無いと言って
    落ちる。variant を持たない普通の repository は従来どおり動く必要がある。"""
    from worker_packs.image.adapters.diffusers_sd import DiffusersStableDiffusionAdapter

    plain = tmp_path / "plain"
    (plain / "unet").mkdir(parents=True)
    (plain / "unet" / "diffusion_pytorch_model.safetensors").write_bytes(b"x")
    assert DiffusersStableDiffusionAdapter(plain)._detect_variant() is None

    fp16 = tmp_path / "fp16"
    (fp16 / "unet").mkdir(parents=True)
    (fp16 / "unet" / "diffusion_pytorch_model.fp16.safetensors").write_bytes(b"x")
    assert DiffusersStableDiffusionAdapter(fp16)._detect_variant() == "fp16"


def test_core_and_the_workers_agree_on_what_can_run():
    """core は worker の実装を import しない。だから 2 か所に同じ知識が置かれる。

    ずれると、実行環境の無いモデルを「使える」と言うか、動くモデルを
    一覧から落とすかのどちらかになる。実機では MiniMax が前者だった
    （評価に 161 秒使えるのに、作るときには選べない。2026-08-30）。
    """
    from worker_packs.image import worker as image_side
    from worker_packs.video import worker as video_side

    from mediaforge.models.adapters import (
        IMAGE_ADAPTERS,
        MATTING_ADAPTERS,
        RUNNABLE_ADAPTERS,
        VIDEO_ADAPTERS,
    )

    assert set(IMAGE_ADAPTERS) == set(image_side.ADAPTERS)
    # 切り抜きは生成の worker とは別の入口を持つ。表に混ぜず、入口の存在で見る。
    assert MATTING_ADAPTERS and not (MATTING_ADAPTERS & set(image_side.ADAPTERS))
    from worker_packs.image import matte as matte_side

    assert hasattr(matte_side, "main")
    assert set(VIDEO_ADAPTERS) == set(video_side.ADAPTERS)
    assert RUNNABLE_ADAPTERS == IMAGE_ADAPTERS | VIDEO_ADAPTERS | MATTING_ADAPTERS


def test_a_model_without_a_runtime_is_not_called_usable():
    """測れることと使えることは別。

    出荷カタログには実行環境の無い候補が並ぶ。それ自体は正しい（調べる対象
    である）。誤っていたのは、その差を画面へ出していなかったことである。
    """
    import json
    from pathlib import Path

    from mediaforge.models.adapters import is_runnable

    root = Path(__file__).parents[1]
    manifest = json.loads((root / "worker_packs/image/models.json").read_text(encoding="utf-8"))
    by_id = {model["model_id"]: model["runtime_adapter"] for model in manifest["models"]}

    assert is_runnable(by_id["Wan-AI/Wan2.1-T2V-1.3B-Diffusers"])
    # MiniMax H3 は pinned build の sd-cli で動く。駆動系がある側である。
    assert is_runnable(by_id["unsloth/MiniMax-H3-GGUF"])
    # Wan 2.2 も上流の package を組み込んで動かせるようにした。
    assert is_runnable(by_id["Wan-AI/Wan2.2-TI2V-5B"])
    # 実行系を持たない候補はまだある。ここが全部 True になると意味を失う。
    assert not is_runnable(by_id["Lightricks/LTX-2.3"])
    # available なものは必ず走らせられる。ここが崩れると「使える」が嘘になる。
    for model in manifest["models"]:
        if model.get("state") == "available":
            assert is_runnable(model["runtime_adapter"]), model["model_id"]


def test_a_photo_sized_canvas_is_accepted_for_a_masked_edit(monkeypatch, tmp_path):
    """写真を原寸のまま直せるようにする。

    strict edit で渡る width/height は画布（元画像）の寸法である。生成されるのは
    塗った範囲＋64px の切り抜きだけで、この値はモデルに渡らない。2048 で切ると、
    透かしを消すために写真全体の解像度を捨てることになる。実機で 4032x3024 の
    写真を通し、生成 1.69 秒・出力 4032x3024・保護画素の差 0 を確認した。

    上限は core の取り込み（24,000,000 画素）に合わせる。境界の都合で core を
    import できないので、食い違ったら気づけるよう両方から確かめる。
    """
    from mediaforge.asset_import import MAX_IMPORT_PIXELS

    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root.mkdir()
    source = work_root / "source.png"
    mask = work_root / "mask.png"
    Image.new("RGBA", (64, 64), "black").save(source, format="PNG")
    Image.new("RGBA", (64, 64), "white").save(mask, format="PNG")
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    worker = image_worker.ImageWorker()

    def masked(width: int, height: int) -> dict:
        value = payload(model, work_root / "outputs")
        value["request"]["operation"] = "image.edit"
        value["request"]["constraints"].update({
            "strict_edit": True, "edit_mode": "inpaint",
            "width": width, "height": height,
        })
        value["worker_inputs"] = {"source_path": str(source), "mask_path": str(mask)}
        return value

    # 携帯の標準（12.2MP）と一眼の標準（24MP）は寸法で断らない。ここでは
    # torch を持たないので adapter の手前までしか進めないが、寸法の検査を
    # 抜けたことは、返る失敗が寸法のものでないことで分かる。
    for width, height in ((4032, 3024), (6000, 4000)):
        assert width * height <= MAX_IMPORT_PIXELS
        with pytest.raises(Exception) as raised:
            worker.handle(masked(width, height))
        assert "pixel bound" not in str(raised.value)
        assert "range 1..8192" not in str(raised.value)

    # 1 ジョブが 1.6GB を抱える 48MP は取らない。core の取り込みと同じ線で切る。
    assert 8000 * 6000 > MAX_IMPORT_PIXELS
    with pytest.raises(ValueError, match="24,000,000 pixel bound"):
        worker.handle(masked(8000, 6000))
    with pytest.raises(ValueError, match="range 1..8192"):
        worker.handle(masked(9000, 100))


def test_an_upscale_takes_no_steps_and_produces_exactly_one_image(monkeypatch, tmp_path):
    """拡大は標本化しない。歩数も seed も持たない。

    歩数を要求すると、持っていない値を核が埋めることになり、「4 歩で回した絵」と
    同じ種類の間違いを作る。乱数が無いので、何枚頼まれても同じ絵にしかならない。

    出力寸法は元画像と倍率で決まる。16 の倍数は求めない（4 倍にすると、元の
    寸法が 4 の倍数であることを強いることになる）。
    """
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root.mkdir()
    source = work_root / "source.png"
    Image.new("RGBA", (64, 64), "black").save(source, format="PNG")
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    worker = image_worker.ImageWorker()

    def upscaling(
        width: int, height: int, count: int = 1, steps: object = None,
        scale: object = None,
    ) -> dict:
        value = payload(model, work_root / "outputs")
        value["model"]["runtime_adapter"] = "spandrel.upscale"
        value["request"]["operation"] = "image.edit"
        value["request"]["constraints"] = {
            "edit_mode": "upscale", "width": width, "height": height,
            **({"steps": steps} if steps is not None else {}),
            **({"upscale_scale": scale} if scale is not None else {}),
        }
        value["request"]["output"] = {"format": "png", "count": count}
        value["worker_inputs"] = {"source_path": str(source)}
        return value

    # 歩数が無くても断らない。adapter の手前まで進む。
    with pytest.raises(Exception) as raised:
        worker.handle(upscaling(4096, 3072))
    assert "steps were not resolved" not in str(raised.value)

    # 出力は取り込みの上限で切る。作れないものを選ばせない。
    with pytest.raises(ValueError, match="24,000,000 pixel bound"):
        worker.handle(upscaling(6000, 4500))
    with pytest.raises(ValueError, match="range 1..8192"):
        worker.handle(upscaling(9000, 100))
    # 乱数が無いので複数枚は同じ絵にしかならない。
    with pytest.raises(ValueError, match="exactly one image"):
        worker.handle(upscaling(4096, 3072, count=4))
    # 出す倍率は核が決めて渡す。worker は範囲だけ見て、既定は置かない。置くと
    # 核が決めた寸法と worker が使う倍率が食い違い、寸法の検査を通ってから
    # 別の大きさが出る。
    for bad in (0, 9, "2", 2.0, True):
        with pytest.raises(ValueError, match="upscale scale"):
            worker.handle(upscaling(2048, 1536, scale=bad))


def test_a_cached_adapter_is_not_reused_for_a_different_placement(monkeypatch, tmp_path):
    """VRAM に載せた adapter を host 配置の要求へ渡さない。

    ImageWorker は model_id で adapter を持ち続ける。置き場所は要求ごとに
    変わる（broker が gpu0 と host のどちらを割り当てたか）ので、model_id
    だけを鍵にすると、VRAM を確保しない約束の要求が VRAM の pipeline を使う。
    """
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    output_dir = work_root / "job" / "outputs"
    model.mkdir(parents=True)
    output_dir.parent.mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    built: list[str] = []

    class Adapter:
        def __init__(self, _path, *, device_mode, disable_mmap):
            built.append(device_mode)
            self.load_sec = 0.1
            self.last_generation_sec = None
            self.placement = {}

        def load(self):
            return None

        def generate(self, request):
            request.output_path.write_bytes(b"png")
            self.last_generation_sec = 0.1
            return ImageGenerationResult(request.output_path, request.seed)

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    monkeypatch.setattr(image_worker.importlib.metadata, "version", lambda _name: "test-runtime")
    worker = image_worker.ImageWorker()

    for device_mode in ("direct_device_map", "direct_device_map", "cpu"):
        request = payload(model, output_dir)
        request["model"]["runtime_options"] = {"device_mode": device_mode, "disable_mmap": True}
        worker.handle(request)

    assert built == ["direct_device_map", "cpu"]


def test_the_catalog_options_allowed_by_core_and_worker_are_the_same():
    """runtime_options の許可一覧が二か所にある。片方だけ足すとカタログが読めなくなる。

    実際に起きた: worker 側に text_encoder_quantization を足してカタログへ書いた
    ところ、core 側（models/registry.py）が知らない鍵として弾き、モデルが 1 件も
    読めなくなって試験が 8 件落ちた。落ち方は「生成された資産が無い」で、原因から
    遠い。

    どちらが正しいかではなく、食い違っていないことを見る。
    """
    import re
    from pathlib import Path

    root = Path(__file__).parents[1]

    def allowed(path: str, anchor: str) -> set[str]:
        body = (root / path).read_text(encoding="utf-8")
        start = body.index(anchor)
        block = body[start:body.index("}:", start)]
        return set(re.findall(r'"([a-z_]+)"', block))

    core = allowed("backend/mediaforge/models/registry.py",
                   'if not isinstance(runtime_options, dict) or set(runtime_options) - {')
    worker = allowed("worker_packs/image/worker.py",
                     'if not isinstance(runtime_options, dict) or set(runtime_options) - {')

    # core がその場で立てるものは、カタログに書かれないので registry を通らない。
    RUNTIME_ONLY = {"keep_resident", "fit_reference_to_output"}
    # worker が受けるものは、core も通せなければカタログが読めない。
    assert worker - RUNTIME_ONLY <= core, (
        f"core が知らない runtime_options: {sorted(worker - RUNTIME_ONLY - core)}"
    )


def test_an_offloaded_run_lets_go_of_the_weights_afterwards():
    """部分退避で走ったら、CPU 側も手放す。

    host は cpu_offload を「重みを抱えない載せ方」として扱い、常駐の数に入れて
    いない（jobs.py の _RESIDENT_MODES）。ところが worker は adapter を持った
    ままで、重みは CPU の RAM に残っていた。VRAM を空けた分が RAM へ移るだけで、
    host の前提と食い違っていた。

    実測: LLM が mmap で 15 GB、FLUX.2 の text_encoder が 12 GB を抱え、RAM
    30 GB が尽きて 1 枚目の描画が 176 秒かかった（本来 3.7 秒）。手放すと次回は
    ディスクから読み直すが 7.6 秒である。
    """
    import inspect

    from worker_packs.image import worker as image_worker

    source = inspect.getsource(image_worker.ImageWorker.handle)
    # まとめ生成の途中は抱えたままにする（下の試験を参照）。単発では手放す。
    assert 'device_mode == "cpu_offload" and not runtime_options.get("keep_resident")' in source
    assert "_release_adapters()" in source

    released = image_worker.ImageWorker.__new__(image_worker.ImageWorker)
    released.adapters = {("x", "cpu_offload"): object()}
    released._release_adapters()
    assert released.adapters == {}


def test_flux_is_offloaded_so_the_language_model_can_stay_resident():
    """FLUX.2 は重みの 8 割が text_encoder で、しかも使うのは最初の一度だけ。

    実測（同じ seed・同じ手数）:
      full_device    山 15.30 GiB  生成 3.4 秒
      cpu_offload    山  7.68 GiB  生成 7.0 秒

    LLM は ctx 65,536 で 18.9 GiB を占める。全部載せでは足して 34.2 GiB となり
    31.9 GiB のカードに収まらず、生成のたびに LLM を降ろしていた。降ろすと戻す
    ときに文脈を読み直すため、実測で 1 枚あたり約 70 秒かかっていた。
    部分退避なら足して 26.6 GiB で収まり、降ろさずに 7 秒で済む。
    """
    import json
    from pathlib import Path

    manifest = json.loads(
        (Path(__file__).parents[1] / "worker_packs/image/models.json").read_text(encoding="utf-8")
    )
    flux = [m for m in manifest["models"] if m.get("runtime_adapter") == "diffusers.flux2-klein"]
    assert flux, "FLUX.2 Klein がカタログに無い"
    for model in flux:
        options = model["runtime_options"]
        assert options["device_mode"] == "cpu_offload"
        assert options["text_encoder_quantization"] == "int8"
        # 山を決めているのは transformer である。実測（同じ seed・同じ手数、
        # 部分退避、text_encoder は両方 int8、三題）:
        #   bf16  山 7.68 GiB  生成 6.2〜14.7 秒
        #   int8  山 5.57 GiB  生成 4.4〜 4.6 秒   絵は実用上同じ
        # 空いた分は言語モデルの窓に回る（1 トークン 53.9 KiB、65,536 → 131,072）。
        assert options["transformer_quantization"] == "int8"


def test_the_measurements_match_the_way_the_model_is_placed():
    """載せ方を変えたら、実測も測り直さないと資源の申告が嘘になる。

    実際に起きた: FLUX.2 Klein を direct_device_map から cpu_offload へ変えた
    のに measurements は前のままで、山 20.9 GiB + 余白 3.4 GiB = 24.3 GiB を
    申告し続けた。言語モデルが 18.9 GiB 載っている状態では取れないので、生成の
    job が waiting_resource から動かなくなった。部分退避の実測は 7.68 GiB で、
    申告が正しければ収まる。

    載せ方ごとに測り直す仕組みまでは作らない（測るのは重い）。代わりに、
    部分退避を名乗るモデルが全部載せのときの山を申告していないことを見る。
    """
    import json
    from pathlib import Path

    GIB = 1024 ** 3
    manifest = json.loads(
        (Path(__file__).parents[1] / "worker_packs/image/models.json").read_text(encoding="utf-8")
    )
    for model in manifest["models"]:
        options = model.get("runtime_options") or {}
        if options.get("device_mode") != "cpu_offload":
            continue
        measurements = model.get("measurements") or {}
        peak = int(measurements.get("execution_peak_vram_bytes") or 0)
        assert peak > 0, f"{model['model_id']}: 山が測られていない"
        # 申告は「言語モデルと同居した実環境」で測る。単体（言語モデルなし）で
        # 測ると小さく出て、枠が実際の使用量ぎりぎりになる。実測: 単体 7.68 GiB
        # に対し同居時は 8.9 GiB で、枠の余裕が 6% しか残らず、torch が縁で
        # 確保と解放を繰り返して 15 秒の生成が 63〜93 秒になった。
        headroom = int(measurements.get("headroom_vram_bytes") or 0)
        assert headroom >= peak * 0.25, (
            f"{model['model_id']}: 余白が山の {headroom/peak*100:.0f}% しかない。"
            "縁で詰まる（実測で 6 倍遅くなった）"
        )
        # 部分退避は「同時に載る最大の部品」で決まる。重み全体を超えるなら、
        # それは全部載せのときの数字である。
        assert peak <= 12 * GIB, (
            f"{model['model_id']}: cpu_offload なのに山が {peak/GIB:.1f} GiB。"
            "全部載せのときの実測が残っている疑いがある"
        )
        assert int(measurements.get("resident_vram_bytes") or 0) == 0, (
            f"{model['model_id']}: cpu_offload は呼び出しの間しか載らないので常駐は 0"
        )


def test_provenance_records_how_the_model_was_placed():
    """同じ重みでも、載せ方と量子化で出る絵は変わる。

    実測: text_encoder を int4 にすると埋め込みの相対誤差が 3% から 14% に跳ね、
    同じ seed・同じ手数でも絵が別物になった（軸の形、艶、木目、背景のぼけ方）。
    来歴に model_id と weights_hash はあったが載せ方が無く、int8 で作った絵と
    bf16 で作った絵を後から区別できなかった。

    宣言（カタログ）ではなく worker の報告を正とする。枠が足りずに軽い載せ方へ
    落ちることがあり、そのときカタログを写すと嘘になる。
    """
    from mediaforge.jobs import _placement_summary

    assert _placement_summary({}) == {}
    assert _placement_summary({"runtime_metrics": {}}) == {}
    assert _placement_summary({"runtime_metrics": {
        "device_mode": "cpu_offload", "text_encoder_quantization": "int8",
    }}) == {"runtime_placement": {"device_mode": "cpu_offload",
                                  "text_encoder_quantization": "int8"}}
    # 量子化していない adapter は名乗らない。空の鍵を残さない。
    assert _placement_summary({"runtime_metrics": {"device_mode": "full_device"}}) == {
        "runtime_placement": {"device_mode": "full_device"}
    }


def test_catalog_runtime_options_reach_the_worker():
    """カタログに書いた設定が worker まで届かないと、書いた意味がない。

    実際に起きた: text_encoder_quantization をカタログと worker の両方に足した
    のに、core は worker へ渡す runtime_options を ModelDescriptor の項目から
    組み直しており、descriptor にその項目が無かったので落ちていた。絵は int8 で
    作られず、来歴にも残らなかった。

    同じ形の事故が今日 3 回起きている（説明の二重、許可一覧の二重、実測と載せ方）。
    どれも「同じ事実が二か所にあり、片方だけ変わると壊れる」である。
    """
    import inspect

    from mediaforge.models import registry as model_registry
    from mediaforge import jobs as job_module

    descriptor_fields = set(model_registry.ModelDescriptor.__dataclass_fields__)
    payload_source = inspect.getsource(job_module.JobManager._run_worker) \
        if hasattr(job_module.JobManager, "_run_worker") else inspect.getsource(job_module)
    for field in ("text_encoder_quantization", "transformer_quantization"):
        assert field in descriptor_fields, (
            f"ModelDescriptor が {field} を運ばないと、カタログの設定は worker へ届かない"
        )
        assert f"selected.{field}" in payload_source, (
            f"worker へ渡す runtime_options に {field} が載っていない"
        )


def test_a_batch_keeps_the_weights_instead_of_reloading_them_each_time():
    """まとめ生成の途中では、部分退避でも重みを抱えたままにする。

    仕事のたびに手放すのは RAM のためである（VRAM を空けた分が RAM へ移り、
    実測で 30 GB が尽きて 1 枚目が 176 秒かかった）。ところが手放し方が
    まとめ生成を見ていなかった。1 件ごとに 12 GB の text_encoder を読み直す
    ことになり、同じ RAM 逼迫をもっと激しく起こす。

    実測: 4 枚の batch で 1 枚目 16 秒、2 枚目 147 秒。単発なら 23 秒である。
    core には既に keep_worker_warm() があり「batch の間は抱える」と決めて
    いたが、worker へ伝わっていなかった。

    keep_resident はカタログに書く設定ではない。core がその場で立てる。
    """
    import inspect

    from worker_packs.image import worker as image_worker
    from mediaforge import jobs as job_module

    handle = inspect.getsource(image_worker.ImageWorker.handle)
    assert 'runtime_options.get("keep_resident")' in handle, (
        "worker が「続きがある」を見ていない"
    )
    assert '"keep_resident": bool(self._keep_warm)' in inspect.getsource(job_module), (
        "core が worker へ伝えていない"
    )

    # カタログ由来の設定ではないので、registry の許可一覧には無くてよい。
    import json
    from pathlib import Path
    manifest = json.loads(
        (Path(__file__).parents[1] / "worker_packs/image/models.json").read_text(encoding="utf-8")
    )
    for model in manifest["models"]:
        assert "keep_resident" not in (model.get("runtime_options") or {}), (
            f"{model['model_id']}: keep_resident はカタログに書くものではない"
        )


def test_the_quantized_text_encoder_is_kept_instead_of_rebuilt_each_time():
    """int8 の text_encoder は一度作ったら保存して使い回す。

    毎回 bf16 で読んでから量子化していた。実測でその二段が重い:

      読む＋量子化   6.9 秒。RAM の山は 18 GB 前後（変換中は元と先が同居）
      保存済みを読む 0.1 秒。RAM は 4.5 GB

    RAM の山が効く。30 GB の機械で言語モデルが 15 GB を mmap しているので、
    18 GB の山はそれだけで尽きる（実測: まとめ生成の 2 枚目が 147 秒、
    3 枚目は 8 分以上そのまま）。

    絵は変わらない。量子化の中身は同じで、作る時期が違うだけである。
    """
    import inspect

    from worker_packs.image.adapters.diffusers_flux2 import DiffusersFlux2KleinAdapter

    source = inspect.getsource(DiffusersFlux2KleinAdapter._quantized_text_encoder)
    assert "QuantizedModelForCausalLM.from_pretrained" in source, "保存済みを読んでいない"
    assert "save_pretrained" in source, "作ったものを保存していない"
    # 途中で落ちた残骸を使わない。
    assert "partial" in source, "出来上がる前のものを使う余地がある"

    # 置き場は revision ごとに分ける。別の版の重みを誤って使わない。
    path_source = inspect.getsource(DiffusersFlux2KleinAdapter._quantized_cache_path)
    assert "CONTROL_DECK_SHARED_CACHE_DIR" in path_source
    assert "int8" in path_source


def test_both_quantized_parts_are_kept_instead_of_rebuilt():
    """text_encoder も transformer も、一度作ったら保存して使い回す。

    その場で量子化すると text_encoder が 6.9 秒、transformer が 4.4 秒かかり、
    どちらも変換の最中は元と先が同時に RAM へ乗る。30 GB の機械で言語モデルが
    15 GB を mmap しているので、その山が逼迫の根になる。

    置き場は revision ごとに分ける。別の版の重みを誤って使わない。
    """
    import inspect

    from worker_packs.image.adapters.diffusers_flux2 import DiffusersFlux2KleinAdapter

    encoder = inspect.getsource(DiffusersFlux2KleinAdapter._quantized_text_encoder)
    transformer = inspect.getsource(DiffusersFlux2KleinAdapter._apply_quantized_transformer)
    for source, name in ((encoder, "text_encoder"), (transformer, "transformer")):
        assert "from_pretrained" in source, f"{name}: 保存済みを読んでいない"
        assert "save_pretrained" in source, f"{name}: 作ったものを保存していない"
        # 途中で落ちた残骸を使わない。
        assert "partial" in source, f"{name}: 出来上がる前のものを使う余地がある"

    # 二つは別の入れ物に置く。同じ名前だと片方が片方を上書きする。
    path_source = inspect.getsource(DiffusersFlux2KleinAdapter._quantized_cache_path)
    assert "component" in path_source, "部品ごとに分けていない"

    # quanto の QuantizedDiffusersModel は抽象の土台で、どの型かを名乗る派生が
    # 要る。名乗らないと save_pretrained は通るのに from_pretrained だけが
    # ValueError になり、毎回 3.61 GiB を書いては読めずに捨てることになる。
    assert "base_class" in transformer, "base_class を名乗っていない。保存はできても読み直せない"


@pytest.mark.parametrize("bounded", [False, True])
def test_reference_worker_honors_admitted_canvas_and_reports_fitting(monkeypatch, tmp_path, bounded):
    model = tmp_path / "models/model"
    work = tmp_path / "work"
    model.mkdir(parents=True)
    work.mkdir()
    source = work / "source.png"
    Image.new("RGBA", (4096, 4096), "navy").save(source)
    before = source.read_bytes()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model.parent))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work))
    monkeypatch.setattr(image_worker.importlib.metadata, "version", lambda _: "test")
    calls = []

    class Adapter:
        load_sec = 0
        last_generation_sec = 0
        placement = {}

        def __init__(self, *_args, **_kwargs):
            pass

        def edit(self, request):
            calls.append(request)
            Image.new("RGBA", (request.width, request.height), "orange").save(request.output_path)
            return ImageGenerationResult(request.output_path, request.seed)

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    value = payload(model, work / "outputs")
    value["model"]["runtime_options"] = {"fit_reference_to_output": bounded}
    value["request"]["operation"] = "image.edit"
    value["request"]["constraints"].update(width=512, height=384, edit_mode="reference", strict_edit=False)
    value["worker_inputs"] = {"source_path": str(source)}
    result = image_worker.ImageWorker().handle(value)
    assert calls[0].fit_reference_to_output is bounded
    assert (calls[0].width, calls[0].height) == (512, 384)
    assert ("reference.fit_to_output" in result["postprocessing"]) is bounded
    assert source.read_bytes() == before
    assert Image.open(result["outputs"][0]["path"]).size == (512, 384)


@pytest.mark.parametrize("field", ["version", "weights_hash", "license"])
def test_image_worker_rejects_missing_model_metadata_before_generation(monkeypatch, tmp_path, field):
    """AI-002: 結果に載せる項目が欠けた要求は、重い生成の後ではなく入口で断る。"""
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    work_root.mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))

    class Adapter:
        def __init__(self, *_a, **_k):
            raise AssertionError("生成の前に断るはず")

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    request = payload(model, work_root / "job" / "outputs")
    del request["model"][field]
    with pytest.raises(ValueError, match=f"missing required fields: {field}"):
        image_worker.ImageWorker().handle(request)


def test_cpu_execution_never_uses_int8_quantization(monkeypatch, tmp_path):
    """実際に起きた: MEDIA_FORGE_IMAGE_DEVICE_MODE=cpu で
    `_weight_int8pack_mm_cpu: A must be contiguous on the last dimension`。
    quanto の int8 は CPU で動かない。CPU 実行は量子化なし（bf16）で載せる。
    """
    model_root = tmp_path / "models"
    work_root = tmp_path / "work"
    model = model_root / "model"
    output_dir = work_root / "job" / "outputs"
    model.mkdir(parents=True)
    output_dir.parent.mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    seen: list[dict] = []

    class Adapter:
        def __init__(self, _path, **options):
            seen.append(options)
            self.load_sec = 0.1
            self.last_generation_sec = None
            self.placement = {}

        def load(self):
            return None

        def generate(self, request):
            request.output_path.write_bytes(b"png")
            self.last_generation_sec = 0.1
            return ImageGenerationResult(request.output_path, request.seed)

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    monkeypatch.setattr(image_worker.importlib.metadata, "version", lambda _name: "test-runtime")
    quantized = {"text_encoder_quantization": "int8", "transformer_quantization": "int8"}
    for mode, expected in (("cpu", "none"), ("cpu_offload", "int8")):
        monkeypatch.setenv("MEDIA_FORGE_IMAGE_DEVICE_MODE", mode)
        worker = image_worker.ImageWorker()
        request = payload(model, output_dir)
        request["model"]["runtime_options"] = {"device_mode": "full_device", **quantized}
        worker.handle(request)
        assert seen[-1]["device_mode"] == mode
        assert seen[-1]["text_encoder_quantization"] == expected
        assert seen[-1]["transformer_quantization"] == expected
