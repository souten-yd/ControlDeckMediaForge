"""どの runtime adapter なら実際に走らせられるか。

core は worker の実装を import しない（AGENTS.md）。しかし「測れる」と
「使える」は別で、その差を利用者に伝えられないと、実行できないモデルの
評価に GPU を 161 秒使って何も選べるようにならない、ということが起きる。
実機で MiniMax がそうだった（2026-08-30）。

ここは core が起動できる adapter の一覧である。worker pack 側の ADAPTERS と
食い違わないことは test が見張る（test は worker を import してよい）。
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .registry import ModelDescriptor

# 画像 worker（worker_packs/image/worker.py）が実装するもの。
IMAGE_ADAPTERS = frozenset({
    "diffusers.flux2-klein",
    "diffusers.joyimage-edit-plus",
    "diffusers.sdxl",
    "diffusers.sdxl-single-file",
    # 拡大は標本化しない。prompt も seed も無く、同じ絵からは同じ絵が出る。
    # 生成ではないが、core が起動する画像 worker の経路としては同じである。
    "spandrel.upscale",
    # FLUX.2-dev 32B。GGUF を stable-diffusion.cpp の pinned build で回す。
    # 動画側の MiniMax H3 と同じ駆動系・同じ commit である。
    "native.stable-diffusion-cpp-flux2",
    "native.stable-diffusion-cpp-qwen-image-21",
    # Anima 2B。同じ Vulkan build（6dcb5bb）を使う。
    "native.stable-diffusion-cpp-anima",
})

# 土台の系統（base_model）を受け取る adapter。worker はこれを LoRA の系統照合と、
# 単一ファイルの pipeline 選びに使う。受け取らない adapter へ送ると要求ごと弾かれる。
BASE_MODEL_ADAPTERS = frozenset({
    "diffusers.sdxl",
    "diffusers.sdxl-single-file",
    "diffusers.flux2-klein",
})

# 別に build した Vulkan の sd-cli（runtimes/stable-diffusion-vulkan/README.md）を要る adapter。
# 重みがあっても build が無ければ選べない。build は 1 つで、これらが共有する。
NATIVE_VULKAN_ADAPTERS = frozenset({
    "native.stable-diffusion-cpp-qwen-image-21",
    "native.stable-diffusion-cpp-anima",
})

# 画像ランタイムの中で走るが、生成の worker とは別の入口を持つもの
# （worker_packs/image/matte.py）。生成の adapter 表に混ぜると、core と worker
# の「実装しているもの」の突き合わせが合わなくなる。
MATTING_ADAPTERS = frozenset({"onnx.matting"})

# 動画 worker（worker_packs/video/worker.py）が実装するもの。
# native の方は stable-diffusion.cpp の pinned build（sd-cli）を叩く。python の
# 重い依存を必要とせず、評価で実際に 640x384 の動画を作れている駆動系である。
VIDEO_ADAPTERS = frozenset({
    "diffusers.wan2.1-t2v",
    "native.stable-diffusion-cpp-minimax-h3",
    # 上流の wan package を使う。テキスト符号化と生成を別 process にする作りで、
    # 評価がその形で実際に動かしている。
    "native.wan2.2",
    # 参照画像 1 枚 + 動きの手本の動画 1 本 -> 動画。動画 worker の中で動くが、
    # Python は runtimes/joyai-diffusers（diffusers 0.43）を使う。
    "diffusers.wan2.2-animate2",
})

# Diffusers 0.43 の専用 runtime（runtimes/joyai-diffusers）で走る adapter。他の diffusers 系は rocm-torch。
JOYAI_ADAPTER = "diffusers.joyimage-edit-plus"
JOYAI_MIN_TIMEOUT_SEC = 600.0
# Animate-2 は joyai-diffusers の Python で動画 worker を起動する。
ANIMATE2_ADAPTER = "diffusers.wan2.2-animate2"
# 43GB の重みの初回読み込みを含む。短い設定でも 30 分は待つ。
ANIMATE2_MIN_TIMEOUT_SEC = 1800.0
# Animate-2 の worker は同じ process で次々に作る。既定の割り当てでは大きな塊が分けられ、
# 5 本目の VAE の符号化（7.6GiB を一度に取る）で「予約済み・未使用 20GiB」でも取れず OOM した。
# 512MB を超える塊を分けない設定で、同じ process で 5 本続けて通った（2026-12-18・gfx1201）。
ANIMATE2_ALLOCATOR_ENV = {
    "PYTORCH_HIP_ALLOC_CONF": "max_split_size_mb:512,garbage_collection_threshold:0.8",
    "PYTORCH_CUDA_ALLOC_CONF": "max_split_size_mb:512,garbage_collection_threshold:0.8",
}

RUNNABLE_ADAPTERS = IMAGE_ADAPTERS | VIDEO_ADAPTERS | MATTING_ADAPTERS


def is_runnable(runtime_adapter: str) -> bool:
    """このモデルを実際に走らせる worker が居るか。

    居ないものは、測れても選べるようにはならない。評価は候補を調べるための
    ものであって、採用の手続きではない。
    """
    return runtime_adapter in RUNNABLE_ADAPTERS


def runtime_installed(runtime_adapter: str, *, vulkan_root: Path | None) -> bool:
    """The independently pinned Vulkan build is required as well as the weights.

    The worker verifies the binary digest and admitted-device mapping before use.
    This inexpensive availability check keeps missing runtimes out of pickers.
    """
    if runtime_adapter not in NATIVE_VULKAN_ADAPTERS:
        return is_runnable(runtime_adapter)
    if vulkan_root is None:
        return False
    try:
        root = vulkan_root.resolve(strict=True)
        executable = (root / "build/bin/sd-cli").resolve(strict=True)
        profile = (root / "runtime.json").resolve(strict=True)
        return (
            executable.is_relative_to(root) and profile.is_relative_to(root)
            and executable.is_file() and profile.is_file() and os.access(executable, os.X_OK)
        )
    except OSError:
        return False


def with_runtime_availability(
    models: tuple[ModelDescriptor, ...], *, vulkan_root: Path | None,
) -> tuple[ModelDescriptor, ...]:
    return tuple(
        replace(item, healthy=False)
        if item.runtime_adapter in NATIVE_VULKAN_ADAPTERS
        and not runtime_installed(item.runtime_adapter, vulkan_root=vulkan_root)
        else item
        for item in models
    )


# CPU（システムRAM）だけで走らせられる adapter。ControlDeck の broker が
# `host` を割り当てたときはこの形で動かす。VRAM を確保しないことが host 配置の
# 条件なので（docs/design-ai-resource-broker.md §0）、GPU を前提にした駆動系は
# ここへ入れない。sd-cli 系と拡大は GPU 前提のまま。
# 画像生成は host（システムRAM）へ置かない。CPU 実行は実測で 1 枚 100 秒、GPU の
# 3.5 秒に対して 28 倍で、待つより LLM を退けたほうが速い。
#
# 「VRAM を少しだけ使って残りは RAM」も測ったが成立しなかった。FLUX.2 Klein 4B /
# 1024² で、group offload の粒度をどれだけ細かくしても VRAM の山は 8.3GB より
# 下がらず（blocks=4: 9.6GB, blocks=2: 8.6GB, blocks=1: 8.3GB）、時間だけが
# 18秒→33秒に伸びた。device_map="balanced" + max_memory は複数 GPU 用で、CPU と
# 混ぜると推論時に device 不一致で落ちる（2026-09-05 実測）。
#
# 空にすると minimum_bytes を宣言しなくなり、broker から見た下限が「全常駐量」に
# なる。入らなければ broker は LLM へ退去を頼み、断られればこの要求は待つ。
# 中途半端な枠で CPU へ落ちるより、退くのを待つほうが速い。
CPU_CAPABLE_ADAPTERS: frozenset[str] = frozenset()


def runs_on_cpu(runtime_adapter: str) -> bool:
    """VRAM を取らずに走らせられるか。host 配置を要求してよいかの判断に使う。"""
    return runtime_adapter in CPU_CAPABLE_ADAPTERS
