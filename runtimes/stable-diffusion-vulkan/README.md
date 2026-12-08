# Pinned native Vulkan image runtime

Qwen-Image-2.1 uses stable-diffusion.cpp commit
`6dcb5bbd4278aa8f6d851f7515e87555f8e757b7`, including its patched GGML submodule
`4bf5f6000653b7881d00963cd6ddb665ccd62a8d`.
This is a separate build of the existing native runtime, not a new service or
model scheduler. Keep the adopted FLUX/H3 build `97d2990` available.

Build outside the repository and all Python environments, using CMake, Ninja,
a C++ compiler, Vulkan headers/libraries and glslc:

```sh
git clone https://github.com/leejet/stable-diffusion.cpp source
git -C source checkout --detach 6dcb5bbd4278aa8f6d851f7515e87555f8e757b7
git -C source submodule update --init --recursive
cmake -S source -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DSD_VULKAN=ON -DSD_HIPBLAS=OFF -DSD_CUDA=OFF \
  -DSD_WEBP=OFF -DSD_WEBM=OFF -DGGML_NATIVE=OFF
cmake --build build --target sd-cli -j 4
build/bin/sd-cli --list-devices
```

The default runtime directory is the Feature data directory's
`runtimes/stable-diffusion-cpp-6dcb5bb-vulkan`. An operator may override it with
`MEDIA_FORGE_NATIVE_VULKAN_RUNTIME_ROOT`. It contains `build/bin/sd-cli` and
`runtime.json`. The latter records the exact source, binary SHA-256 and verified
mapping from Host admission to the Vulkan physical device:

```json
{
  "schema_version": 1,
  "commit": "6dcb5bbd4278aa8f6d851f7515e87555f8e757b7",
  "ggml_commit": "4bf5f6000653b7881d00963cd6ddb665ccd62a8d",
  "backend": "vulkan",
  "binary_sha256": "REPLACE_WITH_SHA256_OF_THIS_BUILD",
  "broker_device_id": "gpu0",
  "vulkan_device_index": 1,
  "device_name": "AMD Radeon AI PRO R9700 (RADV GFX1201)"
}
```

The device index/name above are the measured mapping on the evaluation machine,
not portable defaults. Verify the physical PCI device against Host gpu0 before
writing a profile. The worker exposes just that index to GGML, checks its name
as Vulkan0 and refuses a mismatched lease. Actual inference requires an active
Host lease; device enumeration and compilation do not establish acceptance.
The binary is verified before execution; native children are bound to the
worker lifetime with Linux PDEATHSIG so cancellation cannot leave inference alive.

Model weights remain in the existing model store. Model Management uses its
ordinary license acceptance and atomic, digest-verified installer. Exact component
snapshots already in the shared HF cache may be copied into staging; external
symlink escapes are rejected and cached files still undergo full SHA verification.
Missing runtimes remain unavailable after weights are downloaded.

Qwen is a manual-only research configuration. The existing FLUX default and
ROCm Python dependencies remain unchanged. Only capabilities and dimensions
which pass the [evaluation](../../docs/implementation/qwen-image-21-vulkan-20260922.md)
may be promoted in the catalog.

## Anima-Control-Pose patch (separate build)

`patches/anima-control-6dcb5bb.patch` adds pose control for Anima on top of the same commit
`6dcb5bbd4278aa8f6d851f7515e87555f8e757b7` (about 120 added lines in `anima.hpp`, `model.hpp`
and `diffusion_engine.cpp`; upstream has no equivalent PR). It is a **separate build**; the
unpatched `97d2990` and `6dcb5bb` builds stay as they are.

```sh
git -C source switch -c anima-control 6dcb5bbd4278aa8f6d851f7515e87555f8e757b7
git -C source apply ../patches/anima-control-6dcb5bb.patch   # sha256 of the patch is recorded in runtime.json
# then build exactly as above into build-animactl/
```

How it works: the skeleton image given with `--control-image` is VAE-encoded once, patchified
(`c, m, n` order, the same as the DiT patch embed), multiplied by the adapter's
`control_embedder.proj` (`Linear 64 -> 2048`) on the host, scaled by `--control-strength`, and
added to the patch-embed output. The adapter file is named by the environment variable
`SD_ANIMA_CONTROL_EMBEDDER`; its rank-16 LoRA half is an ordinary LoRA for `--lora-model-dir`.
Without the variable the build behaves exactly like stock `6dcb5bb`.

The adapter weights (`xihye/Anima-Control-Pose`) carry the CircleStone non-commercial license
inherited from Anima. Do not bundle or redistribute them.

CPU check (2026-12-08, Turbo v1.1, 512x512, 8 steps, `--backend CPU`, no GPU used, about 3.5 minutes
per image): with the adapter's LoRA half the loader reports `1016 / 1018` LoRA tensors applied (the
two left are exactly `control_embedder.proj.{weight,bias}`), the log shows
`anima control: strength 1.00, 1024 tokens`, and the same seed gives a different picture with
strength 1 than with strength 0. Pose adherence itself is NOT yet judged; that needs a real DWPose
skeleton and the GPU run.
