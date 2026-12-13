# ControlDeck Media Forge

ControlDeck Media Forge is a **local-first, general-purpose media generation add-on** for ControlDeck.

The project is not intended to be a simplified ComfyUI clone. Its primary interface is chat/agent/API driven: users and coding agents request the media they need, while Media Forge selects an appropriate local model/engine, runs generation or editing as a managed job, validates the result, and returns reusable assets with provenance.

Primary targets:

- General image generation and image editing
- General video / animation generation
- Asset creation from OpenCode, Codex, OMO, and other coding agents
- M5Stack companion assets with strict pixel/alpha/layout constraints
- 2D game assets, sprite sheets, UI, backgrounds, VFX, and engine-ready packs
- Web/app assets
- Character/style consistency and reusable asset libraries
- Blender-assisted 3D asset production
- Manga archive indexing and, where the user has the necessary rights, opt-in reference/training workflows

The system is designed around **capabilities, not model names**. Models and runtimes are replaceable workers/adapters; recipes/presets are optional constraints layered on top of the same general media APIs.

ControlDeck integration is also deliberately generic: Media Forge remains a separate add-on/runtime, while ControlDeck provides reusable extension points for embedded UI, scoped identity/files/projects, Jobs, workflow/agent contributions, notifications, and a shared AI/GPU resource broker. Media-specific UI/tools are exposed only while the add-on is enabled and authorized.

## Current implementation

MF0-0 through MF0-7 / G0 are complete: the isolated service, durable fake-worker
jobs, assets/provenance, embedded workspace, ControlDeck Jobs/Broker/files,
Workflow, Context Action, and real OpenCode tool discovery/call have passed their
real-process acceptance checks. G1 local image generation is complete with a
measured FLUX.2 Klein 4B automatic route, real R9700/ROCm evidence, and the
verified GitHub release-bundle standard installation path. Public contracts are
frozen at G1; later goals must extend them without breaking existing consumers.
See `docs/implementation-status.md`.

## Run locally

```bash
./mf.sh doctor
./mf.sh serve
./mf.sh model list
./mf.sh blender status
```

Open <http://127.0.0.1:9130/>. The service binds to loopback only in G0.

Normal installation uses ControlDeck's trusted `release-bundle` Optional Feature
provider and a verified GitHub Release artifact. Installing `addon.json`
directly and running this source tree remain developer workflows, not the
Settings default. ControlDeck remains the lifecycle, identity, grant, Jobs
bridge, and resource-broker authority; this repository contains all
Media-specific code.

Model downloads are explicit. The adopted local model can
be fetched to the shared Hugging Face cache with
`./mf.sh model download flux2-klein-4b`. The command pins the repository revision
and excludes the redundant single-file checkpoint.

### Importing Civitai / Hugging Face models and LoRAs (CLI)

`./mf.sh models import <ref>...` does what the Settings screen does
(resolve, register in `custom-models.json`, download), without the server or a
ControlDeck login. A `<ref>` is `civitai/<model_id>`, `civitai/<model_id>@<version_id>`,
a Civitai URL (`https://civitai.com/models/<id>?modelVersionId=<v>` or `.../models/<id>/<slug>`),
or a Hugging Face `owner/repo[@rev]`.

```bash
./mf.sh models import civitai/4384                      # dry-run: shows name/family/license/size, writes nothing
./mf.sh models import civitai/4384@128713 owner/repo --accept-license
./mf.sh models import https://civitai.com/models/4384?modelVersionId=128713 --accept-license --json
./mf.sh models import civitai/4384 --accept-license --data-dir /tmp/mf-test   # isolated data dir
```

- Without `--accept-license` nothing is written. With it, the license string shown is passed
  back verbatim as the acceptance, then the weights are fetched by the same installer as the screen.
- A LoRA whose base checkpoint is not installed is skipped with the reason (install the base first);
  a LoRA for a family with no base yet is saved and marked as such. Already-installed models are skipped.
- One failing reference does not stop the rest; the last line is the count of succeeded / skipped /
  failed (exit code 1 if any failed). `--json` prints the same as one document.
- Tokens come from the `CredentialStore` (`CIVITAI_TOKEN` / `HF_TOKEN` env first, then
  `<data_dir>/secrets/`); their values are never printed. `--data-dir` defaults to the same resolution as
  `./mf.sh serve`; when given, the model store is `<data-dir>/models`.

G8 uses a separately provisioned, revision-pinned Blender runtime. It is never
installed into the core venv or ControlDeck. Build it explicitly with
`./mf.sh blender build`; inspect it without changing state with
`./mf.sh blender status`. Media Forge now resolves that existing runtime through
its own versioned registry and shows read-only Blender diagnostics in Settings.
Settings can now start, resume, and cancel a durable install of the exact
trusted Blender 4.5.9 archive. It can also install the recommended 4.5.13
side-by-side, switch or repair a verified managed version, and remove only an
inactive, unreferenced managed runtime after a size/reference preview. The
existing G8 profile remains pinned to 4.5.9. With `./mf.sh serve` running, the
same server orchestrator is available from `./mf.sh blender managed-status`,
`install`, `web-install`, `update`, `switch <runtime-id>`, `repair <runtime-id>`,
`remove-preview <runtime-id>`, and `remove <runtime-id>`; removal prompts unless
`--yes` is explicit. Library now filters Images, Videos, and 3D assets and opens
validated raw GLB or existing G8 project ZIP output in a lazy, locally bundled
interactive viewer. The separately managed browser GUI pack pins TigerVNC and
noVNC by archive size and SHA-256, shows their licenses before installation, and
is installed explicitly from Settings or `web-install`. The session runner and
software-rendered Blender GUI lifecycle are implemented: a scene is copied into
an isolated single-writer session, the fixed Blender runtime is started behind
a Unix-only RFB socket, and Save creates a validated immutable scene revision.
The authenticated RFB gateway and browser/noVNC connection are implemented and
have installed-host acceptance evidence; absence of the pack or software renderer
does not disable image, Library, or existing G8 features. The full 3DS-8 acceptance
matrix remains partial; see the implementation status for its remaining gates.

### Existing external Blender reference

Settings re-registration validates the **server-configured** legacy installation;
it does not search this checkout or accept a filesystem path from the browser.
For an explicitly managed server configuration, `MEDIA_FORGE_BLENDER_LEGACY_ROOT`
selects the existing fixed 4.5.9 runtime root containing `.runtime.json` and
`install/blender`. This is not an arbitrary Blender executable selector: the
trusted manifest, stamp, executable and worker checks must all pass. Never create
a stamp to bypass those checks or modify an existing user installation to make it fit.

The default is `runtimes/blender-4.5.9` under the running code/bundle root. A release
bundle does not include Blender and does not automatically inherit the source
checkout's runtime path. A persisted legacy registry row alone therefore does not
prove that re-registration will work after moving from source to a bundle.
Check the effective service environment and a `ready` external row before an
unregister/re-register acceptance run. Configure the environment through the
server's service manager, not through an agent tool or browser path parameter.
An environment change requires a MediaForge restart after active work is stopped;
it does not require restarting ControlDeck or altering external Blender files.

Unregister removes only the reference; it frees zero external bytes and survives
reconnection. Re-register validates the same configured root. If that root is
missing or invalid, suppression remains and re-registration fails rather than
silently adopting another installation. Managed installation from Settings is
the normal path for users who do not already have a compatible legacy runtime.

## Test

```bash
./mf.sh test
```

Public contracts are documented in [`docs/api.md`](docs/api.md). Current evidence and untested areas are in [`docs/implementation-status.md`](docs/implementation-status.md).

## Planning documents

- [Integrated 3D Studio](docs/design-3d-studio.md) — phased extension of MediaForge's shared image/3D workspace. The compatibility baseline, Blender/runtime lifecycle, Library GLB viewer, scene revisions, and isolated software GUI runner are implemented; the authenticated browser connection, texture workflows, and OpenCode authoring remain planned. Implementation and releases stay in this repository; Blender runs in isolated runtime/session environments.
- [3D implementation plan](docs/implementation/g8-3d-studio-plan.md) — phased work, compatibility gates, real-machine acceptance and coding-agent handoff.
- [3D development and release rules](docs/development-release-3d-studio.md) — existing MediaForge distribution/signing, reference practices from ControlDeck/SonicForge and evidence requirements.

- [Base plan](docs/base-plan.md) — general Media Forge product/runtime architecture and implementation phases.
- [ControlDeck integration plan](docs/controldeck-integration-plan.md) — **normative for add-on integration, enabled-only UI/UX, ControlDeck Jobs integration, and shared AI/GPU resource management**. Where the older base plan describes a Media-Forge-owned global resource scheduler, this integration plan supersedes it: ControlDeck's shared AI Resource Broker is the platform-level admission/queue/lease authority, while Media Forge workers retain only local safety/concurrency guards.

The matching ControlDeck host-side plans are maintained in the ControlDeck repository as `docs/design-addon-platform-v2.md` and `docs/design-ai-resource-broker.md`.

Implementation order and real-machine acceptance gates are documented in
[`docs/implementation/README.md`](docs/implementation/README.md).
