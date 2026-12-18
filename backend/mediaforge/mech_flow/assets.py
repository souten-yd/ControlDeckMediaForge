"""この流れが作る生成物を asset として登録する（provenance と lineage つき）。

登録の出口は store.register_asset の 1 つ（sprite_outputs.publish と同じ）。親の asset（parents）が lineage で、
provenance にも同じ親と、親の sha256（reference_asset_hashes）を残す。段ごとに store の job を 1 つ作って asset を結ぶ。
"""

from __future__ import annotations

import hashlib
import shutil
import uuid
from pathlib import Path
from typing import Any

from .. import __version__
from ..domain import Asset, AssetInput, ErrorDetail, JobRequest, JobStatus, Provenance
from ..paths import contained
from ..store import Store, utc_now
from ..validators import validate_png
from . import media

SUFFIX = {"image/png": "png", "video/mp4": "mp4", "video/webm": "webm", "application/zip": "zip"}


class StageRecorder:
    """1 つの段の生成物を登録する。`with` を抜けると job を成功（例外なら失敗）で閉じる。"""

    def __init__(self, store: Store, flow_id: str, stage: str, intent: str, parents: list[str]) -> None:
        self.store = store
        self.flow_id = flow_id
        self.stage = stage
        self.parents = parents
        operation = "asset.pack" if parents else "media.inspect"
        inputs = [AssetInput(asset_id=a) for a in parents[:32]]
        request = JobRequest(operation=operation, intent=intent[:8000], inputs=inputs,
                             constraints={"mech_flow": flow_id, "mech_flow_stage": stage})
        self.job = store.create_job(request, initial_status=JobStatus.RUNNING, initial_phase=f"mech-flow-{stage}")
        self.root = contained(store.work_dir, store.work_dir / f"{self.job.id}-mech-flow")
        self.asset_ids: list[str] = []

    def __enter__(self) -> "StageRecorder":
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc is None:
                self.store.update_job(self.job.id, status=JobStatus.SUCCEEDED, progress=1, asset_ids=self.asset_ids)
            else:
                self.store.update_job(self.job.id, status=JobStatus.FAILED, error=ErrorDetail(
                    code="mech_flow_stage_failed", message=str(exc)[:300]))
        finally:
            shutil.rmtree(self.root, ignore_errors=True)

    def path(self, name: str) -> Path:
        return contained(self.root, self.root / name)

    def register(self, path: Path, *, mime_type: str, filename: str, operation: str, parameters: dict[str, Any],
                 postprocessing: list[str], intent: str, parents: list[str] | None = None, seed: int = 0) -> Asset:
        path = contained(self.root, path)
        parents = self.parents if parents is None else parents
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        width = height = None
        extra: dict[str, Any] = {}
        validation: list[dict[str, Any]] = []
        if mime_type == "image/png":
            width, height, validation = validate_png(path)
        elif mime_type in {"video/mp4", "video/webm"}:
            info = media.probe_video(path)
            width, height = int(info["width"]), int(info["height"])
            extra = {"duration_sec": float(info["duration_sec"]), "frame_rate": float(info["frame_rate"])}
            validation = [{"validator": "video.probe", "status": "passed", **{k: v for k, v in info.items()}}]
        now = utc_now()
        asset_id = f"asset_{uuid.uuid4().hex}"
        prov_id = f"prov_{uuid.uuid4().hex}"
        asset = Asset(
            id=asset_id, job_id=self.job.id, parent_asset_ids=list(parents), mime_type=mime_type,  # type: ignore[arg-type]
            width=width, height=height, size_bytes=len(data), sha256=digest, suggested_filename=filename,
            provenance_id=prov_id, created_at=now, **extra)
        provenance = Provenance(
            id=prov_id, asset_id=asset_id, parent_asset_ids=list(parents), operation=operation, intent=intent[:8000],
            model_id="media-forge/mech-flow", model_version=__version__, weights_hash="sha256:" + "0" * 64,
            license="derived-from-parent-assets" if parents else "generated-by-media-forge",
            runtime_adapter="deterministic.mech-flow", runtime_version="1",
            tool_versions={"media-forge": __version__, "mech-flow": "1"}, seed=seed,
            parameters={"mech_flow": self.flow_id, "stage": self.stage, **parameters},
            reference_asset_hashes={a: self.store.get_asset(a).sha256 for a in parents},
            postprocessing=postprocessing, validation=validation, warnings=[], output_sha256=digest, created_at=now)
        self.store.register_asset(asset, provenance, path)
        self.asset_ids.append(asset_id)
        return asset
