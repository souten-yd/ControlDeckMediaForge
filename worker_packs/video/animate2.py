from __future__ import annotations

"""Wan2.2 Animate-2 14B（蒸留版）: 参照画像 1 枚 + 動きの手本の動画 1 本 -> 動画。

動画 worker（worker.py）から呼ばれる。diffusers 0.43 の ModularPipeline を、
runtimes/joyai-diffusers の Python で動かす（新しい venv は作らない）。

GPU で実際に走らせて確かめた事実（2026-12、AMD Radeon AI PRO R9700 / gfx1201）:

* diffusers 標準の注意（cached モード）は flex の BlockMask を使う。compile しないと
  133GB を要して OOM、compile すると ROCm で固まる。そこでフレームごとの素の
  SDPA に置き換える（`frame_wise_cached_attention`）。BlockMask と同じ softmax になる
* 重みは fp8 で持ち bf16 で計算する（layerwise casting）。transformer が GPU に丸ごと載る。
  text encoder は group offload（leaf_level）
* VAE の conv3d は MIOpen（torch の cudnn 経路）を通すと 1 回 4.8 秒かかり、49 フレームの
  符号化だけで 20 分を超えた。cudnn を切ると bf16 で 0.032 秒（約 150 倍）。fp32 は cudnn を
  切ると im2col で OOM する。そこでこの process では cudnn を切り、VAE は bf16 で動かす
  （2026-12-18 実測・gfx1201。worker.py の「bf16 は復号が 18 倍遅い」は MIOpen 経路での値）
* 復号の間は transformer を GPU から降ろす（並ぶと復号の conv3d で OOM した）。タイル分割は使わない

2026-12-18 に gfx1201 で Animate2Runner を直接動かし、768x512・49 フレーム・10 steps で
生成 262 秒・torch の最大 21GiB（ComfyUI の int8 と同じ画質）を確かめた。数値の同値は
tests/test_video_animate2.py が見ている。
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any

ADAPTER = "diffusers.wan2.2-animate2"
MODEL_ID = "Wan-AI/Wan2.2-Animate-2-14B-Distilled-Diffusers"
# 動画は 4n+1 フレーム（時間方向の圧縮が 4）。長い手本は SEGMENT 単位で分けて作る。
SEGMENT_FRAME_LENGTH = 49
DEFAULT_FRAMES = 49
DEFAULT_STEPS = 10
DEFAULT_FPS = 16
# latent の 8 倍圧縮 x patch 2。これの倍数でないと寸法が崩れる。
SIZE_MULTIPLE = 16


def frame_wise_cached_attention(
    q: Any, k: Any, v: Any, k_ref: Any, v_ref: Any, *,
    frames: int, height_width: int, ref_frames: int, ref_height_width: int,
) -> Any:
    """生成の latent フレーム f の query が見る範囲を、フレームごとの SDPA で作る。

    f の query は「生成の全 token」と「参照のフレーム f-1 の token（0 <= f-1 < ref_frames）」
    を見る。その 2 つを連結した K/V に素の `scaled_dot_product_attention` をかければ、
    マスク付き注意と同じ結果になる（マスクを作らない・compile しない）。

    q, k, v は (B, L, H, D)（rope 適用済み）。L は frames*height_width 以上で、
    その先（padding）の query は触らず返す。k_ref, v_ref は (B, Lr, H, D)。
    戻りは q と同じ形（B, L, H, D）。
    """
    import torch
    import torch.nn.functional as F

    valid = frames * height_width
    if q.shape[1] < valid or k.shape[1] < valid or v.shape[1] < valid:
        raise ValueError("the attention inputs are shorter than the generated frames")
    if k_ref.shape[1] < ref_frames * ref_height_width:
        raise ValueError("the reference keys are shorter than the reference frames")
    # (B, L, H, D) -> (B, H, L, D)
    q_t = q.transpose(1, 2)
    k_t = k[:, :valid].transpose(1, 2)
    v_t = v[:, :valid].transpose(1, 2)
    k_ref_t = k_ref.transpose(1, 2)
    v_ref_t = v_ref.transpose(1, 2)
    out = torch.empty_like(q[:, :valid])
    for frame in range(frames):
        start, stop = frame * height_width, (frame + 1) * height_width
        reference = frame - 1
        if 0 <= reference < ref_frames:
            r_start, r_stop = reference * ref_height_width, (reference + 1) * ref_height_width
            key = torch.cat([k_t, k_ref_t[:, :, r_start:r_stop]], dim=2)
            value = torch.cat([v_t, v_ref_t[:, :, r_start:r_stop]], dim=2)
        else:
            key, value = k_t, v_t
        out[:, start:stop] = F.scaled_dot_product_attention(
            q_t[:, :, start:stop], key, value
        ).transpose(1, 2)
    return torch.cat([out, q[:, valid:]], dim=1)


def make_processor_class() -> Any:
    """diffusers の processor を継承した、フレームごとの SDPA 版を作る。

    diffusers を import できる環境（joyai-diffusers）でだけ呼ぶ。cached 以外の
    モードは上流の処理をそのまま使う。
    """
    from diffusers.models.transformers import transformer_wan_animate_2 as wa2

    class FrameSdpaProcessor(wa2.WanAnimate2AttnProcessor):
        def __call__(
            self, attn, hidden_states, rotary_emb, grid_sizes, kv_cache, kv_cache_mode,
            rope_stride=1, reference_rotary_emb=None, reference_grid_sizes=None,
            reference_rope_stride=1, attention_mask=None, origin_latent_frames=None,
            origin_latent_hw=None,
        ):
            if kv_cache_mode != "cached":
                return super().__call__(
                    attn, hidden_states, rotary_emb, grid_sizes, kv_cache, kv_cache_mode, rope_stride
                )
            q, k, v = wa2._get_qkv_projections(attn, hidden_states, None)
            q, k = attn.norm_q(q), attn.norm_k(k)
            q, k, v = (item.unflatten(2, (attn.heads, -1)) for item in (q, k, v))
            q = wa2.rope_apply(q, grid_sizes, rotary_emb, rope_stride).type_as(v)
            k = wa2.rope_apply(k, grid_sizes, rotary_emb, rope_stride).type_as(v)
            k_ref, v_ref = kv_cache.get()
            k_ref = wa2.rope_apply(
                k_ref, reference_grid_sizes, reference_rotary_emb, reference_rope_stride
            ).type_as(v)
            frames, height, width = grid_sizes[0].tolist()
            ref_frames, ref_height, ref_width = reference_grid_sizes[0].tolist()
            out = frame_wise_cached_attention(
                q, k, v, k_ref, v_ref,
                frames=frames, height_width=height * width,
                ref_frames=ref_frames, ref_height_width=ref_height * ref_width,
            )
            hidden = out.flatten(2, 3).type_as(q)
            return attn.to_out[1](attn.to_out[0](hidden))

    return FrameSdpaProcessor


def offload_reference_cache() -> None:
    """参照の K/V を CPU に置き、使う層の分だけ GPU へ戻す。

    768x512・49 フレームで参照の K/V は 40 層で約 16GiB になり、fp8 の transformer（約 15GiB）と
    並ぶと 32GiB に収まらなかった（2026-12-18 実測）。1 層ずつ戻せば GPU に要るのは 1 層分。
    """
    from diffusers.models.transformers import transformer_wan_animate_2 as wa2

    cache_class = wa2.WanAnimate2KVLayerCache
    if getattr(cache_class, "_mediaforge_offloaded", False):
        return

    def store(self: Any, key: Any, value: Any) -> None:
        self.device = key.device
        self.key = key.to("cpu")
        self.value = value.to("cpu")

    def get(self: Any) -> tuple[Any, Any]:
        if self.key is None:
            raise RuntimeError("The KV cache is empty. Run the reference pass before the generation pass.")
        device = getattr(self, "device", self.key.device)
        return self.key.to(device, non_blocking=True), self.value.to(device, non_blocking=True)

    cache_class.store = store
    cache_class.get = get
    cache_class._mediaforge_offloaded = True


def install_frame_sdpa(transformer: Any) -> int:
    """BlockMask を作らず、全 block の自己注意をフレームごとの SDPA にする。"""
    offload_reference_cache()
    processor_class = make_processor_class()
    transformer.create_mask = lambda *args, **kwargs: None
    count = 0
    for block in transformer.blocks:
        block.self_attn.processor = processor_class()
        count += 1
    return count


def round_frames(available: int, requested: int) -> int:
    """手本が足りないときは、取れる分を 4n+1 へ切り下げる。5 に満たなければ 0。"""
    count = min(available, requested)
    count -= (count - 1) % 4
    return count if count >= 5 else 0


def decode_driving_frames(
    video: Path, *, width: int, height: int, fps: int, limit: int, work: Path
) -> list[Any]:
    """動きの手本を fps に揃え、寸法へ中央で切り出して PIL の列にする。"""
    from PIL import Image

    filters = (
        f"fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height}"
    )
    completed = subprocess.run(
        [
            shutil.which("ffmpeg") or "/usr/bin/ffmpeg", "-hide_banner", "-loglevel", "error",
            "-nostdin", "-y", "-i", str(video), "-an", "-vf", filters,
            "-frames:v", str(limit), str(work / "%06d.png"),
        ],
        check=False, capture_output=True, timeout=600,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace")[-300:]
        raise ValueError(f"the driving video could not be decoded: {detail}")
    frames = []
    for path in sorted(work.glob("*.png")):
        with Image.open(path) as image:
            frames.append(image.convert("RGB").copy())
    return frames


def fit_reference(path: Path, width: int, height: int) -> Any:
    """参照画像を寸法の比へ中央で切り出して拡縮する。引き伸ばさない。"""
    from PIL import Image

    with Image.open(path) as source:
        image = source.convert("RGB")
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(width, round(image.width * scale)), max(height, round(image.height * scale))),
        Image.LANCZOS,
    )
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    return resized.crop((left, top, left + width, top + height))


def to_pil_frames(produced: Any) -> list[Any]:
    """pipeline の戻り（PIL か 0..1 / uint8 の配列の列）を PIL の列にそろえる。"""
    import numpy as np
    from PIL import Image

    frames = produced
    # 戻りは「動画の列」（list の list）か、(batch, frames, H, W, C) の配列・tensor。1 本目を取る。
    if isinstance(frames, (list, tuple)) and frames and isinstance(frames[0], (list, tuple)):
        frames = frames[0]
    elif isinstance(frames, (list, tuple)) and len(frames) == 1 and hasattr(frames[0], "ndim"):
        frames = frames[0]
    if hasattr(frames, "detach"):
        frames = frames.detach().float().cpu().numpy()
    while hasattr(frames, "ndim") and frames.ndim > 4:
        frames = frames[0]
    if hasattr(frames, "ndim") and frames.ndim == 4 and frames.shape[1] in (1, 3) and frames.shape[-1] not in (1, 3):
        frames = np.transpose(frames, (0, 2, 3, 1))  # (frames, C, H, W) -> (frames, H, W, C)
    result = []
    for item in frames:
        if not isinstance(item, Image.Image):
            array = np.asarray(item)
            if array.dtype != np.uint8:
                array = (array * 255).clip(0, 255).astype("uint8")
            item = Image.fromarray(array)
        result.append(item.convert("RGB"))
    return result


def release_gpu_memory() -> None:
    """参照の切れた tensor を回収してから、使っていない予約を返す。

    同じ process で 4 本目を作ったとき、予約のうち 20GiB が「予約済み・未使用」のまま残り、
    符号化の conv3d（7.6GiB）が取れずに OOM した（2026-12-18）。前の job の途中の値が
    循環参照で残ると empty_cache だけでは返らないので、先に gc を回す。
    """
    import gc

    import torch

    gc.collect()
    torch.cuda.empty_cache()


class Animate2Runner:
    """読み込みは process が生きている間だけ使い回す（worker.py の方針）。"""

    def __init__(self) -> None:
        self._pipeline: Any = None
        self._path: Path | None = None
        self.load_sec = 0.0

    def _load(self, model_path: Path) -> Any:
        if self._pipeline is not None and self._path == model_path:
            return self._pipeline
        # 手元の重みだけで動かす。ネットへ取りに行かない。
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        import torch
        from diffusers import ModularPipeline
        from diffusers.hooks import apply_group_offloading

        started = time.monotonic()
        device = torch.device("cuda:0")
        pipeline = ModularPipeline.from_pretrained(str(model_path))
        # MIOpen の conv3d は桁違いに遅い（上の注記）。この process の conv は torch の素の実装で回す。
        torch.backends.cudnn.enabled = False
        pipeline.load_components(torch_dtype=torch.bfloat16)
        install_frame_sdpa(pipeline.transformer)
        for name in ("vae", "image_encoder"):
            getattr(pipeline, name).to(device)
        apply_group_offloading(
            pipeline.text_encoder, onload_device=device, offload_device=torch.device("cpu"),
            offload_type="leaf_level", use_stream=True,
        )
        pipeline.transformer.enable_layerwise_casting(
            storage_dtype=torch.float8_e4m3fn, compute_dtype=torch.bfloat16
        )
        pipeline.transformer.to(device)
        # VAE の符号化・復号の間だけ transformer を GPU から降ろす。cudnn を切った conv3d は
        # im2col の作業域（1 回 7.6GiB）を取り、fp8 の transformer（約 15GiB）と並ぶと OOM した。
        # どちらも区間（segment）ごとにノイズ除去の輪の中で呼ばれるので、終わったら必ず戻す。
        # 戻さないと 2 区間目からのノイズ除去が CPU で走る。
        def with_transformer_unloaded(call: Any) -> Any:
            def wrapped(tensor: Any, *args: Any, **kwargs: Any) -> Any:
                pipeline.transformer.to("cpu")
                release_gpu_memory()
                try:
                    return call(tensor.to(torch.bfloat16), *args, **kwargs)
                finally:
                    pipeline.transformer.to(device)
            return wrapped

        pipeline.vae.encode = with_transformer_unloaded(pipeline.vae.encode)
        pipeline.vae.decode = with_transformer_unloaded(pipeline.vae.decode)
        self.load_sec = time.monotonic() - started
        self._pipeline = pipeline
        self._path = model_path
        return pipeline

    def generate(
        self, model_path: Path, *, image: Path, driving: Path, prompt: str,
        width: int, height: int, frames: int, steps: int, fps: int, seed: int,
    ) -> list[Any]:
        """PIL のフレーム列を返す。フレーム数は手本の長さで短くなり得る。"""
        if width % SIZE_MULTIPLE or height % SIZE_MULTIPLE:
            raise ValueError(f"width and height must be multiples of {SIZE_MULTIPLE}")
        import torch

        pipeline = self._load(model_path)
        release_gpu_memory()
        with tempfile.TemporaryDirectory(prefix="mediaforge-animate2-") as temporary:
            driving_frames = decode_driving_frames(
                driving, width=width, height=height, fps=fps, limit=frames, work=Path(temporary)
            )
        count = round_frames(len(driving_frames), frames)
        if count == 0:
            raise ValueError("the driving video is too short (at least 5 frames at the output frame rate)")
        reference = fit_reference(image, width, height)
        produced = pipeline(
            image=reference,
            driving_video=driving_frames[:count],
            driving_video_fps=fps,
            fps=fps,
            segment_frame_length=SEGMENT_FRAME_LENGTH,
            prompt=prompt,
            height=height,
            width=width,
            num_inference_steps=steps,
            generator=torch.Generator("cpu").manual_seed(seed),
            output="videos",
        )
        try:
            return to_pil_frames(produced)
        finally:
            del produced
            release_gpu_memory()
