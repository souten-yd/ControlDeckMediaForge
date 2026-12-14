from __future__ import annotations

import ctypes
import gc
import importlib.metadata
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

from PIL import Image

from .adapters import (
    DiffusersFlux2KleinAdapter,
    DiffusersJoyImageEditPlusAdapter,
    DiffusersSingleFileAdapter,
    DiffusersStableDiffusionAdapter,
    ImageEditRequest,
    ImageGenerationRequest,
    NativeFlux2Adapter,
    NativeAnimaAdapter,
    NativeQwenImage21Adapter,
    SpandrelUpscaleAdapter,
)


MAX_MESSAGE_BYTES = 1024 * 1024

# 載せ方。`cpu` は ControlDeck の broker が host（システムRAM）を割り当てたときの
# もので、VRAM を確保しない（docs/design-ai-resource-broker.md §0）。カタログは
# GPU 前提の値しか宣言しない。`cpu` は要求ごとに core が入れる。
# 結果の model に載せる項目。worker を単体で呼ぶ経路（評価・benchmark）でも、要求に全部入れる。
REQUIRED_MODEL_FIELDS = ("version", "weights_hash", "license")
DEVICE_MODES = frozenset({"full_device", "direct_device_map", "cpu_offload", "cpu"})


def _terminate_with_parent() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    if os.getppid() == 1:
        raise RuntimeError("worker parent exited during startup")


def _contained(root: Path, value: object, label: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value):
        raise ValueError(f"{label} is required")
    resolved_root = root.resolve(strict=True)
    resolved = Path(value).resolve(strict=True)
    if not resolved.is_relative_to(resolved_root):
        raise ValueError(f"{label} is outside the worker boundary")
    return resolved


def _integer(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    return value


# 系統ごとの薄い adapter を名前で選ぶ。FLUX.2 が専用なのは pipeline class と
# 参照編集の意味論が固有だからで、SD 系は Diffusers の AutoPipeline が既に
# 吸収している。新しい checkpoint が既知の系統なら、ここへ足す必要はない。
# 名前で引くのは import 時に固めたクラスではなく module 属性にする。
# 固めると、試験が差し替えた偽 adapter が使われなくなる。
# 鍵はカタログが宣言する runtime_adapter そのものである。別名を置くと、
# 宣言はできるが動かないモデルが一覧に並ぶ。実際そうなっていた:
# "diffusers.stable-diffusion" という誰も宣言しない名前で実装し、
# カタログ側の "diffusers.sdxl" は実装の無いまま出ていた。
ADAPTERS = {
    "diffusers.flux2-klein": "DiffusersFlux2KleinAdapter",
    "diffusers.sdxl": "DiffusersStableDiffusionAdapter",
    # 16B の複数参照編集。Diffusers 0.43 の JoyImageEditPlusPipeline を ROCm で回す。
    "diffusers.joyimage-edit-plus": "DiffusersJoyImageEditPlusAdapter",
    # 単一 safetensors。Civitai などが配る形。ディレクトリを読む
    # from_pretrained では開けないので、別の adapter が要る。
    "diffusers.sdxl-single-file": "DiffusersSingleFileAdapter",
    # 拡大は生成ではない。prompt も seed も無く、同じ絵からは同じ絵が出る。
    # 拡散モデルに「良くして」と頼むと写真を描き直すので、別の adapter を置く。
    "spandrel.upscale": "SpandrelUpscaleAdapter",
    # 32B は python の拡散スタックに載らない。GGUF を、動画側が既に使っている
    # pinned build（sd-cli）で回す。駆動系を 2 つ持たない。
    "native.stable-diffusion-cpp-flux2": "NativeFlux2Adapter",
    "native.stable-diffusion-cpp-qwen-image-21": "NativeQwenImage21Adapter",
    # Anima 2B。Qwen-Image-2.1 と同じ Vulkan build を使う（runtime を 2 つ持たない）。
    "native.stable-diffusion-cpp-anima": "NativeAnimaAdapter",
}

# 透過は native では採らない（背景除去は core の既存の段が受け持つ）。
OPAQUE_NATIVE_ADAPTERS = frozenset({
    "native.stable-diffusion-cpp-qwen-image-21",
    "native.stable-diffusion-cpp-anima",
})


class ImageWorker:
    def __init__(self):
        self.model_root = Path(os.environ["MEDIA_FORGE_MODEL_ROOT"])
        # LoRA は選んだモデルとは別の repository に入る。モデルの境界は
        # そのモデル 1 つ分に絞ってあるので、同じ境界では必ず外に出る。
        # 広げるのではなく、LoRA 用の境界を別に受け取る。
        self.lora_roots = tuple(
            Path(value) for value in
            os.environ.get("MEDIA_FORGE_LORA_ROOTS", "").split(os.pathsep) if value
        )
        self.work_root = Path(os.environ["MEDIA_FORGE_WORK_ROOT"])
        self.device_mode_override = os.environ.get("MEDIA_FORGE_IMAGE_DEVICE_MODE")
        if self.device_mode_override is not None and self.device_mode_override not in DEVICE_MODES:
            raise ValueError(
                "MEDIA_FORGE_IMAGE_DEVICE_MODE must be one of " + ", ".join(sorted(DEVICE_MODES))
            )
        disable_mmap = os.environ.get("MEDIA_FORGE_IMAGE_DISABLE_MMAP")
        if disable_mmap is not None and disable_mmap not in {"0", "1"}:
            raise ValueError("MEDIA_FORGE_IMAGE_DISABLE_MMAP must be 0 or 1")
        self.disable_mmap_override = None if disable_mmap is None else disable_mmap == "1"
        self.adapters: dict[tuple[str, str, bool], Any] = {}

    def _contained_lora(self, value: object) -> Path:
        """LoRA の経路を、許された根のいずれかの中に収める。

        根が渡されていなければ載せない。境界の無い経路を通すと、任意の
        safetensors を読み込ませられる。
        """
        for root in self.lora_roots:
            try:
                path = _contained(root, value, "LoRA file")
            except ValueError:
                continue
            if path.is_file():
                return path
        raise ValueError("LoRA file is outside the worker boundary")

    def _loras(self, value: Any) -> list[dict[str, Any]]:
        """core が解決した LoRA の一覧。経路は必ず work root の中に収める。"""
        if not isinstance(value, list):
            raise ValueError("worker LoRA list is invalid")
        if len(value) > 4:
            raise ValueError("worker LoRA count exceeds the bounded limit")
        resolved: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("worker LoRA entry is invalid")
            weight = item.get("weight")
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 <= weight <= 2:
                raise ValueError("worker LoRA weight is outside the bounded range")
            path = self._contained_lora(item.get("path"))
            resolved.append({
                "id": str(item.get("id") or "")[:200],
                "path": str(path),
                "weight": float(weight),
                # LoRA の系統。adapter が土台の系統と突き合わせる。
                "base_model": str(item.get("base_model") or "")[:64],
            })
        return resolved

    def _release_adapters(self) -> None:
        """載せてあるものを手放し、RAM を返す。"""
        self.adapters = {}
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001 - GPU が無い経路では返すものが無い
            pass

    def handle(self, payload: object) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("worker request must be an object")
        model = payload.get("model")
        request = payload.get("request")
        output_dir_value = payload.get("worker_output_dir")
        if not isinstance(model, dict) or not isinstance(request, dict):
            raise ValueError("worker request is missing model or request")
        # 結果に載せる項目は、重い生成の前に確かめる（生成の後で KeyError になると絵が無駄になる）。
        missing = [key for key in REQUIRED_MODEL_FIELDS if model.get(key) in (None, "")]
        if missing:
            raise ValueError(f"worker model is missing required fields: {', '.join(missing)}")
        model_path = _contained(self.model_root, model.get("path"), "model path")
        output_dir = Path(str(output_dir_value)).resolve()
        if not output_dir.is_relative_to(self.work_root.resolve(strict=True)):
            raise ValueError("output directory is outside the worker boundary")
        output_dir.mkdir(mode=0o700, exist_ok=True)
        output_dir = _contained(self.work_root, output_dir, "output directory")
        runtime_adapter = model.get("runtime_adapter")
        if runtime_adapter not in ADAPTERS:
            raise ValueError("worker model adapter is unsupported")
        native = runtime_adapter.startswith("native.")
        if not native:
            _apply_vram_budget()
        model_id = model.get("id")
        if not isinstance(model_id, str) or not model_id:
            raise ValueError("worker model ID is invalid")
        runtime_options = model.get("runtime_options", {})
        # negative_prompt と guidance_scale は SD 系にだけ効く。FLUX.2 Klein は
        # どちらも取らないので、要求ではなくカタログの側に置く。系統ごとの既定を
        # 利用者やエージェントに書かせない、という routing の方針と同じ扱いである。
        if not isinstance(runtime_options, dict) or set(runtime_options) - {
            "device_mode", "disable_mmap", "negative_prompt", "guidance_scale",
            # 計算の型。bf16 / fp16 だけ（fp32 は gfx1201 で大きな行列積が壊れる）。
            "dtype",
            # 歩数は本来 core が要求に埋める。ここに来るのは worker を単体で
            # 回す経路（評価・benchmark）のための控えである。
            "default_steps",
            # 単一ファイルは自分がどの系統か名乗らない。配布元の申告を渡す。
            "base_model",
            # text_encoder を int8 にする。FLUX.2 は重みの 8 割が text_encoder で、
            # ここを削ると山が 3 GB 下がる（実測 18.35 → 15.30 GiB）。
            "text_encoder_quantization",
            # 絵を描く側の量子化。山を決めているのはこちらである。
            "transformer_quantization",
            # まとめ生成の途中なら抱えたままにする。core が立てる。
            "keep_resident", "fit_reference_to_output",
        }:
            raise ValueError("worker model runtime options are invalid")
        if "fit_reference_to_output" in runtime_options and type(runtime_options["fit_reference_to_output"]) is not bool:
            raise ValueError("fit_reference_to_output must be a boolean")
        declared_steps = runtime_options.get("default_steps")
        if declared_steps is not None and (
            isinstance(declared_steps, bool)
            or not isinstance(declared_steps, int)
            or not 1 <= declared_steps <= 50
        ):
            raise ValueError("worker model runtime options are invalid")
        device_mode = self.device_mode_override or runtime_options.get("device_mode", "full_device")
        disable_mmap = (
            self.disable_mmap_override
            if self.disable_mmap_override is not None
            else runtime_options.get("disable_mmap", False)
        )
        if device_mode not in DEVICE_MODES or not isinstance(disable_mmap, bool):
            raise ValueError("worker model runtime options are invalid")
        family_options: dict[str, Any] = {}
        if "negative_prompt" in runtime_options:
            value = runtime_options["negative_prompt"]
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError("worker model runtime options are invalid")
            family_options["negative_prompt"] = value
        if "base_model" in runtime_options:
            value = runtime_options["base_model"]
            if not isinstance(value, str) or len(value) > 64:
                raise ValueError("worker model runtime options are invalid")
            family_options["base_model"] = value
        if "dtype" in runtime_options:
            if runtime_options["dtype"] not in {"bf16", "fp16"}:
                raise ValueError("worker model runtime options are invalid")
            family_options["dtype"] = runtime_options["dtype"]
        for key in ("text_encoder_quantization", "transformer_quantization"):
            if key not in runtime_options:
                continue
            value = runtime_options[key]
            if value not in {"none", "int8"}:
                raise ValueError("worker model runtime options are invalid")
            family_options[key] = value
        if device_mode == "cpu":
            # int8（quanto）は CPU で動かない（_weight_int8pack_mm_cpu: A must be
            # contiguous on the last dimension）。CPU 実行は bf16 のまま走らせる。
            for key in ("text_encoder_quantization", "transformer_quantization"):
                if key in family_options:
                    family_options[key] = "none"
        if "guidance_scale" in runtime_options:
            value = runtime_options["guidance_scale"]
            # 0 は「CFG を使わない」という指示である。Turbo 系はそれを前提に
            # 蒸留されているので、0 を弾くとそのモデルを正しく回せない。
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 30:
                raise ValueError("worker model runtime options are invalid")
            family_options["guidance_scale"] = float(value)
        constraints = request.get("constraints", {})
        output = request.get("output", {})
        if not isinstance(constraints, dict) or not isinstance(output, dict):
            raise ValueError("worker constraints or output are invalid")
        if output.get("format", "png") != "png":
            raise ValueError("image worker currently emits PNG only")
        operation = request.get("operation")
        if operation not in {"image.generate", "image.edit"}:
            raise ValueError("image worker operation is unsupported")
        worker_inputs = payload.get("worker_inputs", {})
        if not isinstance(worker_inputs, dict):
            raise ValueError("worker inputs are invalid")
        source_path: Path | None = None
        mask_path: Path | None = None
        reference_paths: tuple[Path, ...] = ()
        profile_reference_paths: tuple[Path, ...] = ()
        source_size: tuple[int, int] | None = None
        if operation == "image.edit":
            source_path = _contained(self.work_root, worker_inputs.get("source_path"), "source image")
            mask_value = worker_inputs.get("mask_path")
            if mask_value is not None:
                mask_path = _contained(self.work_root, mask_value, "edit mask")
            references_value = worker_inputs.get("reference_paths", [])
            if not isinstance(references_value, list):
                raise ValueError("worker reference images are invalid")
            reference_paths = tuple(
                _contained(self.work_root, value, "reference image")
                for value in references_value
            )
            try:
                with Image.open(source_path) as source:
                    source_size = source.size
            except (OSError, SyntaxError) as exc:
                raise ValueError("source image is not decodable") from exc
        profile_references_value = worker_inputs.get("profile_reference_paths", [])
        if not isinstance(profile_references_value, list):
            raise ValueError("worker profile references are invalid")
        profile_reference_paths = tuple(
            _contained(self.work_root, value, "profile reference image")
            for value in profile_references_value
        )
        if len(profile_reference_paths) > 4:
            raise ValueError("worker profile references exceed the bounded limit")
        width_default = source_size[0] if source_size is not None else 1024
        height_default = source_size[1] if source_size is not None else 1024
        width = _integer(constraints.get("width", width_default), "image width")
        height = _integer(constraints.get("height", height_default), "image height")
        # 歩数を決めるのは core である。ここに全モデル共通の既定を置くと、
        # 蒸留済みの 1 モデルに合わせた数が他の全形式に掛かる（4 歩で回した
        # SDXL は像を結ばなかった）。要求が持っていなければ、そのモデルが
        # 宣言した値を使い、それも無ければ拒む。黙って絵にならない歩数で
        # 回すより、何が決まっていないかを言う方がよい。
        # 拡大は標本化しない。歩数を要求すると、持っていない値を核が埋める
        # ことになり、「4 歩で回した絵」と同じ種類の間違いを作る。
        # 拡大とブレ補正は同じ道を通る。どちらも標本化せず、prompt も seed も
        # 持たない。違いは重みが持つ倍率だけである（ブレ補正は 1 倍）。
        upscaling = constraints.get("edit_mode") in {"upscale", "deblur", "erase"}
        # 消して埋めるのは塗った所を要る。拡大・ブレ補正は要らない。
        erasing = constraints.get("edit_mode") == "erase"
        # 出す倍率は核が決めて渡す。ここで既定を置くと、核が決めた寸法と
        # worker が使う倍率が食い違い、寸法の検査を通ってから別の大きさが出る。
        target_scale = constraints.get("upscale_scale")
        if target_scale is not None:
            target_scale = _integer(target_scale, "upscale scale")
            if not 1 <= target_scale <= 8:
                raise ValueError("upscale scale must be in the range 1..8")
        declared = constraints.get("steps", runtime_options.get("default_steps"))
        if declared is None and not upscaling:
            raise ValueError("image steps were not resolved for this model")
        steps = _integer(declared, "image steps") if declared is not None else 0
        count = _integer(output.get("count", 1), "image count")
        strict_edit = constraints.get("strict_edit", False)
        edit_mode = constraints.get("edit_mode", "reference")
        if not isinstance(strict_edit, bool):
            raise ValueError("strict_edit must be a boolean")
        if strict_edit:
            # ここの width/height は画布（元画像）の寸法である。生成されるのは
            # 塗った範囲＋64px の切り抜きだけで、この値はモデルに渡らない。
            # 2048 は根拠の残っていない丸い数で、写真を原寸で直せなくしていた。
            # core の取り込み上限（MAX_IMPORT_PIXELS = 24,000,000）に合わせる。
            # 境界の都合で core は import できないため、同じ値をここに置く。
            if not 1 <= width <= 8192 or not 1 <= height <= 8192:
                raise ValueError("strict edit dimensions must be in the range 1..8192")
            if width * height > 24_000_000:
                raise ValueError("strict edit canvas exceeds the 24,000,000 pixel bound")
        elif upscaling:
            # ここの width/height は拡大後の寸法である。倍率は重みが持っている
            # ので core が掛け算をして渡す。16 の倍数は要求しない（4 倍すると
            # 元の寸法が 4 の倍数であることを強いることになる）。
            if not 1 <= width <= 8192 or not 1 <= height <= 8192:
                raise ValueError("upscale dimensions must be in the range 1..8192")
            if width * height > 24_000_000:
                raise ValueError("upscale output exceeds the 24,000,000 pixel bound")
        elif not 256 <= width <= 2048 or not 256 <= height <= 2048 or width % 16 or height % 16:
            raise ValueError("image dimensions must be multiples of 16 in the range 256..2048")
        # Public output count remains capped at eight. Three additional bounded
        # candidates are internal-only for semantic retry selection.
        if not upscaling and not 1 <= steps <= 50:
            raise ValueError("image steps or output count is outside the bounded range")
        if not 1 <= count <= 11:
            raise ValueError("image steps or output count is outside the bounded range")
        if upscaling and count != 1:
            # 乱数が無いので、何枚頼まれても同じ絵にしかならない。
            raise ValueError("an upscale produces exactly one image")
        # LoRA は core が解決して渡す。worker は載せるだけで、どれを載せるかは
        # 決めない。系統の照合や枚数の上限は core 側にある。
        loras = self._loras(worker_inputs.get("loras", []) if isinstance(worker_inputs, dict) else [])
        prompt = request.get("intent")
        if not isinstance(prompt, str) or not prompt:
            raise ValueError("image prompt is required")
        seed = _integer(constraints.get("seed", 0), "image seed")
        if not 0 <= seed <= 2**63 - count:
            raise ValueError("image seed is outside the supported range")
        # 置き場所は要求ごとに変わる（broker が gpu0 と host のどちらを割り当てたか）。
        # model_id だけを鍵にすると、VRAM に載せた adapter を host 配置の要求へ
        # そのまま使ってしまう。
        adapter_class = globals()[ADAPTERS[runtime_adapter]]
        # transformer を量子化したままでは LoRA を差せない adapter は、LoRA が要るときだけ
        # 量子化なしで読み直す。常駐の取り違えを防ぐため、鍵にも入れる。
        unquantized = bool(
            loras
            and getattr(adapter_class, "LORA_NEEDS_UNQUANTIZED_TRANSFORMER", False)
            and family_options.get("transformer_quantization", "none") != "none"
        )
        if unquantized:
            family_options = {**family_options, "transformer_quantization": "none"}
        key = (model_id, device_mode, unquantized)
        adapter = self.adapters.get(key)
        if adapter is None:
            # 1 度に 1 つだけ常駐させる。単一 GPU では並べられない。
            if loras and not hasattr(adapter_class, "apply_loras"):
                raise ValueError("this image adapter cannot take LoRAs")
            adapter = adapter_class(
                model_path,
                device_mode=device_mode,
                disable_mmap=disable_mmap,
                **family_options,
            )
            self.adapters = {key: adapter}
        if loras:
            adapter.load()
            adapter.apply_loras(loras)
        elif getattr(adapter, "_applied_loras", None):
            # 前の要求の LoRA を外す。外さないと、指定していないのに効き続ける。
            adapter.apply_loras([])
        outputs = []
        generation_sec = 0.0
        if operation == "image.edit" and strict_edit and edit_mode != "outpaint" and mask_path is None:
            raise ValueError("strict edit requires an edit mask")
        if edit_mode == "masked_edit" and mask_path is None:
            # 塗った所が無ければ、これは参照編集であって別の用事である。
            # 黙って別のものを作らない。
            raise ValueError("a masked edit requires an edit mask")
        texture_reference = (operation == "image.edit" and edit_mode == "reference"
                             and not strict_edit and isinstance(constraints.get("scene_texture"), dict))
        bounded_reference = texture_reference or (
            operation == "image.edit" and edit_mode == "reference" and not strict_edit
            and runtime_options.get("fit_reference_to_output") is True
        )
        for index in range(count):
            output_seed = seed + index
            output_path = output_dir / f"output-{index}.png"
            if erasing:
                assert source_path is not None
                if mask_path is None:
                    raise ValueError("erasing requires an edit mask")
                result = adapter.erase(source_path, mask_path, output_path)
            elif upscaling:
                assert source_path is not None
                result = adapter.upscale(source_path, output_path, target_scale)
            elif operation == "image.edit":
                assert source_path is not None
                result = adapter.edit(ImageEditRequest(
                    prompt=prompt,
                    source_path=source_path,
                    mask_path=mask_path,
                    width=width,
                    height=height,
                    steps=steps,
                    seed=output_seed,
                    output_path=output_path,
                    strict_edit=strict_edit,
                    edit_mode=edit_mode,
                    reference_paths=reference_paths + profile_reference_paths,
                    fit_reference_to_output=bounded_reference,
                ))
            else:
                result = adapter.generate(ImageGenerationRequest(
                    prompt=prompt,
                    width=width,
                    height=height,
                    steps=steps,
                    seed=output_seed,
                    output_path=output_path,
                    reference_paths=profile_reference_paths,
                ))
            generation_sec += float(adapter.last_generation_sec or 0)
            if runtime_adapter in OPAQUE_NATIVE_ADAPTERS:
                # Native alpha is not accepted for this measured configuration.
                # Keep RGB untouched and let core's existing matting stage handle
                # explicit cutout requests; tiny VAE alpha errors must not make
                # ordinary backgrounds or opaque material textures translucent.
                with Image.open(result.output_path) as image:
                    opaque = image.convert("RGBA")
                    opaque.putalpha(255)
                    opaque.save(result.output_path, format="PNG")
            outputs.append({
                "path": str(result.output_path),
                "mime_type": "image/png",
                "width": source_size[0] if strict_edit and edit_mode != "outpaint" and source_size is not None else (result.width or width),
                "height": source_size[1] if strict_edit and edit_mode != "outpaint" and source_size is not None else (result.height or height),
                **({"scale": adapter.scale} if upscaling else {}),
                "seed": result.seed,
            })
        # 部分退避で走ったなら、CPU 側も手放す。
        #
        # host は cpu_offload を「重みを抱えない載せ方」として扱い、常駐の数に
        # 入れていない（jobs.py の _RESIDENT_MODES）。ところが worker は adapter を
        # 持ったままで、重みは CPU の RAM に残っていた。VRAM を空けた分が RAM へ
        # 移っただけである。
        #
        # 実測: LLM が mmap で 15 GB、FLUX.2 の text_encoder が 12 GB を抱え、
        # RAM 30 GB が尽きて 1 枚目の描画が 176 秒かかった（本来 3.7 秒）。
        # 手放すと次回はディスクから読み直すが、実測 7.6 秒である。
        # 続きがあるなら抱えたままにする。まとめ生成で 1 件ごとに手放すと、
        # 12 GB の重みを毎回読み直すことになり、RAM 逼迫がむしろ悪化する
        # （実測: 4 枚の batch で 2 枚目が 147 秒。単発なら 23 秒）。
        if device_mode == "cpu_offload" and not runtime_options.get("keep_resident"):
            self._release_adapters()
        return {
            "outputs": outputs,
            "model": {
                "id": model_id,
                "version": str(model["version"]),
                "weights_hash": str(model["weights_hash"]),
                "license": str(model["license"]),
                "runtime_adapter": str(model["runtime_adapter"]),
                # 何で作ったかは adapter が知っている。native の経路は diffusers を
                # 通らないので、その版を記録すると嘘になる。
                "runtime_version": (
                    getattr(adapter, "runtime_version", None)
                    or importlib.metadata.version("diffusers")
                ),
            },
            "seed": seed,
            "postprocessing": ["alpha.set_opaque"] if runtime_adapter in OPAQUE_NATIVE_ADAPTERS else (
                ["reference.fit_to_output", "pil.convert.rgba"] if bounded_reference else
                ["pil.convert.rgba", "outpaint.source_pixel_copy"]
                if operation == "image.edit" and edit_mode == "outpaint"
                else ["pil.convert.rgba", "strict_edit.mask_composite", "strict_edit.protected_pixel_copy"]
                if operation == "image.edit" and strict_edit
                else ["pil.convert.rgba"]
            ),
            "runtime_metrics": {
                "load_sec": float(adapter.load_sec or 0),
                "generation_sec": generation_sec,
                "device_mode": device_mode,
                "disable_mmap": disable_mmap,
                # 同じ重みでも、量子化で出る絵は変わる（実測: text_encoder を
                # int4 にすると埋め込みの誤差が 14% に跳ね、絵が別物になった）。
                # 来歴に残せるよう報告する。
                **{key: family_options[key]
                   for key in ("text_encoder_quantization", "transformer_quantization")
                   if key in family_options},
                **getattr(adapter, "quantization_metrics", {}),
                "placement": adapter.placement,
                "vram_budget_bytes": int(os.environ.get("MEDIA_FORGE_VRAM_BUDGET_BYTES") or 0),
                # この process が実際に確保した量。外から カード全体を見ると、
                # 同時に載っている LLM のぶんまで数えてしまう。
                **({} if native else _own_vram_peak()),
            },
        }


def _apply_vram_budget() -> int:
    """貸してもらった枠を超えないよう、この process を縛る。

    枠は ControlDeck が空き状況から決める。add-on は他に何が載っているか知らない
    ので、固定値を名乗ると LLM の構成が変わるたびに破綻する。縛っておけば、
    見積りを外しても落ちるのはこの process だけで、同じカードに載っている LLM は
    無傷で済む（実測 2026-09-05、枠 7/6/4/3 GiB のいずれでも LLM は無傷だった）。
    """
    raw = os.environ.get("MEDIA_FORGE_VRAM_BUDGET_BYTES")
    if not raw:
        return 0
    try:
        budget = int(raw)
    except ValueError:
        raise ValueError("MEDIA_FORGE_VRAM_BUDGET_BYTES must be an integer") from None
    if budget <= 0:
        raise ValueError("MEDIA_FORGE_VRAM_BUDGET_BYTES must be positive")
    try:
        import torch

        if not torch.cuda.is_available():
            return 0
        total = torch.cuda.get_device_properties(0).total_memory
    except Exception:  # noqa: BLE001 - GPU が無い経路では縛るものが無い
        return 0
    if total <= 0:
        return 0
    torch.cuda.set_per_process_memory_fraction(min(1.0, budget / total), 0)
    return budget


def _own_vram_peak() -> dict[str, int]:
    """この process の VRAM ピーク。

    カード全体の使用量を外から見る測り方だと、同時に載っている LLM のぶんが
    そのまま加算される。実際それで FLUX.2 Klein 4B（重み 15GB）に 30.1GB の
    読み込みピークが記録され、32GB のカードに載らないモデルとして扱われていた。
    確保した本人に聞けば、他人のぶんは混ざらない。
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return {}
        return {
            "peak_vram_bytes": int(torch.cuda.max_memory_allocated()),
            "reserved_vram_bytes": int(torch.cuda.max_memory_reserved()),
        }
    except Exception:  # noqa: BLE001 - 測れないことは生成の失敗ではない
        return {}


def main() -> int:
    _terminate_with_parent()
    worker = ImageWorker()
    # readline を使う。`for raw in sys.stdin.buffer` は先読みバッファが
    # 埋まるか EOF まで1行目を返さないので、stdin を開いたまま次の要求を
    # 待つ使い方（model を載せたままの常駐）だと止まる。
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return 0
        if len(raw) > MAX_MESSAGE_BYTES:
            return 2
        try:
            value = worker.handle(json.loads(raw))
            response = {"ok": True, "result": value}
        except Exception as exc:
            try:
                import torch

                is_oom = isinstance(exc, torch.OutOfMemoryError)
            except ImportError:
                is_oom = False
            response = {
                "ok": False,
                "error": {
                    "code": "resource_oom" if is_oom else "worker_error",
                    "message": str(exc)[:300],
                },
            }
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()
        if not response["ok"]:
            return 3


if __name__ == "__main__":
    raise SystemExit(main())
