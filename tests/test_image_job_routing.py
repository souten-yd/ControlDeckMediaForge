from __future__ import annotations

import hashlib
import asyncio
import inspect
from dataclasses import replace
from pathlib import Path

import pytest

from mediaforge.domain import JobRequest
from mediaforge.host.client import HostIdentity
from mediaforge.host.jobs import HostExecution
from mediaforge.jobs import JobManager, OOM_FLOOR_INCREMENT_BYTES, WorkerFailure
from mediaforge.models import ModelDescriptor, ModelState
from mediaforge.store import Store


def measured_model() -> ModelDescriptor:
    return ModelDescriptor(
        model_id="owner/model",
        family="test",
        version="1",
        revision="a" * 40,
        weights_hash="sha256:" + "b" * 64,
        license="Apache-2.0",
        runtime_adapter="test",
        capabilities=("image.text_to_image",),
        hardware_backends=("rocm",),
        state=ModelState.AVAILABLE,
        policy_rank={"auto": 1},
        required_files=("config.json",),
        weights=(),
        installed=True,
        healthy=True,
        local_path=Path("/model"),
        resident_vram_bytes=100,
        execution_peak_vram_bytes=200,
        cold_load_peak_vram_bytes=300,
        headroom_vram_bytes=50,
        measured_runtime_sec=12.5,
    )


def test_oom_raises_next_broker_admission_floor(tmp_path: Path):
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    model = measured_model()
    job = store.create_job(JobRequest(operation="image.generate", intent="test"))
    execution = HostExecution(
        identity=HostIdentity(
            authorization="Bearer test",
            addon_id="media-forge",
            subject="user:test",
            expires_at=2**31,
            granted_capabilities=frozenset({"jobs.write", "resources.acquire"}),
        ),
        host_job_id="host-job",
        workload_class="interactive",
        owns_terminal=True,
    )

    manager._record_oom(model)
    request = manager._resource_request(job, execution, model, 1.0)

    expected_total = model.measured_vram_bytes + OOM_FLOOR_INCREMENT_BYTES
    assert request["vram"]["execution_peak_bytes"] + request["vram"]["headroom_bytes"] == expected_total
    assert request["vram"]["cold_load_peak_bytes"] + request["vram"]["headroom_bytes"] == expected_total
    assert request["vram"]["confidence"] == "measured"


def test_real_model_rejects_dimensions_outside_measured_envelope_before_lease(tmp_path: Path):
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    model = measured_model()
    model = replace(model, max_width=1024, max_height=1024, max_pixels=1048576)
    job = store.create_job(JobRequest(
        operation="image.generate",
        intent="test",
        constraints={"width": 1536, "height": 512},
    ))

    with pytest.raises(WorkerFailure) as exc:
        manager._validate_generation_limits(job, model)

    assert exc.value.code == "resource_limit"


# ── AI ターンの明示解放（G6 S3） ─────────────────────────────────────────


def host_execution() -> HostExecution:
    return HostExecution(
        identity=HostIdentity(
            authorization="Bearer test",
            addon_id="media-forge",
            subject="user:test",
            expires_at=2**31,
            granted_capabilities=frozenset({"jobs.write", "resources.acquire", "ai.inference"}),
        ),
        host_job_id="host-job",
        workload_class="interactive",
        owns_terminal=True,
    )


class _RecordingHost:
    """lease に対する操作だけを記録する。他は呼ばれたら気づけるよう置かない。"""

    def __init__(self) -> None:
        self.lease_actions: list[tuple[str, str]] = []
        self.canceled_requests: list[str] = []

    async def lease_action(self, identity, lease_id: str, action: str) -> dict:
        self.lease_actions.append((lease_id, action))
        return {"lease_id": lease_id, "state": "released" if action == "release" else "active"}

    async def cancel_resource(self, identity, request_id: str) -> dict:
        self.canceled_requests.append(request_id)
        return {"request_id": request_id, "state": "canceled"}


class _AliveWorker:
    """生きている worker の代わり。stdin も transport も持たない。"""

    returncode: int | None = None
    stdin = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0


def _warm_manager(tmp_path: Path) -> tuple[JobManager, _RecordingHost]:
    store = Store(tmp_path / "data")
    store.initialize()
    host = _RecordingHost()
    manager = JobManager(store, host_client=host)
    # まとめ生成の最中を作る: 続きが来ると宣言され、worker が model を載せたまま
    # 生きている。
    manager._keep_warm = 1
    manager._warm_worker = (_AliveWorker(), "signature")
    return manager, host


def _granted(lease_id: str) -> HostExecution:
    execution = host_execution()
    execution.lease_id = lease_id
    execution.device_id = "gpu0"
    execution.granted_bytes = 9_448_928_051
    return execution


def test_a_batch_carries_its_lease_instead_of_returning_and_asking_again(tmp_path: Path):
    """件と件の間で lease を返さない。返して取り直す隙が、言語モデルを降ろさせる。

    返した瞬間、broker から見た空きは変わらない（worker が VRAM を抱えたまま）
    のに、次の件が改めて 8.8GiB を求める。置けないと判じた broker は、使って
    いない言語モデルを降ろす（ControlDeck: resources/broker.py の
    _ask_for_room → provider.step_aside）。

    実測: 4 枚のまとめ生成で 3 枚目まで同居できて、そこで降りた。申告 8.8GiB は
    実測 6.15GiB の 1.4 倍あり、broker が見る VRAM は 2 秒ごとの標本で最大
    4 秒古く、前の 1 枚の山がまだ見えている間に次の受付が走るためである。
    """
    manager, host = _warm_manager(tmp_path)
    job = manager.store.create_job(JobRequest(operation="image.generate", intent="1 件目"))
    first = _granted("lease-1")

    assert manager._can_carry_lease(job, first), "続きがあるのに返そうとしている"
    manager._carried_lease = first
    manager._carried_model = "owner/model"

    second = host_execution()
    adopted = asyncio.run(manager._adopt_carried_lease(second, measured_model()))

    assert adopted, "持ち回った lease を使っていない"
    assert second.lease_id == "lease-1"
    assert second.device_id == "gpu0"
    assert second.granted_bytes == first.granted_bytes
    # 返してもいないし、求め直してもいない。
    assert host.lease_actions == []
    assert host.canceled_requests == []
    # 同じ lease を二つの execution が持たない。返すのは一度きりである。
    assert first.lease_id is None


def test_the_carried_lease_is_returned_once_the_worker_is_gone(tmp_path: Path):
    """抱えているものが無くなったら lease も返す。

    返し忘れると、broker から見た空きが実際より狭いままになり、次に GPU を
    要る処理（音楽生成や会話）が入らなくなる。順序は「降ろしてから返す」で、
    返しただけでは VRAM は空かない。
    """
    manager, host = _warm_manager(tmp_path)
    manager._carried_lease = _granted("lease-1")
    manager._carried_model = "owner/model"

    asyncio.run(manager._retire_warm_worker())

    assert host.lease_actions == [("lease-1", "release")]
    assert manager._carried_lease is None
    assert manager._warm_worker is None


def test_a_different_model_returns_the_carried_lease_before_asking_again(tmp_path: Path):
    """載せ直すなら、持ち回りを返してから改めて求める。

    lease は「この model をこの device に置いてよい」という許可である。worker が
    別の model へ載せ替えるなら、前の許可を使い回してはいけない。

    大事なのは、諦めるときに必ず返すことである。抱えたまま新しい lease を取ると
    同じ device に 2 つぶんを求めることになり、1 つぶんより入らなくなる——それが
    言語モデルを降ろさせる当のものである。実測で、ここを返し忘れたときの追い出しは
    返して取り直していた頃（50.6 秒）より早く、22.5 秒で起きた。
    """
    manager, host = _warm_manager(tmp_path)
    manager._carried_lease = _granted("lease-1")
    manager._carried_model = "owner/other-model"

    adopted = asyncio.run(manager._adopt_carried_lease(host_execution(), measured_model()))

    assert not adopted
    # 抱えたままにしない。
    assert manager._carried_lease is None
    assert host.lease_actions == [("lease-1", "release")]


def test_the_carried_lease_survives_partial_offload(tmp_path: Path):
    """部分退避（cpu_offload）でも持ち回る。

    _warm_model は「重みを VRAM に抱えているか」で、cpu_offload では毎回 None に
    なる。lease の持ち回りに要るのは別の問い——「同じ worker が同じ model を次も
    走らせるか」である。ここを _warm_model で判じると、実運用の設定（Flux は
    cpu_offload）で一度も持ち回らない。
    """
    manager, host = _warm_manager(tmp_path)
    manager._warm_model = None      # 部分退避では常にこうなる
    manager._carried_lease = _granted("lease-1")
    manager._carried_model = "owner/model"

    second = host_execution()
    assert asyncio.run(manager._adopt_carried_lease(second, measured_model()))
    assert second.lease_id == "lease-1"
    assert host.lease_actions == []


def test_a_lease_on_system_ram_is_not_carried(tmp_path: Path):
    """host（システムRAM）で走ったものは持ち回らない。

    抱えても次が速くならないうえ、broker から見た GPU の空きを狭めるだけになる。
    """
    manager, _host = _warm_manager(tmp_path)
    job = manager.store.create_job(JobRequest(operation="image.generate", intent="RAM で走った"))
    execution = _granted("lease-1")
    execution.device_id = "host"

    assert not manager._can_carry_lease(job, execution)


def test_generation_does_not_unload_the_language_model(tmp_path: Path):
    """画像 1 枚のために、使っている最中の LLM を降ろさせない。

    broker は VRAM が空いていなければ host（システムRAM）を割り当てるので、
    場所を空けてもらう必要が無くなった（design-ai-resource-broker.md §0）。
    以前は生成の前に毎回 ControlDeck へ AI ターンの終了を宣言していた。
    """
    assert not hasattr(JobManager, "_release_host_ai")
    assert "ai_gateway" not in inspect.signature(JobManager.__init__).parameters


def test_admission_failure_names_the_broker_reason(tmp_path: Path):
    failure = JobManager._admission_failure("insufficient_vram")

    assert failure.code == "resource_unavailable"
    assert "insufficient_vram" in failure.message


# ── 準備をサーバ側に置く ────────────────────────────────────────────────
#
# 演出と検証は画面が順番に呼び、途中結果はそのページだけが持っていた。VLM と
# LLM を 1 回ずつ使った後にタブを閉じると、それが失われる。Host の「処理中」
# 警告はその事実を言っていた。job の記録はブラウザより長く生きるので、同じ
# 手順を phase として持たせる。

def test_direction_and_validation_run_inside_the_job(tmp_path: Path):
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)

    seen: dict[str, object] = {}

    async def direct(job, spec, mode):
        seen["mode"] = mode
        return {"creative_spec": {**spec, "domain": "anime"}, "plan": None}

    async def validate(job, request, spec, plan):
        seen["spec"] = spec
        return request.model_copy(update={"intent": f"{request.intent}／整えた"})

    manager.creative_director = direct
    manager.creative_validate = validate
    job = store.create_job(JobRequest(
        operation="image.generate",
        intent="青い目のライオン",
        constraints={"creative_spec": {"domain": "auto"}, "director_mode": "refine"},
    ))

    prepared = asyncio.run(manager._prepare_creative(job, None))

    assert seen["mode"] == "refine"
    assert seen["spec"]["domain"] == "anime", "演出の結果が検証へ渡っていない"
    # 書き換えた要求は保存される。保存しないと、ブラウザを閉じた時点で消える。
    assert prepared.request.intent.endswith("／整えた")
    assert store.get_job(job.id).request.intent.endswith("／整えた")


def test_a_request_without_a_creative_spec_is_left_alone(tmp_path: Path):
    """画面が既に用意して送ってくる経路（構図・差分）はそのまま通す。"""
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    manager.creative_validate = None
    job = store.create_job(JobRequest(operation="image.generate", intent="そのまま"))

    assert asyncio.run(manager._prepare_creative(job, None)).request.intent == "そのまま"


def test_a_failed_direction_does_not_stop_the_job(tmp_path: Path):
    """演出が立たなくても生成は続ける。飾りのために本体を落とさない。"""
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)

    async def boom(job, spec, mode):
        raise RuntimeError("director unavailable")

    async def validate(job, request, spec, plan):
        return request

    manager.creative_director = boom
    manager.creative_validate = validate
    job = store.create_job(JobRequest(
        operation="image.generate", intent="続ける",
        constraints={"creative_spec": {"domain": "auto"}, "director_mode": "refine"},
    ))

    assert asyncio.run(manager._prepare_creative(job, None)).request.intent == "続ける"


def installed_custom_model(root: Path, model_id: str, revision: str) -> tuple[dict, dict]:
    """自作モデルが 1 つ導入済みで、実測済みという状態を作る。

    registry は snapshot の中身まで見る（重みは blob への symlink で、名前が
    digest と一致すること）。そこを省いて「導入済み」と言い張ると、routing が
    実際に見ているものとは別のものを試すことになる。
    """
    repo = root / "hub" / ("models--" + model_id.replace("/", "--"))
    weight = b"weights"
    digest = hashlib.sha256(weight).hexdigest()
    (repo / "blobs").mkdir(parents=True)
    (repo / "blobs" / digest).write_bytes(weight)
    snapshot = repo / "snapshots" / revision
    snapshot.mkdir(parents=True)
    (repo / "blobs" / ("f" * 64)).write_text("{}", encoding="utf-8")
    (snapshot / "model.safetensors").symlink_to(repo / "blobs" / digest)
    (snapshot / "model_index.json").symlink_to(repo / "blobs" / ("f" * 64))
    registry = {
        "model_id": model_id,
        "family": "custom",
        "version": "1",
        "revision": revision,
        "weights_hash": "sha256:" + "e" * 64,
        "license": "Apache-2.0",
        "runtime_adapter": "diffusers.sdxl",
        "capabilities": ["image.text_to_image"],
        "hardware_backends": ["rocm", "cuda"],
        "state": "available",
        "measurement_confidence": "measured",
        "policy_rank": {"auto": 1},
        "required_files": ["model_index.json"],
        "weights": [
            {"path": "model.safetensors", "size_bytes": len(weight), "sha256": digest}
        ],
        "measurements": {
            "resident_vram_bytes": 0,
            "execution_peak_vram_bytes": 1024,
            "cold_load_peak_vram_bytes": 1024,
            "headroom_vram_bytes": 1024,
            "measured_runtime_sec": 1.0,
        },
    }
    catalog = {
        "model_id": model_id,
        "display_name": model_id,
        "domains": ["general"],
        "media_types": ["image"],
        "description": "利用者が追加したモデル。",
        "approx_download_bytes": len(weight),
        "source": {"kind": "huggingface", "repo_id": model_id, "revision": revision},
        "ownership": "managed",
        "supports_lora": False,
        "max_references": 0,
        "reference_roles": [],
        "supports_reference_strength": False,
        "recommended_profiles": [],
        "gated": False,
        "license_notice": "テスト用の記載。",
    }
    return registry, catalog


def test_routing_offers_the_model_the_picker_offers(tmp_path: Path):
    """自作モデルは shipped manifest に居ない。routing がそれを知らないと、
    選べる状態にしてあるのに「使えるモデルがありません」で落ちる（実測）。"""
    store = Store(tmp_path / "data")
    store.initialize()
    model_store = tmp_path / "models"
    registry, catalog = installed_custom_model(model_store, "owner/model", "d" * 40)
    asked: dict[str, int] = {"calls": 0}

    def manifests():
        asked["calls"] += 1
        # 追加分と、この機械で測った値。読む側は 1 か所で受け取る。
        return [registry], [catalog], {}

    manager = JobManager(
        store,
        model_manifest=Path(__file__).parents[1] / "worker_packs/image/models.json",
        model_catalog_manifest=Path(__file__).parents[1] / "worker_packs/image/catalog.json",
        hf_home=tmp_path / "hf",
        model_store_root=model_store,
        extra_manifests=manifests,
    )
    job = store.create_job(JobRequest(operation="image.generate", intent="test"))

    selected = manager._select_real_model(job)

    assert asked["calls"] == 1, "routing が自作モデルの一覧を読んでいない"
    assert selected.model_id == "owner/model"


def test_routing_without_the_extra_models_finds_nothing(tmp_path: Path):
    """一覧を読まなければ「使えるモデルがありません」に戻る、を固定する。

    上のテストだけだと、routing が extras を読まずに別の理由で通っても
    気づけない。読まない側の結果を並べて初めて、読んでいることの証拠になる。
    """
    store = Store(tmp_path / "data")
    store.initialize()
    model_store = tmp_path / "models"
    installed_custom_model(model_store, "owner/model", "d" * 40)

    manager = JobManager(
        store,
        model_manifest=Path(__file__).parents[1] / "worker_packs/image/models.json",
        model_catalog_manifest=Path(__file__).parents[1] / "worker_packs/image/catalog.json",
        hf_home=tmp_path / "hf",
        model_store_root=model_store,
        extra_manifests=lambda: ([], [], {}),
    )
    job = store.create_job(JobRequest(operation="image.generate", intent="test"))

    with pytest.raises(WorkerFailure) as failure:
        manager._select_real_model(job)

    assert failure.value.code == "capability_unavailable"


def test_texture_admission_uses_separate_measured_profile(tmp_path: Path):
    from mediaforge.models.registry import ModelRegistry
    root = Path(__file__).parents[1]
    model = next(m for m in ModelRegistry.load(root / "worker_packs/image/models.json").all()
                 if m.model_id == "black-forest-labs/FLUX.2-klein-4B")
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    ordinary = store.create_job(JobRequest(operation="image.generate", intent="ordinary"))
    baseline = manager._resource_request(ordinary, host_execution(), model, 1.0)
    texture = store.create_job(JobRequest(operation="image.edit", intent="texture",
        inputs=[{"asset_id": "asset_" + "a" * 32}], output={"format": "png", "count": 3},
        constraints={"scene_texture": {"scene_id": "scene_" + "b" * 32,
            "source_revision_id": "revision_" + "c" * 32, "object_name": "Mesh_0",
            "material_slot": 0, "channel": "base_color", "uv_map": "UVMap"}}))
    request = manager._resource_request(texture, host_execution(), model, 1.0)
    assert request["vram"]["execution_peak_bytes"] == model.texture_edit["execution_peak_vram_bytes"]
    assert request["vram"]["cold_load_peak_bytes"] >= request["vram"]["execution_peak_bytes"]
    assert request["vram"]["headroom_bytes"] == baseline["vram"]["headroom_bytes"]
    assert request["estimated_runtime_sec"] == model.texture_edit["measured_runtime_sec"]
    assert baseline["vram"]["execution_peak_bytes"] == model.execution_peak_vram_bytes
    assert baseline["estimated_runtime_sec"] == model.measured_runtime_sec


def test_reference_edit_reserves_its_measured_peak_and_keeps_small_canvas(tmp_path: Path):
    from mediaforge.models.registry import ModelRegistry
    root = Path(__file__).parents[1]
    model = next(m for m in ModelRegistry.load(root / "worker_packs/image/models.json").all()
                 if m.model_id == "black-forest-labs/FLUX.2-klein-4B")
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    job = store.create_job(JobRequest(operation="image.edit", intent="right view",
        inputs=[{"asset_id": "asset_" + "a" * 32}],
        constraints={"width": 512, "height": 384, "edit_mode": "reference", "strict_edit": False}))
    requested = manager._resource_request(job, host_execution(), model, 1)
    assert requested["vram"]["execution_peak_bytes"] == model.reference_edit["execution_peak_vram_bytes"]
    assert requested["vram"]["cold_load_peak_bytes"] >= requested["vram"]["execution_peak_bytes"]
    assert requested["estimated_runtime_sec"] == model.reference_edit["measured_runtime_sec"]
    resolved = manager._resolved_request(job, model)["constraints"]
    assert (resolved["width"], resolved["height"]) == (512, 384)
    # Missing profile must not manufacture measured admission for another model.
    legacy = replace(model, reference_edit=None)
    assert manager._reference_edit_profile(job, legacy) is None


@pytest.mark.parametrize("operation, mode, strict, count", [
    ("image.generate", "reference", False, 0),
    ("image.edit", "masked_edit", True, 1),
    ("image.edit", "outpaint", False, 1),
    ("image.edit", "multi_reference", False, 2),
])
def test_reference_profile_does_not_change_other_workloads(tmp_path, operation, mode, strict, count):
    model = replace(measured_model(), reference_edit={"execution_peak_vram_bytes": 4000,
        "worker_vram_budget_bytes": 3000, "measured_runtime_sec": 30, "measured_count": 1})
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store)
    job = store.create_job(JobRequest(operation=operation, intent="test",
        inputs=[{"asset_id": "asset_" + str(i) * 32} for i in range(count)],
        constraints={"edit_mode": mode, "strict_edit": strict}))
    request = manager._resource_request(job, host_execution(), model, 1)
    assert request["vram"]["execution_peak_bytes"] == model.execution_peak_vram_bytes
    assert request["estimated_runtime_sec"] == model.measured_runtime_sec


def test_small_generation_lease_cannot_carry_into_reference_edit(tmp_path):
    manager, host = _warm_manager(tmp_path)
    model = replace(measured_model(), reference_edit={"execution_peak_vram_bytes": 12 * 1024**3,
        "worker_vram_budget_bytes": 10 * 1024**3, "measured_runtime_sec": 30, "measured_count": 1})
    job = manager.store.create_job(JobRequest(operation="image.edit", intent="reference",
        inputs=[{"asset_id": "asset_" + "a" * 32}]))
    manager._carried_lease = _granted("small-lease")
    manager._carried_model = model.model_id
    target = host_execution()
    assert not asyncio.run(manager._adopt_carried_lease(target, model, job=job))
    assert target.lease_id is None
    assert host.lease_actions == [("small-lease", "release")]
    assert manager._warm_worker is None
    request = manager._resource_request(job, target, model, 1)
    assert request["vram"]["minimum_bytes"] == 12 * 1024**3 + model.headroom_vram_bytes


def experimental_manager(tmp_path: Path):
    """評価前（experimental・未計測）で導入済みの自作モデルを持つ JobManager。"""
    store = Store(tmp_path / "data")
    store.initialize()
    model_store = tmp_path / "models"
    registry, catalog = installed_custom_model(model_store, "owner/model", "d" * 40)
    registry["state"] = "experimental"
    registry["measurement_confidence"] = "low"
    registry.pop("measurements")
    manager = JobManager(
        store,
        model_manifest=Path(__file__).parents[1] / "worker_packs/image/models.json",
        model_catalog_manifest=Path(__file__).parents[1] / "worker_packs/image/catalog.json",
        hf_home=tmp_path / "hf",
        model_store_root=model_store,
        extra_manifests=lambda: ([registry], [catalog], {}),
    )
    return store, manager


def test_an_unevaluated_import_is_used_when_named(tmp_path: Path):
    """評価に合格しなくても、名指しされたら断らない（安全側の見積もりで走る）。"""
    store, manager = experimental_manager(tmp_path)
    job = store.create_job(JobRequest(
        operation="image.generate", intent="test", model_policy="manual", model_id="owner/model"))

    selected = manager._select_real_model(job)

    assert selected.model_id == "owner/model"
    assert selected.device_mode == "cpu_offload"
    assert selected.measurement_confidence == "low"
    assert manager._route_summary(job.id)["unevaluated"] is True


def test_an_unevaluated_import_is_used_by_auto_when_nothing_else_is_evaluated(tmp_path: Path):
    store, manager = experimental_manager(tmp_path)
    job = store.create_job(JobRequest(operation="image.generate", intent="test"))

    selected = manager._select_real_model(job)

    assert selected.model_id == "owner/model"
    assert manager._route_summary(job.id)["unevaluated"] is True
