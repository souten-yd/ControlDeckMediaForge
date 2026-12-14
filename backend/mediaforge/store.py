from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .asset_pipeline import AssetPipeline
from .composer import CreativeCompositionRecord
from .creative_batches import CreativeBatchRecord
from .blender_publication import PublicationIdentity, PublicationJournal
from .blender_operation import (
    TERMINAL_BLENDER_RUNTIME_OPERATION_STATES,
    BlenderRuntimeOperation,
    BlenderRuntimeOperationAction,
    BlenderRuntimeOperationState,
)
from .blender_session_record import (
    ACTIVE_BLENDER_SESSION_STATES,
    BlenderSessionState,
    BlenderWebSession,
)
from .domain import Asset, ErrorDetail, Job, JobRequest, JobStatus, Provenance, StoredJobRequest
from .models.operations import (
    TERMINAL_MODEL_OPERATION_STATES,
    ModelOperation,
    ModelOperationAction,
    ModelOperationState,
)
from .material_binding import SceneTextureRequest
from .paths import contained
from .profiles import Profile, ProfileInput, ReferenceCollection, ReferenceCollectionInput
from .scenes import (
    SceneDocument,
    SceneError,
    SceneRevision,
    SceneWorkingCopy,
    validate_scene_owner,
)
from .scene_recipes import SceneTaskRecord


logger = logging.getLogger("uvicorn.error")


_OLD_WORKER_TAIL = "\n--- worker stderr (tail) ---\n"
_EXIT_STATUS = r"worker (?:exited with code [0-9]{1,3}|was killed by SIG[A-Z0-9]{1,9}|exit status unknown)"
_OLD_EXIT = re.compile(rf"(?:the worker exited before it answered \()?({_EXIT_STATUS})\)?")
_SAFE_WORKER_ERROR = re.compile(
    rf"(?:the image worker (?:did not reply|stopped before reporting a result) \({_EXIT_STATUS}\)"
    r"|image worker returned an invalid response"
    rf"|image worker failed; try again or review the model and runtime setup(?: \({_EXIT_STATUS}\))?)"
)


_WORKER_JOB_OPERATIONS = {"image.generate", "image.edit", "video.generate"}
# Legacy rows did not record whether a code/message came from the application or
# its worker. Keep known application classifications, but don't reuse legacy text
# from an image/video job unless it is a fixed, already-safe diagnostic.
_LEGACY_APP_ERROR_CODES = frozenset("""
alpha_missing alpha_unexpected artifact_integrity_failed artifact_too_large asset_not_found canvas_mismatch capability_unavailable
creative_evaluation_unavailable creative_validation_failed host_context_lost
host_lease_required host_resource_release_failed host_unreachable host_request_rejected
internal_error invalid_constraint invalid_dimensions invalid_edit_mask invalid_guidance_scale
invalid_host_response invalid_loras invalid_model_policy invalid_reference_count invalid_reference_set invalid_steps
job_record_unreadable lora_base_unavailable lora_family_unknown lora_incompatible
lora_no_base_yet lora_not_installed m5_validation_failed manual_model_required model_not_installed
model_registry_invalid model_unavailable outpaint_invariant_failed resource_limit
resource_unavailable semantic_review_exhausted service_restarted service_stopped
strict_edit_invariant_failed unsupported_output_format unsupported_profile unsupported_reference
worker_not_installed worker_output_too_large worker_timeout
""".split())
_LEGACY_RESOURCE_OOM = "the image worker did not have enough memory; wait for shared GPU memory or reduce the workload"


def _public_stored_error(error: ErrorDetail | None, operation: str, *, schema: int | None = None) -> ErrorDetail | None:
    if error is None:
        return None
    if error.code == "artifact_integrity_failed":
        return error.model_copy(update={"message": "worker output files could not be validated"})
    if operation not in _WORKER_JOB_OPERATIONS and _OLD_WORKER_TAIL not in error.message:
        return error
    if schema == 1 and _OLD_WORKER_TAIL not in error.message:
        return error  # The current application, not a raw worker response, committed this diagnostic.
    if error.code == "resource_oom":
        return ErrorDetail(code="resource_oom", message=_LEGACY_RESOURCE_OOM)
    if error.code in _LEGACY_APP_ERROR_CODES:
        # Preserve class (for example Host admission, restart, invalid dimensions), not ambiguous old prose.
        return ErrorDetail(code=error.code, message="job did not complete; see its failure code")
    if error.code in {"worker_error", "worker_crash"}:
        if _SAFE_WORKER_ERROR.fullmatch(error.message):
            return error
        before = error.message.split(_OLD_WORKER_TAIL, 1)[0]
        match = _OLD_EXIT.fullmatch(before)
        status = match.group(1) if match else "worker exit status unknown"
        return ErrorDetail(code=error.code, message=f"the image worker stopped before reporting a result ({status})")
    # The old worker could supply arbitrary code strings as well as arbitrary text.
    return ErrorDetail(code="worker_error", message="image worker failed; try again or review the model and runtime setup")


class AssetInUse(RuntimeError):
    """Another immutable asset or scene revision still references this asset."""

    def __init__(self, asset_id: str, child_id: str):
        super().__init__(f"{asset_id} is referenced by {child_id}")
        self.asset_id = asset_id
        self.child_id = child_id
        self.code = "asset_in_use"


class UnreadableJobRecord(RuntimeError):
    """現在の契約で厳格に読めない job 行を実行しようとした。"""

    def __init__(self, job_id: str):
        super().__init__(f"job {job_id} is not readable by the current contract")
        self.job_id = job_id


_ModelT = TypeVar("_ModelT", bound=BaseModel)


def readable_rows(
    rows: Iterable[sqlite3.Row], model: type[_ModelT], column: str, *, kind: str
) -> list[_ModelT]:
    """行単位で読めるものだけ返す。1 行の不整合で一覧全体を落とさない。

    保存済み記録の読み出しは常に fail-soft にする。厳格な境界検査は書き込み側
    （API ingress）の責務であり、読み出しで再検証すると、契約を加法的に広げた
    版が書いた行を古い版が読めなくなる。
    """
    values: list[_ModelT] = []
    unreadable = 0
    for row in rows:
        try:
            values.append(model.model_validate_json(row[column]))
        except ValidationError:
            unreadable += 1
    if unreadable:
        logger.warning(
            "skipped %d unreadable %s record(s); the collection is still served", unreadable, kind
        )
    return values


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir.resolve()
        self.db_path = self.data_dir / "media-forge.sqlite3"
        self.asset_dir = self.data_dir / "assets"
        self.work_dir = self.data_dir / "work"
        self.thumbnail_dir = self.data_dir / "thumbnails"
        self._lock = threading.RLock()
        self._listeners: list[Callable[[Job], None]] = []
        self._model_operation_listeners: list[Callable[[ModelOperation], None]] = []
        self._session_listeners: list[Callable[[str], None]] = []

    def observe(self, listener: Callable[[Job], None]) -> None:
        """Register a job-change listener. Listener failures never reach callers."""
        self._listeners.append(listener)

    def _notify(self, job: Job) -> Job:
        for listener in list(self._listeners):
            try:
                listener(job)
            except Exception:  # noqa: BLE001 - observation must not break job execution
                continue
        return job

    def observe_model_operations(self, listener: Callable[[ModelOperation], None]) -> None:
        self._model_operation_listeners.append(listener)

    def observe_session(self, listener: Callable[[str], None]) -> None:
        """Register a session-part invalidation listener.

        状態の正はサーバ側の session snapshot に置く。変わった部分の名前だけを
        通知し、workspace は必要な部分だけ読み直す。
        """
        self._session_listeners.append(listener)

    def _notify_session(self, part: str) -> None:
        for listener in list(self._session_listeners):
            try:
                listener(part)
            except Exception:  # noqa: BLE001 - observation must not break the mutation
                continue

    def _notify_model_operation(self, operation: ModelOperation) -> ModelOperation:
        for listener in list(self._model_operation_listeners):
            try:
                listener(operation)
            except Exception:  # noqa: BLE001 - observation must not break installation
                continue
        return operation

    def initialize(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.asset_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.thumbnail_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    phase TEXT,
                    progress REAL NOT NULL,
                    request_json TEXT NOT NULL,
                    asset_ids_json TEXT NOT NULL,
                    error_json TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    host_managed INTEGER NOT NULL DEFAULT 0,
                    profile_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assets (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    metadata_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    storage_name TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS library_trash (
                    asset_id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
                    removed_at TEXT NOT NULL,
                    purged_at TEXT,
                    cleanup_pending INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
                CREATE TABLE IF NOT EXISTS owned_job_terminals (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    host_job_id TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL,
                    terminal_json TEXT,
                    sent INTEGER NOT NULL DEFAULT 0,
                    receipt_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_owned_job_terminals_owner ON owned_job_terminals(owner);
                CREATE INDEX IF NOT EXISTS idx_assets_created ON assets(created_at DESC);
                CREATE TABLE IF NOT EXISTS reference_collections (
                    id TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    subject TEXT PRIMARY KEY,
                    values_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS model_operations (
                    id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    state TEXT NOT NULL,
                    bytes_total INTEGER NOT NULL,
                    bytes_done INTEGER NOT NULL,
                    error_code TEXT,
                    error_message TEXT,
                    host_job_id TEXT,
                    result_json TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_model_operations_created
                    ON model_operations(created_at DESC);
                CREATE TABLE IF NOT EXISTS blender_runtime_operations (
                    id TEXT PRIMARY KEY,
                    runtime_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    action TEXT NOT NULL,
                    state TEXT NOT NULL,
                    bytes_total INTEGER NOT NULL,
                    bytes_done INTEGER NOT NULL,
                    error_code TEXT,
                    error_message TEXT,
                    result_json TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_blender_runtime_operations_created
                    ON blender_runtime_operations(created_at DESC);
                CREATE TABLE IF NOT EXISTS blender_web_sessions (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    scene_id TEXT NOT NULL REFERENCES scene_documents(id),
                    runtime_id TEXT,
                    state TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_blender_web_sessions_owner_updated
                    ON blender_web_sessions(owner, updated_at DESC);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_blender_web_sessions_one_active
                    ON blender_web_sessions((1))
                    WHERE state IN ('queued', 'preparing', 'starting', 'ready', 'saving', 'stopping');
                CREATE TABLE IF NOT EXISTS creative_batches (
                    id TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_creative_batches_created
                    ON creative_batches(created_at DESC);
                CREATE TABLE IF NOT EXISTS creative_compositions (
                    id TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_creative_compositions_created
                    ON creative_compositions(created_at DESC);
                CREATE TABLE IF NOT EXISTS scene_documents (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    current_revision_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scene_documents_owner_updated
                    ON scene_documents(owner, updated_at DESC);
                CREATE TABLE IF NOT EXISTS scene_revisions (
                    id TEXT PRIMARY KEY,
                    scene_id TEXT NOT NULL REFERENCES scene_documents(id),
                    sequence INTEGER NOT NULL,
                    source_asset_id TEXT NOT NULL REFERENCES assets(id),
                    preview_asset_id TEXT NOT NULL REFERENCES assets(id),
                    runtime_id TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(scene_id, sequence)
                );
                CREATE INDEX IF NOT EXISTS idx_scene_revisions_scene_sequence
                    ON scene_revisions(scene_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_scene_revisions_runtime
                    ON scene_revisions(runtime_id);
                CREATE TABLE IF NOT EXISTS scene_revision_dependencies (
                    revision_id TEXT NOT NULL REFERENCES scene_revisions(id),
                    asset_id TEXT NOT NULL REFERENCES assets(id),
                    role TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    PRIMARY KEY(revision_id, role, asset_id)
                );
                CREATE INDEX IF NOT EXISTS idx_scene_revision_dependencies_asset
                    ON scene_revision_dependencies(asset_id);
                CREATE TABLE IF NOT EXISTS scene_working_copies (
                    id TEXT PRIMARY KEY,
                    scene_id TEXT NOT NULL REFERENCES scene_documents(id),
                    owner TEXT NOT NULL,
                    base_revision_id TEXT NOT NULL REFERENCES scene_revisions(id),
                    runtime_id TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_scene_working_copies_active_scene
                    ON scene_working_copies(scene_id) WHERE state = 'active';
                CREATE INDEX IF NOT EXISTS idx_scene_working_copies_owner_updated
                    ON scene_working_copies(owner, updated_at DESC);
                CREATE TABLE IF NOT EXISTS asset_pipelines (
                    id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_asset_pipelines_owner_updated
                    ON asset_pipelines(owner, updated_at DESC);
                CREATE TABLE IF NOT EXISTS scene_recipe_tasks (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    operation TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    host_job_id TEXT NOT NULL,
                    runtime_id TEXT NOT NULL,
                    runtime_version TEXT NOT NULL,
                    base_revision_id TEXT,
                    input_sha256 TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    result_json TEXT,
                    host_terminal_json TEXT,
                    host_terminal_sent INTEGER NOT NULL DEFAULT 0,
                    retry_of TEXT REFERENCES scene_recipe_tasks(job_id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scene_recipe_tasks_owner_updated
                    ON scene_recipe_tasks(owner, updated_at DESC);
                """
            )
            columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(jobs)")}
            if "host_managed" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN host_managed INTEGER NOT NULL DEFAULT 0")
            if "profile_snapshot_json" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN profile_snapshot_json TEXT NOT NULL DEFAULT '{}'")
            if "cleared_at" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN cleared_at TEXT")
            scene_task_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(scene_recipe_tasks)")
            }
            for name, declaration in (
                ("operation", "TEXT NOT NULL DEFAULT 'scene.create'"),
                ("runtime_id", "TEXT NOT NULL DEFAULT 'unknown'"),
                ("runtime_version", "TEXT NOT NULL DEFAULT '0.0'"),
                ("base_revision_id", "TEXT"),
                ("idempotency_key", "TEXT NOT NULL DEFAULT '" + "0" * 64 + "'"),
                ("host_terminal_json", "TEXT"),
                ("host_terminal_sent", "INTEGER NOT NULL DEFAULT 0"),
                ("host_terminal_reconciliation_json", "TEXT"),
            ):
                if name not in scene_task_columns:
                    connection.execute(
                        f"ALTER TABLE scene_recipe_tasks ADD COLUMN {name} {declaration}"
                    )
            model_operation_columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(model_operations)")
            }
            if "host_job_id" not in model_operation_columns:
                connection.execute("ALTER TABLE model_operations ADD COLUMN host_job_id TEXT")
            if "result_json" not in model_operation_columns:
                connection.execute("ALTER TABLE model_operations ADD COLUMN result_json TEXT")
            blender_columns = {
                str(row["name"]) for row in connection.execute(
                    "PRAGMA table_info(blender_runtime_operations)")
            }
            for name, declaration in (
                ("host_owner", "TEXT"), ("host_job_id", "TEXT"),
                ("host_terminal_json", "TEXT"),
                ("host_terminal_sent", "INTEGER NOT NULL DEFAULT 0"),
                ("host_terminal_reconciliation_json", "TEXT"),
                ("publication_json", "TEXT"),
            ):
                if name not in blender_columns:
                    connection.execute(
                        f"ALTER TABLE blender_runtime_operations ADD COLUMN {name} {declaration}")
            connection.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS idx_blender_operation_host_job
                   ON blender_runtime_operations(host_job_id) WHERE host_job_id IS NOT NULL""")
            connection.execute(
                """UPDATE jobs SET status = ?, phase = NULL,
                   error_json = ?, updated_at = ? WHERE status = ?""",
                (
                    JobStatus.FAILED,
                    json.dumps({"code": "service_restarted", "message": "Service restarted while the worker was running"}),
                    utc_now(),
                    JobStatus.RUNNING,
                ),
            )
            connection.execute(
                """UPDATE scene_recipe_tasks SET stage = 'service_restarted', updated_at = ?
                   WHERE job_id IN (
                       SELECT id FROM jobs WHERE status = ?
                       AND json_extract(error_json, '$.code') = 'service_restarted'
                   )
                   AND stage IN ('queued', 'validate_recipe', 'blender_recipe', 'blender_bake', 'publish_bake', 'vision_review', 'scene_refinement', 'publish_refinement', 'publish_revision', 'publish_observation', 'publish_review')""",
                (utc_now(), JobStatus.FAILED),
            )
            blender_terminal = tuple(
                state.value for state in TERMINAL_BLENDER_RUNTIME_OPERATION_STATES
            )
            for row in connection.execute(
                "SELECT id, publication_json FROM blender_runtime_operations WHERE publication_json IS NOT NULL"
            ).fetchall():
                publication = PublicationJournal.model_validate_json(row["publication_json"])
                if publication.phase not in {"committed", "rolled_back"}:
                    publication.phase = "recovery_required"
                    connection.execute(
                        """UPDATE blender_runtime_operations SET publication_json = ?, state = 'failed',
                           error_code = 'blender_publication_recovery_required',
                           error_message = 'Interrupted runtime publication requires identity verification',
                           updated_at = ? WHERE id = ?""",
                        (publication.model_dump_json(), utc_now(), row["id"]),
                    )
            connection.execute(
                f"""UPDATE blender_runtime_operations SET state = ?, error_code = NULL,
                    error_message = NULL, updated_at = ?
                    WHERE host_owner IS NULL AND cancel_requested = 0
                    AND state NOT IN ({','.join('?' * len(blender_terminal))})""",
                (BlenderRuntimeOperationState.QUEUED, utc_now(), *blender_terminal),
            )
            connection.execute(
                f"""UPDATE blender_runtime_operations SET state = ?, updated_at = ?
                    WHERE cancel_requested = 1 AND COALESCE(error_code, '') != 'host_context_lost'
                    AND state NOT IN ({','.join('?' * len(blender_terminal))})""",
                (BlenderRuntimeOperationState.CANCELED, utc_now(), *blender_terminal),
            )
            connection.execute(
                f"""UPDATE blender_runtime_operations SET state = 'failed',
                    error_code = 'host_context_lost',
                    error_message = 'Service restarted without the Host setup credential',
                    updated_at = ? WHERE host_owner IS NOT NULL
                    AND state NOT IN ({','.join('?' * len(blender_terminal))})""",
                (utc_now(), *blender_terminal),
            )
            for row in connection.execute(
                """SELECT * FROM blender_runtime_operations WHERE host_job_id IS NOT NULL
                   AND host_terminal_json IS NULL AND state IN ('ready', 'failed', 'canceled')"""
            ).fetchall():
                self._journal_blender_terminal(connection, row)
            connection.execute(
                """UPDATE model_operations SET state = ?, error_code = ?,
                   error_message = ?, updated_at = ?
                   WHERE action = ? AND cancel_requested = 0
                   AND state NOT IN (?, ?, ?)""",
                (
                    ModelOperationState.FAILED,
                    "host_context_lost",
                    "Service restarted after the short-lived ControlDeck evaluation credential was lost",
                    utc_now(),
                    ModelOperationAction.EVALUATE,
                    ModelOperationState.READY,
                    ModelOperationState.FAILED,
                    ModelOperationState.CANCELED,
                ),
            )
            connection.execute(
                """UPDATE model_operations SET state = ?, updated_at = ?
                   WHERE action = ? AND cancel_requested = 1
                   AND state NOT IN (?, ?, ?)""",
                (
                    ModelOperationState.CANCELED,
                    utc_now(),
                    ModelOperationAction.EVALUATE,
                    ModelOperationState.READY,
                    ModelOperationState.FAILED,
                    ModelOperationState.CANCELED,
                ),
            )
            connection.execute(
                """UPDATE model_operations SET state = ?, error_code = NULL,
                   error_message = NULL, updated_at = ?
                   WHERE action != ? AND state NOT IN (?, ?, ?) AND cancel_requested = 0""",
                (
                    ModelOperationState.QUEUED,
                    utc_now(),
                    ModelOperationAction.EVALUATE,
                    ModelOperationState.READY,
                    ModelOperationState.FAILED,
                    ModelOperationState.CANCELED,
                ),
            )
            connection.execute(
                """UPDATE model_operations SET state = ?, updated_at = ?
                   WHERE action != ? AND state NOT IN (?, ?, ?) AND cancel_requested = 1""",
                (
                    ModelOperationState.CANCELED,
                    utc_now(),
                    ModelOperationAction.EVALUATE,
                    ModelOperationState.READY,
                    ModelOperationState.FAILED,
                    ModelOperationState.CANCELED,
                ),
            )
            connection.execute(
                """UPDATE jobs SET status = ?, phase = NULL,
                   error_json = ?, updated_at = ?
                   WHERE status = ? AND host_managed = 1""",
                (
                    JobStatus.FAILED,
                    json.dumps({
                        "code": "host_context_lost",
                        "message": "Service restarted after the short-lived ControlDeck job credential was lost",
                    }),
                    utc_now(),
                    JobStatus.QUEUED,
                ),
            )
            connection.execute(
                """UPDATE scene_recipe_tasks SET stage = 'host_context_lost', updated_at = ?
                   WHERE job_id IN (
                       SELECT id FROM jobs WHERE status = ?
                       AND json_extract(error_json, '$.code') = 'host_context_lost'
                   ) AND stage = 'queued'""",
                (utc_now(), JobStatus.FAILED),
            )
            # Recovery must retain a terminal outbox even if the process died
            # before queueing one, for both running and queued Host jobs.
            connection.execute(
                """UPDATE scene_recipe_tasks SET host_terminal_json = json_object(
                    'status', 'failed', 'error', stage)
                   WHERE host_terminal_json IS NULL AND stage IN ('host_context_lost', 'service_restarted')
                   AND job_id IN (SELECT id FROM jobs WHERE status = ?)""",
                (JobStatus.FAILED,),
            )
        for entry in self.work_dir.iterdir():
            bounded = contained(self.work_dir, entry)
            if bounded.is_dir():
                shutil.rmtree(bounded)
            else:
                bounded.unlink()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def create_job(
        self,
        request: JobRequest,
        *,
        host_managed: bool = False,
        profile_snapshot: dict[str, Any] | None = None,
        initial_status: JobStatus = JobStatus.QUEUED,
        initial_phase: str | None = None,
        owned_host_binding: tuple[str, str] | None = None,
    ) -> Job:
        now = utc_now()
        job_id = f"job_{uuid.uuid4().hex}"
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO jobs
                   (id, status, phase, progress, request_json, asset_ids_json, error_json,
                    cancel_requested, host_managed, profile_snapshot_json, created_at, updated_at)
                   VALUES (?, ?, ?, 0, ?, '[]', NULL, 0, ?, ?, ?, ?)""",
                (
                    job_id,
                    initial_status,
                    initial_phase,
                    request.model_dump_json(),
                    int(host_managed),
                    json.dumps(profile_snapshot or {}, separators=(",", ":")),
                    now,
                    now,
                ),
            )
            if owned_host_binding is not None:
                if not host_managed:
                    raise ValueError("owned Host binding requires a hosted job")
                connection.execute(
                    "INSERT INTO owned_job_terminals(job_id,host_job_id,owner) VALUES (?,?,?)",
                    (job_id, *owned_host_binding),
                )
        return self._notify(self.get_job(job_id))

    def owned_job_terminal(self, job_id: str) -> dict[str, Any] | None:
        """Capture settled local truth, including after loss before outbox creation."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """SELECT t.*, j.status,j.asset_ids_json,j.error_json,
                          CASE WHEN json_valid(j.request_json) THEN json_extract(j.request_json,'$.operation') END AS operation
                   FROM owned_job_terminals t
                   JOIN jobs j ON j.id=t.job_id WHERE t.job_id=?""", (job_id,),
            ).fetchone()
            if row is None or row["status"] not in {"succeeded", "failed", "canceled"}:
                return None
            encoded = row["terminal_json"]
            saved_error = json.loads(row["error_json"]) if row["error_json"] else {}
            code = saved_error.get("code", "worker_error")
            error_schema = saved_error.get("_public_error_schema")
            operation = str(row["operation"] or "")
            if encoded is None:
                payload: dict[str, Any] = {"status": row["status"]}
                if row["status"] == "succeeded":
                    payload["result"] = {"asset_ids": json.loads(row["asset_ids_json"])}
                if row["error_json"]:
                    error = _public_stored_error(ErrorDetail.model_validate(saved_error), operation, schema=error_schema)
                    payload["error"] = error.message[:2000]
            else:
                payload = json.loads(encoded)
                old_message = payload.get("error")
                if isinstance(old_message, str):
                    error = _public_stored_error(ErrorDetail(code=code, message=old_message), operation, schema=error_schema)
                    payload["error"] = error.message[:2000]
            public = json.dumps(payload, sort_keys=True)
            # An outstanding old payload may be sanitized in-place, so ack compares
            # the payload actually forwarded. Do not mutate a sent historical entry.
            if encoded != public and not row["sent"] and row["receipt_json"] is None:
                connection.execute("UPDATE owned_job_terminals SET terminal_json=? WHERE job_id=?", (public, job_id))
            return {"job_id": job_id, "host_job_id": row["host_job_id"], "owner": row["owner"],
                    "payload": payload, "sent": bool(row["sent"]),
                    "receipt": json.loads(row["receipt_json"]) if row["receipt_json"] else None}

    def pending_owned_job_terminals(self, owner: str, after: str = "") -> list[str]:
        with self._connect() as connection:
            return [row[0] for row in connection.execute(
                """SELECT t.job_id FROM owned_job_terminals t JOIN jobs j ON j.id=t.job_id
                   WHERE t.owner=? AND t.sent=0 AND t.receipt_json IS NULL AND t.job_id>?
                   AND j.status IN ('succeeded','failed','canceled') ORDER BY t.job_id LIMIT 50""", (owner, after),
            )]

    def acknowledge_owned_job_terminal(self, job_id: str, payload: dict[str, Any], *,
                                       sent: bool, receipt: dict[str, Any] | None = None) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE owned_job_terminals SET sent=?,receipt_json=?
                   WHERE job_id=? AND terminal_json=? AND sent=0""",
                (int(sent), json.dumps(receipt, sort_keys=True) if receipt is not None else None,
                 job_id, json.dumps(payload, sort_keys=True)),
            )

    def get_job(self, job_id: str) -> Job:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return self._with_wait(self._job(row))

    def set_job_wait(self, job_id: str, wait: dict[str, Any] | None) -> None:
        """順番待ちの中身を覚える（None で消す）。メモリだけに持つ。"""
        waits = self.__dict__.setdefault("_job_waits", {})
        if wait:
            waits[job_id] = dict(wait)
        else:
            waits.pop(job_id, None)

    def _with_wait(self, job: Job) -> Job:
        waits = self.__dict__.get("_job_waits")
        if not waits:
            return job
        wait = waits.get(job.id)
        if wait is None:
            return job
        if job.status not in {JobStatus.QUEUED, JobStatus.RUNNING}:
            waits.pop(job.id, None)
            return job
        return job.model_copy(update={"wait": dict(wait)})

    def executable_job(self, job_id: str) -> Job:
        """実行経路用。現在の契約で読めない行は実行させない。

        表示は degraded で続けられるが、実行は fail-closed にする。
        """
        job = self.get_job(job_id)
        if job.record_state != "ok":
            raise UnreadableJobRecord(job_id)
        return job

    def list_jobs(self, limit: int = 100, *, include_cleared: bool = False) -> list[Job]:
        query = "SELECT * FROM jobs"
        if not include_cleared:
            query += " WHERE cleared_at IS NULL"
        query += " ORDER BY created_at DESC LIMIT ?"
        with self._connect() as connection:
            rows = connection.execute(query, (limit,)).fetchall()
        return [self._with_wait(self._job(row)) for row in rows]

    def clear_finished_jobs(self) -> int:
        """Drop settled runs from the activity list without destroying anything.

        The rows are marked, not deleted. Assets reference their job by foreign
        key, so removing the row would break the library's link back to how a
        picture was made — and that link is the whole point of keeping
        provenance. Running jobs are never cleared: hiding one would leave work
        in progress with nothing pointing at it.
        """
        settled = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELED)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                f"""UPDATE jobs SET cleared_at = ?
                    WHERE cleared_at IS NULL AND status IN ({','.join('?' * len(settled))})""",
                (utc_now(), *settled),
            )
        removed = int(cursor.rowcount or 0)
        if removed:
            self._notify_session("jobs")
        return removed

    def queued_job_ids(self) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id FROM jobs WHERE status = ? AND cancel_requested = 0 ORDER BY created_at", (JobStatus.QUEUED,)
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def create_scene_recipe_task(
        self,
        job_id: str,
        *,
        owner: str,
        host_job_id: str,
        operation: str,
        runtime_id: str,
        runtime_version: str,
        base_revision_id: str | None,
        input_sha256: str,
        idempotency_key: str,
        request: dict[str, Any],
        retry_of: str | None = None,
    ) -> SceneTaskRecord:
        owner = validate_scene_owner(owner)
        now = utc_now()
        request_json = json.dumps(request, sort_keys=True, separators=(",", ":"))
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO scene_recipe_tasks
                   (job_id, operation, owner, host_job_id, runtime_id, runtime_version,
                    base_revision_id, input_sha256, idempotency_key, stage, request_json,
                    result_json, host_terminal_json, host_terminal_sent,
                    retry_of, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, NULL, NULL, 0, ?, ?, ?)""",
                (
                    job_id, operation, owner, host_job_id, runtime_id, runtime_version,
                    base_revision_id, input_sha256, idempotency_key,
                    request_json, retry_of, now, now,
                ),
            )
        return self.get_scene_recipe_task(job_id, owner=owner)

    def get_scene_recipe_task(
        self, job_id: str, *, owner: str | None = None
    ) -> SceneTaskRecord:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM scene_recipe_tasks WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None or (owner is not None and row["owner"] != validate_scene_owner(owner)):
            raise KeyError(job_id)
        return SceneTaskRecord(
            job_id=row["job_id"],
            operation=row["operation"],
            owner=row["owner"],
            host_job_id=row["host_job_id"],
            runtime_id=row["runtime_id"],
            runtime_version=row["runtime_version"],
            base_revision_id=row["base_revision_id"],
            input_sha256=row["input_sha256"],
            idempotency_key=row["idempotency_key"],
            stage=row["stage"],
            request=json.loads(row["request_json"]),
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            host_terminal=(
                json.loads(row["host_terminal_json"])
                if row["host_terminal_json"]
                else None
            ),
            host_terminal_sent=bool(row["host_terminal_sent"]),
            host_terminal_reconciliation=(json.loads(row["host_terminal_reconciliation_json"])
                                          if row["host_terminal_reconciliation_json"] else None),
            retry_of=row["retry_of"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def update_scene_recipe_task(
        self,
        job_id: str,
        *,
        stage: str,
        result: dict[str, Any] | None = None,
    ) -> SceneTaskRecord:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE scene_recipe_tasks SET stage = ?, result_json = ?, updated_at = ?
                   WHERE job_id = ?""",
                (
                    stage,
                    json.dumps(result, sort_keys=True, separators=(",", ":"))
                    if result is not None
                    else None,
                    utc_now(),
                    job_id,
                ),
            )
        if cursor.rowcount != 1:
            raise KeyError(job_id)
        return self.get_scene_recipe_task(job_id)

    def queue_scene_recipe_terminal(
        self, job_id: str, payload: dict[str, Any]
    ) -> SceneTaskRecord:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE scene_recipe_tasks
                   SET host_terminal_json = ?, host_terminal_sent = 0,
                       host_terminal_reconciliation_json = NULL, updated_at = ?
                   WHERE job_id = ?""",
                (
                    json.dumps(payload, sort_keys=True, separators=(",", ":")),
                    utc_now(),
                    job_id,
                ),
            )
        if cursor.rowcount != 1:
            raise KeyError(job_id)
        return self.get_scene_recipe_task(job_id)

    def mark_scene_recipe_terminal_sent(self, job_id: str) -> SceneTaskRecord:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE scene_recipe_tasks SET host_terminal_sent = 1, updated_at = ?
                   WHERE job_id = ? AND host_terminal_json IS NOT NULL""",
                (utc_now(), job_id),
            )
        if cursor.rowcount != 1:
            raise KeyError(job_id)
        return self.get_scene_recipe_task(job_id)

    def record_scene_terminal_reconciliation(self, job_id: str, receipt: dict[str, Any]) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE scene_recipe_tasks SET host_terminal_reconciliation_json = ?,
                   host_terminal_sent = ?, updated_at = ? WHERE job_id = ? AND host_terminal_json IS NOT NULL""",
                (json.dumps(receipt, sort_keys=True), int(receipt["terminal_matches"] is True), utc_now(), job_id),
            )
        if cursor.rowcount != 1:
            raise KeyError(job_id)

    def job_profile_snapshot(self, job_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT profile_snapshot_json FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        value = json.loads(row["profile_snapshot_json"])
        if not isinstance(value, dict):
            raise ValueError("stored profile snapshot is invalid")
        return value

    def replace_job_request(self, job_id: str, request: JobRequest) -> Job:
        """Persist the request the job will actually run.

        Direction and validation rewrite the request before generation. Keeping
        the rewritten version is what lets the record answer "what was actually
        asked for" later — and it is why closing the browser no longer loses
        the work, since the durable row now carries it.
        """
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE jobs SET request_json = ?, updated_at = ? WHERE id = ?",
                (request.model_dump_json(), utc_now(), job_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(job_id)
        return self._notify(self.get_job(job_id))

    def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        phase: str | None = None,
        progress: float | None = None,
        asset_ids: list[str] | None = None,
        error: ErrorDetail | None = None,
        preserve_terminal: bool = False,
    ) -> Job:
        values: dict[str, Any] = {"updated_at": utc_now()}
        if status is not None:
            values["status"] = status
        values["phase"] = phase
        if progress is not None:
            values["progress"] = progress
        if asset_ids is not None:
            values["asset_ids_json"] = json.dumps(asset_ids)
        values["error_json"] = json.dumps({**error.model_dump(), "_public_error_schema": 1}) if error else None
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._connect() as connection:
            guard = " AND status NOT IN ('succeeded','failed','canceled')" if preserve_terminal else ""
            cursor = connection.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ?{guard}", (*values.values(), job_id)  # noqa: S608 - fixed columns/guard
            )
            if cursor.rowcount != 1 and connection.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                raise KeyError(job_id)
        return self._notify(self.get_job(job_id))

    def request_cancel(self, job_id: str) -> Job:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["status"] in {JobStatus.QUEUED, JobStatus.RUNNING}:
                connection.execute(
                    "UPDATE jobs SET cancel_requested = 1, updated_at = ? WHERE id = ?", (utc_now(), job_id)
                )
                if row["status"] == JobStatus.QUEUED:
                    connection.execute(
                        "UPDATE jobs SET status = ?, phase = NULL, updated_at = ? WHERE id = ?",
                        (JobStatus.CANCELED, utc_now(), job_id),
                    )
        return self._notify(self.get_job(job_id))

    def cancel_requested(self, job_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute("SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return bool(row["cancel_requested"])

    def register_asset(self, metadata: Asset, provenance: Provenance, source: Path) -> Asset:
        suffix = {
            "image/png": ".png", "image/webp": ".webp", "image/jpeg": ".jpg",
            "video/mp4": ".mp4", "video/webm": ".webm",
            "application/zip": ".zip",
            "model/gltf-binary": ".glb",
            "application/x-blender": ".blend",
        }[metadata.mime_type]
        storage_name = f"{metadata.id}{suffix}"
        destination = contained(self.asset_dir, self.asset_dir / storage_name)
        source = source.resolve()
        destination.write_bytes(source.read_bytes())
        destination.chmod(0o600)
        sidecar = contained(self.asset_dir, self.asset_dir / f"{metadata.id}.provenance.json")
        sidecar.write_text(provenance.model_dump_json(indent=2), encoding="utf-8")
        sidecar.chmod(0o600)
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO assets (id, job_id, metadata_json, provenance_json, storage_name, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    metadata.id,
                    metadata.job_id,
                    metadata.model_dump_json(),
                    provenance.model_dump_json(),
                    storage_name,
                    metadata.created_at,
                ),
            )
        self._notify_session("library")
        return metadata

    def get_asset(self, asset_id: str) -> Asset:
        if self.asset_is_purged(asset_id):
            raise KeyError(asset_id)
        row = self._asset_row(asset_id)
        return Asset.model_validate_json(row["metadata_json"])

    def get_provenance(self, asset_id: str) -> Provenance:
        row = self._asset_row(asset_id)
        return Provenance.model_validate_json(row["provenance_json"])

    def asset_path(self, asset_id: str) -> Path:
        if self.asset_is_purged(asset_id):
            raise KeyError(asset_id)
        row = self._asset_row(asset_id)
        return contained(self.asset_dir, self.asset_dir / str(row["storage_name"]))

    def latest_derived_provenance(self, parent_asset_id: str, operation: str) -> Provenance | None:
        """parent から operation で作られた最新の asset の provenance（無ければ None）。ごみ箱の中は除く。"""
        with self._connect() as connection:
            row = connection.execute(
                """SELECT provenance_json FROM assets
                   WHERE id NOT IN (SELECT asset_id FROM library_trash)
                     AND json_extract(provenance_json, '$.operation') = ?
                     AND EXISTS (SELECT 1 FROM json_each(json_extract(provenance_json, '$.parent_asset_ids')) WHERE value = ?)
                   ORDER BY created_at DESC, rowid DESC LIMIT 1""", (operation, parent_asset_id)).fetchone()
        return Provenance.model_validate_json(row["provenance_json"]) if row else None

    def provenance_by_operation(self, operation: str, parameter: str | None = None, value: str | None = None, *,
                                limit: int = 500) -> list[tuple[Asset, Provenance]]:
        """operation で作られた素材（新しい順・ごみ箱の中は除く）。`parameter` と `value` を渡すと、parameters.mech.<parameter> が value のものだけ。
        メカ工房が部品・設計図を素材の検索で引くための問い合わせ（新しい台帳を作らない）。parameter は英小文字と _ だけ。"""
        where, args = "", [operation]
        if parameter is not None:
            if not re.fullmatch(r"[a-z_]{1,40}", parameter):
                raise ValueError("parameter must be lowercase letters and underscores")
            where = f" AND json_extract(provenance_json, '$.parameters.mech.{parameter}') = ?"
            args.append(value)
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT metadata_json, provenance_json FROM assets
                    WHERE id NOT IN (SELECT asset_id FROM library_trash)
                      AND json_extract(provenance_json, '$.operation') = ?{where}
                    ORDER BY created_at DESC, rowid DESC LIMIT ?""", (*args, max(1, min(limit, 5000)))).fetchall()
        out: list[tuple[Asset, Provenance]] = []
        for row in rows:
            try:
                out.append((Asset.model_validate_json(row["metadata_json"]), Provenance.model_validate_json(row["provenance_json"])))
            except ValidationError:
                logger.warning("skipping an unreadable asset row for %s", operation)
        return out

    def job_by_constraint(self, group: str, key: str, value: str) -> Job | None:
        """job の constraints.<group>.<key> が value の job（無ければ None。消した行も含める）。メカ工房が部品の id から生成の job を引く。"""
        if not re.fullmatch(r"[a-z_]{1,40}", group) or not re.fullmatch(r"[a-z_]{1,40}", key):
            raise ValueError("group and key must be lowercase letters and underscores")
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT * FROM jobs WHERE json_extract(request_json, '$.constraints.{group}.{key}') = ? ORDER BY created_at DESC LIMIT 1", (value,)).fetchone()
        return self._with_wait(self._job(row)) if row else None

    def jobs_by_constraint(self, group: str, key: str, value: str) -> list[Job]:
        """job_by_constraint の複数版（古い順）。1 つの部品を節ごとの job で作るメカ工房が、部品の id から全部の節の job を引く。"""
        if not re.fullmatch(r"[a-z_]{1,40}", group) or not re.fullmatch(r"[a-z_]{1,40}", key):
            raise ValueError("group and key must be lowercase letters and underscores")
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM jobs WHERE json_extract(request_json, '$.constraints.{group}.{key}') = ? ORDER BY created_at ASC, id ASC", (value,)).fetchall()
        return [self._with_wait(self._job(row)) for row in rows]

    def list_assets(self, limit: int = 100) -> list[Asset]:
        with self._connect() as connection:
            rows = connection.execute("SELECT metadata_json FROM assets WHERE id NOT IN (SELECT asset_id FROM library_trash) ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return readable_rows(rows, Asset, "metadata_json", kind="asset")

    def list_editable_glb_assets(self, limit: int = 50) -> list[Asset]:
        """Library GLBs that no scene revision already owns.

        版のプレビュー／元になっている GLB は、そのシーンを開けばよい。ここに
        出すのは「ライブラリにあるのに、開く先のシーンが無い」ものだけである。
        画面が自力で選り分けられない（scenes.list は asset id を持たない）ので、
        選り分けはここで済ませる。
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT metadata_json FROM assets
                   WHERE id NOT IN (SELECT asset_id FROM library_trash)
                     AND id NOT IN (SELECT preview_asset_id FROM scene_revisions)
                     AND id NOT IN (SELECT source_asset_id FROM scene_revisions)
                   ORDER BY created_at DESC""",
            ).fetchall()
        assets = readable_rows(rows, Asset, "metadata_json", kind="asset")
        return [item for item in assets if item.mime_type == "model/gltf-binary"][:limit]

    def save_pipeline(self, value: AssetPipeline) -> None:
        """Write the whole record. 段は 4 つまでなので、差分更新は要らない。"""
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO asset_pipelines (id, owner, value_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET value_json = excluded.value_json,
                                                 updated_at = excluded.updated_at""",
                (value.id, value.owner, value.model_dump_json(),
                 value.created_at, value.updated_at),
            )

    def get_pipeline(self, pipeline_id: str, owner: str) -> AssetPipeline:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM asset_pipelines WHERE id = ? AND owner = ?",
                (pipeline_id, owner),
            ).fetchone()
        if row is None:
            raise KeyError(pipeline_id)
        return AssetPipeline.model_validate_json(str(row["value_json"]))

    def list_pipelines(self, owner: str, limit: int = 20) -> list[AssetPipeline]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM asset_pipelines WHERE owner = ?
                   ORDER BY updated_at DESC LIMIT ?""",
                (owner, max(1, min(100, limit))),
            ).fetchall()
        return readable_rows(rows, AssetPipeline, "value_json", kind="asset pipeline")

    def scene_membership(self, asset_ids: Sequence[str]) -> dict[str, dict[str, object]]:
        """どの資産がどのシーンの何版目かを、1 往復でまとめて引く。

        1 つの版は 2 つの資産を登録する（編集の土台になる .blend と、見るための
        GLB）。編集を重ねると一覧の行は版の数の 2 倍になり、同じものが連番で並ぶ。
        まとめて出せるように、行 1 つずつに「どのシーンの何版目か」を持たせる。
        まとめ方そのものは画面が決める（版は頁をまたいで届くので、server 側で
        畳むと頁送りの錨が資産の行でなくなる）。
        """
        wanted = list(dict.fromkeys(asset_ids))
        if not wanted:
            return {}
        found: dict[str, dict[str, object]] = {}
        with self._connect() as connection:
            # SQLite の変数上限（既定 999）に収まるよう、両方の列へ同じ並びを
            # 渡す 2 倍を見込んで区切る。
            for start in range(0, len(wanted), 400):
                chunk = wanted[start:start + 400]
                marks = ",".join("?" * len(chunk))
                rows = connection.execute(
                    f"""SELECT revision.scene_id AS scene_id,
                               revision.sequence AS sequence,
                               revision.source_asset_id AS source_asset_id,
                               revision.preview_asset_id AS preview_asset_id,
                               document.value_json AS document_json,
                               (SELECT COUNT(*) FROM scene_revisions visible
                                WHERE visible.scene_id = revision.scene_id
                                AND (visible.preview_asset_id IN (SELECT asset_id FROM library_trash)) =
                                    (revision.preview_asset_id IN (SELECT asset_id FROM library_trash))
                                AND visible.preview_asset_id NOT IN
                                    (SELECT asset_id FROM library_trash WHERE purged_at IS NOT NULL AND cleanup_pending = 0)
                               ) AS visible_revision_count
                          FROM scene_revisions AS revision
                          JOIN scene_documents AS document ON document.id = revision.scene_id
                         WHERE revision.source_asset_id IN ({marks})
                            OR revision.preview_asset_id IN ({marks})""",
                    (*chunk, *chunk),
                ).fetchall()
                for row in rows:
                    try:
                        document = SceneDocument.model_validate_json(str(row["document_json"]))
                    except ValidationError:
                        # 読めないシーンは束ねない。行はそのまま 1 件ずつ出る。
                        continue
                    for asset_id, role in (
                        (str(row["source_asset_id"]), "source"),
                        (str(row["preview_asset_id"]), "preview"),
                    ):
                        if asset_id not in wanted:
                            continue
                        found[asset_id] = {
                            "scene_id": str(row["scene_id"]),
                            "scene_name": document.name,
                            "scene_revision_count": int(row["visible_revision_count"]),
                            "sequence": int(row["sequence"]),
                            "role": role,
                        }
        return found

    def list_asset_records(self, limit: int, before: str | None = None, *, trash: bool = False) -> list[tuple[Asset, Provenance]]:
        """Return asset+provenance pairs so the workspace never issues N+1 lookups."""
        query = ("SELECT metadata_json, provenance_json FROM assets WHERE id "
                 + ("IN" if trash else "NOT IN") + " (SELECT asset_id FROM library_trash"
                 + (" WHERE purged_at IS NULL OR cleanup_pending = 1" if trash else "") + ")")
        parameters: list[object] = []
        if before:
            query += " AND created_at < ?"
            parameters.append(before)
        query += " ORDER BY created_at DESC LIMIT ?"
        parameters.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, tuple(parameters)).fetchall()
        pairs: list[tuple[Asset, Provenance]] = []
        unreadable = 0
        for row in rows:
            try:
                pairs.append((
                    Asset.model_validate_json(row["metadata_json"]),
                    Provenance.model_validate_json(row["provenance_json"]),
                ))
            except ValidationError:
                unreadable += 1
        if unreadable:
            logger.warning(
                "skipped %d unreadable asset record(s); the library page is still served", unreadable
            )
        return pairs

    def asset_scene_links(self, asset_id: str, owner: str) -> list[dict[str, Any]]:
        """Resolve saved texture lineage and scene assets without consulting Jobs.

        Walk at most 64 assets over eight parent edges. Every returned scene and
        revision is joined to the authenticated owner; imported context alone
        cannot disclose another owner's scene or redirect to a foreign revision.
        """
        validate_scene_owner(owner)
        self.get_asset(asset_id)
        pending = [(asset_id, 0)]
        visited: set[str] = set()
        links: dict[str, dict[str, Any]] = {}
        with self._connect() as connection:
            while pending and len(visited) < 64 and len(links) < 16:
                current_id, depth = pending.pop(0)
                if current_id in visited:
                    continue
                visited.add(current_id)
                row = connection.execute(
                    "SELECT metadata_json, provenance_json FROM assets WHERE id = ?", (current_id,)
                ).fetchone()
                if row is None:
                    continue
                asset = Asset.model_validate_json(row["metadata_json"])
                provenance = Provenance.model_validate_json(row["provenance_json"])
                parameters = provenance.parameters
                constraints = parameters.get("constraints")
                raw = parameters.get("scene_texture") or (
                    (constraints.get("scene_texture") or constraints.get("source_scene_texture"))
                    if isinstance(constraints, dict) else None
                )
                context = None
                if raw is not None:
                    try:
                        context = SceneTextureRequest.model_validate(raw)
                    except ValidationError:
                        pass  # Untrusted/legacy context is not a scene association.
                query = """SELECT d.value_json AS document_json, r.value_json AS revision_json
                           FROM scene_revisions r JOIN scene_documents d ON d.id = r.scene_id
                           WHERE d.owner = ?
                           AND r.source_asset_id NOT IN (SELECT asset_id FROM library_trash)
                           AND r.preview_asset_id NOT IN (SELECT asset_id FROM library_trash)
                           AND """
                matches = []
                if context is not None:
                    matches.extend(connection.execute(
                        query + "r.scene_id = ? AND r.id = ?",
                        (owner, context.scene_id, context.source_revision_id),
                    ).fetchall())
                matches.extend(connection.execute(
                    query + "(r.source_asset_id = ? OR r.preview_asset_id = ?) ORDER BY r.sequence DESC LIMIT 16",
                    (owner, current_id, current_id),
                ).fetchall())
                for match in matches:
                    if len(links) >= 16:
                        break
                    document = SceneDocument.model_validate_json(match["document_json"])
                    revision = SceneRevision.model_validate_json(match["revision_json"])
                    if document.id in links:
                        continue  # Prefer the nearest explicit texture context.
                    selection = context if context is not None and (
                        context.scene_id == document.id and context.source_revision_id == revision.id
                    ) else None
                    links[document.id] = {
                        "scene_id": document.id, "scene_name": document.name,
                        "source_revision_id": revision.id, "source_sequence": revision.sequence,
                        "current_revision_id": document.current_revision_id,
                        "preview_asset_id": revision.preview_asset_id,
                        "material_selection": selection.model_dump(mode="json") if selection else None,
                    }
                if depth < 8:
                    for parent_id in asset.parent_asset_ids:
                        if parent_id not in visited and len(pending) + len(visited) < 64:
                            pending.append((parent_id, depth + 1))
        return list(links.values())

    def scene_material_image_records(
        self, scene_id: str, owner: str,
    ) -> tuple[list[tuple[Asset, Provenance, str]], bool]:
        """Find source images and image descendants in durable scene lineage.

        Read metadata only, independently of the recent Library/Jobs pages.
        Bound direct matches and graph traversal to 1024 records each,
        with eight graph edges in each direction;
        report truncation instead of claiming a complete list.
        """
        validate_scene_owner(owner)
        document = self.get_scene(scene_id, owner)
        revisions = self.list_scene_revisions(scene_id, owner)
        revision_ids = {revision.id for revision in revisions}
        current = next(revision for revision in revisions if revision.id == document.current_revision_id)
        used = {item.asset_id for item in current.dependencies if item.role.startswith(("texture.", "material."))}
        roots = {value for revision in revisions for value in
                 (revision.source_asset_id, revision.preview_asset_id,
                  *(item.asset_id for item in revision.dependencies))}
        trashed = self.trashed_asset_ids()
        records: dict[str, tuple[Asset, Provenance, str]] = {}
        seen: set[str] = set()
        truncated = False
        maximum = 1024

        def context(provenance: Provenance) -> tuple[bool, SceneTextureRequest | None]:
            parameters = provenance.parameters
            constraints = parameters.get("constraints")
            raw = parameters.get("scene_texture") or (
                (constraints.get("scene_texture") or constraints.get("source_scene_texture"))
                if isinstance(constraints, dict) else None
            )
            if raw is None:
                return False, None
            try:
                return True, SceneTextureRequest.model_validate(raw)
            except ValidationError:
                return True, None

        def remember(row: Any, default_kind: str) -> tuple[Asset, Provenance]:
            asset = Asset.model_validate_json(row["metadata_json"])
            provenance = Provenance.model_validate_json(row["provenance_json"])
            if asset.id not in trashed and asset.mime_type in {"image/png", "image/jpeg", "image/webp"} and provenance.parameters.get("purpose") != "edit_mask":
                kind = "used" if asset.id in used else (
                    "base" if provenance.operation == "scene.material.extract" else default_kind
                )
                records.setdefault(asset.id, (asset, provenance, kind))
            return asset, provenance

        with self._connect() as connection:
            direct = connection.execute(
                """SELECT metadata_json, provenance_json FROM assets WHERE
                   json_extract(provenance_json, '$.parameters.scene_texture.scene_id') = ? OR
                   json_extract(provenance_json, '$.parameters.constraints.scene_texture.scene_id') = ? OR
                   json_extract(provenance_json, '$.parameters.constraints.source_scene_texture.scene_id') = ?
                   ORDER BY created_at DESC, id DESC LIMIT ?""",
                (scene_id, scene_id, scene_id, maximum + 1),
            ).fetchall()
            truncated = len(direct) > maximum
            for row in direct[:maximum]:
                provenance = Provenance.model_validate_json(row["provenance_json"])
                _, selection = context(provenance)
                if selection is None or selection.scene_id != scene_id or selection.source_revision_id not in revision_ids:
                    continue
                asset, _ = remember(row, "variant")
                roots.add(asset.id)

            frontier = sorted(roots)
            for depth in range(9):
                pending = [value for value in frontier if value not in seen]
                if not pending:
                    break
                room = maximum - len(seen)
                if len(pending) > room:
                    truncated = True
                pending = pending[:room]
                parents: set[str] = set()
                for start in range(0, len(pending), 64):
                    batch = pending[start:start + 64]
                    placeholders = ",".join("?" for _ in batch)
                    rows = connection.execute(
                        f"SELECT metadata_json, provenance_json FROM assets WHERE id IN ({placeholders})", batch,
                    ).fetchall()
                    for row in rows:
                        asset, _ = remember(row, "base")
                        parents.update(asset.parent_asset_ids)
                seen.update(pending)
                frontier = sorted(parents - seen)
                if depth == 8 and frontier:
                    truncated = True

            # Only follow image children: another scene/model built from the
            # same photograph must not pull its whole scene into this picker.
            frontier = sorted(seen)
            for depth in range(8):
                children: set[str] = set()
                for start in range(0, len(frontier), 64):
                    batch = frontier[start:start + 64]
                    placeholders = ",".join("?" for _ in batch)
                    rows = connection.execute(
                        f"""SELECT metadata_json, provenance_json FROM assets
                            WHERE json_extract(metadata_json, '$.mime_type') IN ('image/png','image/jpeg','image/webp')
                            AND EXISTS (SELECT 1 FROM json_each(assets.metadata_json, '$.parent_asset_ids')
                                        WHERE value IN ({placeholders}))
                            ORDER BY created_at DESC, id DESC LIMIT ?""",
                        [*batch, maximum + 1],
                    ).fetchall()
                    if len(rows) > maximum:
                        truncated = True
                    for row in rows[:maximum]:
                        asset = Asset.model_validate_json(row["metadata_json"])
                        if asset.id in seen:
                            continue
                        if len(seen) >= maximum:
                            truncated = True
                            break
                        seen.add(asset.id)
                        provenance = Provenance.model_validate_json(row["provenance_json"])
                        explicit, selection = context(provenance)
                        if explicit and (selection is None or selection.scene_id != scene_id
                                         or selection.source_revision_id not in revision_ids):
                            continue
                        remember(row, "variant")
                        children.add(asset.id)
                frontier = sorted(children)
                if not frontier:
                    break
                if depth == 7:
                    truncated = True
        ordered = sorted(records.values(), key=lambda item: (item[0].created_at, item[0].id), reverse=True)
        ordered.sort(key=lambda item: {"used": 0, "base": 1, "variant": 2}[item[2]])
        return ordered[:256], truncated or len(ordered) > 256

    def asset_relations(
        self, asset_id: str, *, limit: int = 60, offset: int = 0, owner: str | None = None,
    ) -> dict[str, Any]:
        """Bounded metadata-only lineage, independent of the current Library page."""
        asset = self.get_asset(asset_id)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("invalid relation offset")
        limit = max(1, min(120, limit))
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT metadata_json FROM assets
                   WHERE EXISTS (SELECT 1 FROM json_each(assets.metadata_json, '$.parent_asset_ids')
                                 WHERE value = ?)
                   ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?""",
                (asset_id, limit + 1, offset),
            ).fetchall()
        trashed = self.trashed_asset_ids()
        def projection(record: Asset) -> dict[str, Any]:
            return {**record.model_dump(mode="json"), "in_trash": record.id in trashed, "purged": self.asset_is_purged(record.id)}
        return {
            "asset": projection(asset),
            "parents": [projection(Asset.model_validate_json(self._asset_row(value)["metadata_json"])) for value in asset.parent_asset_ids[offset:offset + limit]],
            "children": [projection(Asset.model_validate_json(row["metadata_json"])) for row in rows[:limit]],
            "scene_links": self.asset_scene_links(asset_id, owner) if owner is not None else [],
            "parents_truncated": len(asset.parent_asset_ids) > offset + limit,
            "children_truncated": len(rows) > limit,
            "offset": offset,
            "next_offset": offset + limit if len(rows) > limit or len(asset.parent_asset_ids) > offset + limit else None,
        }

    def asset_is_purged(self, asset_id: str, sha256: str | None = None) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT a.metadata_json FROM library_trash t JOIN assets a ON a.id = t.asset_id
                   WHERE t.asset_id = ? AND t.purged_at IS NOT NULL""", (asset_id,),
            ).fetchone()
        if row is None:
            return False
        if sha256 is not None and json.loads(row["metadata_json"])["sha256"] != sha256:
            raise SceneError("scene_dependency_changed", "deleted dependency identity differs")
        return True

    def trashed_asset_ids(self) -> set[str]:
        with self._connect() as connection:
            return {str(row[0]) for row in connection.execute("SELECT asset_id FROM library_trash")}

    def delete_asset(self, asset_id: str) -> None:
        """Remove one asset, its provenance sidecar, and its cached thumbnails.

        Refused while another asset still lists it as a parent: deleting the
        source of an edit would leave a lineage that points at nothing, and
        provenance is the thing that makes a generated file trustworthy.
        """
        row = self._asset_row(asset_id)
        with self._connect() as connection:
            # LIKE で候補を絞ってから検証する。全行を Pydantic に通すと、
            # 複数選択削除が蔵書数に比例して重くなる。
            children = connection.execute(
                "SELECT metadata_json FROM assets WHERE id != ? AND metadata_json LIKE ?",
                (asset_id, f"%{asset_id}%"),
            ).fetchall()
        for child in children:
            try:
                metadata = Asset.model_validate_json(child["metadata_json"])
            except ValidationError:
                continue
            if asset_id in metadata.parent_asset_ids:
                raise AssetInUse(asset_id, metadata.id)
        with self._connect() as connection:
            scene_reference = connection.execute(
                """SELECT id FROM scene_revisions
                   WHERE source_asset_id = ? OR preview_asset_id = ? LIMIT 1""",
                (asset_id, asset_id),
            ).fetchone()
            if scene_reference is None:
                scene_reference = connection.execute(
                    """SELECT revision_id AS id FROM scene_revision_dependencies
                       WHERE asset_id = ? LIMIT 1""",
                    (asset_id,),
                ).fetchone()
        if scene_reference is not None:
            raise AssetInUse(asset_id, str(scene_reference["id"]))

        with self._connect() as connection:
            generation_reference = connection.execute(
                """SELECT task.job_id FROM scene_recipe_tasks AS task
                   JOIN jobs ON jobs.id = task.job_id
                   WHERE task.operation = 'scene.from_image'
                   AND jobs.status IN ('queued', 'running')
                   AND (json_extract(task.request_json, '$.input_asset_id') = ?
                        OR EXISTS (SELECT 1 FROM json_each(task.request_json, '$.additional_views') AS view
                                   WHERE json_extract(view.value, '$.asset_id') = ?)) LIMIT 1""",
                (asset_id, asset_id),
            ).fetchone()
        if generation_reference is not None:
            raise AssetInUse(asset_id, str(generation_reference['job_id']))

        storage = contained(self.asset_dir, self.asset_dir / str(row["storage_name"]))
        sidecar = contained(self.asset_dir, self.asset_dir / f"{asset_id}.provenance.json")
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
            if cursor.rowcount != 1:
                raise KeyError(asset_id)
        for path in (storage, sidecar):
            try:
                path.unlink()
            except OSError:
                # 行は消えている。孤児ファイルで一覧を壊さない。
                logger.warning("could not remove %s for deleted asset %s", path.name, asset_id)
        for thumbnail in self.thumbnail_dir.glob(f"{asset_id}*"):
            try:
                thumbnail.unlink()
            except OSError:
                continue
        self._notify_session("library")

    @staticmethod
    def _validate_scene_assets(
        connection: sqlite3.Connection, revision: SceneRevision
    ) -> None:
        def asset(asset_id: str) -> Asset:
            row = connection.execute(
                "SELECT metadata_json FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
            if row is None:
                raise SceneError("scene_asset_not_found", "scene revision asset is unavailable")
            try:
                return Asset.model_validate_json(row["metadata_json"])
            except ValidationError as exc:
                raise SceneError("scene_asset_invalid", "scene revision asset is unreadable") from exc

        for asset_id in (revision.source_asset_id, revision.preview_asset_id):
            if connection.execute("SELECT 1 FROM library_trash WHERE asset_id = ?", (asset_id,)).fetchone():
                raise SceneError("scene_asset_not_found", "scene source or preview was removed")
        source = asset(revision.source_asset_id)
        preview = asset(revision.preview_asset_id)
        if source.mime_type != "application/x-blender":
            raise SceneError("scene_source_invalid", "scene source must be an immutable Blender asset")
        if preview.mime_type != "model/gltf-binary" or source.id not in preview.parent_asset_ids:
            raise SceneError(
                "scene_preview_invalid", "scene preview must be a GLB derived from the Blender source"
            )
        for dependency in revision.dependencies:
            record = asset(dependency.asset_id)
            if record.sha256 != dependency.sha256:
                raise SceneError("scene_dependency_changed", "scene dependency identity changed")

    @staticmethod
    def _insert_scene_revision(
        connection: sqlite3.Connection, revision: SceneRevision
    ) -> None:
        Store._validate_scene_assets(connection, revision)
        connection.execute(
            """INSERT INTO scene_revisions
               (id, scene_id, sequence, source_asset_id, preview_asset_id, runtime_id,
                value_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                revision.id,
                revision.scene_id,
                revision.sequence,
                revision.source_asset_id,
                revision.preview_asset_id,
                revision.runtime_id,
                revision.model_dump_json(),
                revision.created_at,
            ),
        )
        connection.executemany(
            """INSERT INTO scene_revision_dependencies
               (revision_id, asset_id, role, sha256) VALUES (?, ?, ?, ?)""",
            [
                (revision.id, item.asset_id, item.role, item.sha256)
                for item in revision.dependencies
            ],
        )

    def create_scene(
        self, owner: str, document: SceneDocument, revision: SceneRevision
    ) -> SceneDocument:
        if (
            revision.scene_id != document.id
            or revision.sequence != 1
            or revision.parent_revision_id is not None
            or document.current_revision_id != revision.id
            or document.revision_count != 1
        ):
            raise SceneError("scene_record_invalid", "initial scene revision identity is invalid")
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO scene_documents
                   (id, owner, value_json, current_revision_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    document.id,
                    owner,
                    document.model_dump_json(),
                    document.current_revision_id,
                    document.created_at,
                    document.updated_at,
                ),
            )
            self._insert_scene_revision(connection, revision)
        self._notify_session("scenes")
        return document

    def commit_scene(
        self,
        owner: str,
        base_revision_id: str,
        document: SceneDocument,
        revision: SceneRevision,
    ) -> SceneDocument:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT owner, value_json, current_revision_id FROM scene_documents WHERE id = ?",
                (document.id,),
            ).fetchone()
            if row is None or row["owner"] != owner:
                raise SceneError("scene_not_found", "scene is unavailable")
            try:
                current = SceneDocument.model_validate_json(row["value_json"])
            except ValidationError as exc:
                raise SceneError("scene_record_invalid", "scene record is unreadable") from exc
            if row["current_revision_id"] != base_revision_id:
                raise SceneError("scene_revision_conflict", "scene current revision changed")
            if (
                revision.scene_id != current.id
                or revision.parent_revision_id != base_revision_id
                or revision.sequence != current.revision_count + 1
                or document.current_revision_id != revision.id
                or document.revision_count != revision.sequence
                or document.id != current.id
                or document.name != current.name
                or document.tags != current.tags
                or document.collection != current.collection
                or document.unit_meters != current.unit_meters
                or document.created_at != current.created_at
            ):
                raise SceneError("scene_record_invalid", "scene revision transition is invalid")
            self._insert_scene_revision(connection, revision)
            cursor = connection.execute(
                """UPDATE scene_documents SET value_json = ?, current_revision_id = ?, updated_at = ?
                   WHERE id = ? AND owner = ? AND current_revision_id = ?""",
                (
                    document.model_dump_json(),
                    revision.id,
                    document.updated_at,
                    document.id,
                    owner,
                    base_revision_id,
                ),
            )
            if cursor.rowcount != 1:
                raise SceneError("scene_revision_conflict", "scene current revision changed")
        self._notify_session("scenes")
        return document

    def restore_scene_snapshot(
        self,
        owner: str,
        job: Job,
        document: SceneDocument,
        revisions: list[SceneRevision],
        assets: list[tuple[Asset, Provenance, Path]],
    ) -> SceneDocument:
        """Make a fully validated backup snapshot visible in one DB transaction.

        Asset bytes are copied to private temporary names before the transaction.
        Final names are invisible to readers until their rows and every revision
        commit together; a failed transaction removes both temporary and final
        files.
        """
        owner = validate_scene_owner(owner)
        if (
            job.status != JobStatus.SUCCEEDED
            or job.asset_ids != [asset.id for asset, _provenance, _source in assets]
            or document.revision_count != len(revisions)
            or not revisions
            or document.current_revision_id != revisions[-1].id
        ):
            raise SceneError("scene_backup_invalid", "restored scene snapshot identity is invalid")
        previous: str | None = None
        for sequence, revision in enumerate(revisions, 1):
            if (
                revision.scene_id != document.id
                or revision.sequence != sequence
                or revision.parent_revision_id != previous
            ):
                raise SceneError("scene_backup_invalid", "restored revision chain is invalid")
            previous = revision.id
        asset_ids = {asset.id for asset, _provenance, _source in assets}
        provenance_ids = {provenance.id for _asset, provenance, _source in assets}
        if len(asset_ids) != len(assets) or len(provenance_ids) != len(assets):
            raise SceneError("scene_backup_invalid", "restored asset identities are not unique")

        suffixes = {
            "image/png": ".png",
            "image/webp": ".webp",
            "image/jpeg": ".jpg",
            "video/mp4": ".mp4",
            "video/webm": ".webm",
            "application/zip": ".zip",
            "model/gltf-binary": ".glb",
            "application/x-blender": ".blend",
        }
        prepared: list[tuple[Asset, Provenance, Path, Path, Path, Path]] = []
        published: list[Path] = []
        committed = False
        try:
            for asset, provenance, source in assets:
                unresolved_source = source
                if (
                    provenance.asset_id != asset.id
                    or provenance.output_sha256 != asset.sha256
                    or provenance.parent_asset_ids != asset.parent_asset_ids
                    or asset.job_id != job.id
                    or unresolved_source.is_symlink()
                    or not unresolved_source.is_file()
                ):
                    raise SceneError("scene_backup_invalid", "restored asset metadata differs")
                try:
                    source = contained(self.data_dir, unresolved_source)
                except ValueError as exc:
                    raise SceneError(
                        "scene_backup_invalid", "restored asset source is outside private storage"
                    ) from exc
                if source.stat().st_size != asset.size_bytes:
                    raise SceneError("scene_backup_invalid", "restored asset metadata differs")
                digest = hashlib.sha256()
                with source.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != asset.sha256:
                    raise SceneError("scene_backup_hash_changed", "restored asset bytes differ")
                storage_name = f"{asset.id}{suffixes[asset.mime_type]}"
                final_data = contained(self.asset_dir, self.asset_dir / storage_name)
                final_sidecar = contained(
                    self.asset_dir, self.asset_dir / f"{asset.id}.provenance.json"
                )
                temporary_data = contained(
                    self.asset_dir, self.asset_dir / f".{asset.id}.{uuid.uuid4().hex}.restore"
                )
                temporary_sidecar = contained(
                    self.asset_dir, self.asset_dir / f".{asset.id}.{uuid.uuid4().hex}.restore.json"
                )
                if final_data.exists() or final_sidecar.exists():
                    raise SceneError("scene_backup_conflict", "restored asset identity already exists")
                shutil.copyfile(source, temporary_data)
                temporary_data.chmod(0o600)
                temporary_sidecar.write_text(provenance.model_dump_json(indent=2), encoding="utf-8")
                temporary_sidecar.chmod(0o600)
                prepared.append(
                    (asset, provenance, temporary_data, temporary_sidecar, final_data, final_sidecar)
                )

            with self._lock, self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                for (
                    _asset,
                    _provenance,
                    temporary_data,
                    temporary_sidecar,
                    final_data,
                    final_sidecar,
                ) in prepared:
                    # Hard links publish without replacing a colliding path. UUID
                    # identities make collisions exceptional, but restore must
                    # still preserve an existing asset byte-for-byte.
                    os.link(temporary_data, final_data)
                    published.append(final_data)
                    temporary_data.unlink()
                    os.link(temporary_sidecar, final_sidecar)
                    published.append(final_sidecar)
                    temporary_sidecar.unlink()
                connection.execute(
                    """INSERT INTO jobs
                       (id, status, phase, progress, request_json, asset_ids_json, error_json,
                        cancel_requested, host_managed, profile_snapshot_json, created_at, updated_at)
                       VALUES (?, ?, NULL, 1, ?, ?, NULL, 0, 0, '{}', ?, ?)""",
                    (
                        job.id,
                        job.status,
                        job.request.model_dump_json(),
                        json.dumps(job.asset_ids, separators=(",", ":")),
                        job.created_at,
                        job.updated_at,
                    ),
                )
                for (
                    asset,
                    provenance,
                    _temporary_data,
                    _temporary_sidecar,
                    _final_data,
                    _final_sidecar,
                ) in prepared:
                    connection.execute(
                        """INSERT INTO assets
                           (id, job_id, metadata_json, provenance_json, storage_name, created_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            asset.id,
                            job.id,
                            asset.model_dump_json(),
                            provenance.model_dump_json(),
                            f"{asset.id}{suffixes[asset.mime_type]}",
                            asset.created_at,
                        ),
                    )
                connection.execute(
                    """INSERT INTO scene_documents
                       (id, owner, value_json, current_revision_id, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        document.id,
                        owner,
                        document.model_dump_json(),
                        document.current_revision_id,
                        document.created_at,
                        document.updated_at,
                    ),
                )
                for revision in revisions:
                    self._insert_scene_revision(connection, revision)
            committed = True
        except SceneError:
            raise
        except FileExistsError as exc:
            raise SceneError(
                "scene_backup_conflict", "restored asset identity already exists"
            ) from exc
        except Exception as exc:
            raise SceneError("scene_backup_restore_failed", "scene backup restore failed") from exc
        finally:
            if not committed:
                for (
                    _asset,
                    _provenance,
                    temporary_data,
                    temporary_sidecar,
                    _final_data,
                    _final_sidecar,
                ) in prepared:
                    for path in (temporary_data, temporary_sidecar):
                        try:
                            path.unlink()
                        except FileNotFoundError:
                            continue
                for path in published:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        continue

        self._notify(job)
        self._notify_session("jobs")
        self._notify_session("library")
        self._notify_session("scenes")
        return document

    def commit_scene_from_working_copy(
        self,
        owner: str,
        working_id: str,
        base_revision_id: str,
        document: SceneDocument,
        revision: SceneRevision,
        *,
        now: str,
    ) -> SceneDocument:
        """Advance a scene head only while its writer lease and base are still current."""
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            working_row = connection.execute(
                """SELECT scene_id, owner, base_revision_id, state, expires_at, value_json
                   FROM scene_working_copies WHERE id = ?""",
                (working_id,),
            ).fetchone()
            if working_row is None or working_row["owner"] != owner:
                raise SceneError("scene_working_not_found", "working copy is unavailable")
            if working_row["state"] != "active" or working_row["expires_at"] <= now:
                raise SceneError("scene_working_expired", "working copy lease expired")
            if (
                working_row["scene_id"] != document.id
                or working_row["base_revision_id"] != base_revision_id
            ):
                raise SceneError("scene_working_invalid", "working copy identity differs")
            scene_row = connection.execute(
                "SELECT owner, value_json, current_revision_id FROM scene_documents WHERE id = ?",
                (document.id,),
            ).fetchone()
            if scene_row is None or scene_row["owner"] != owner:
                raise SceneError("scene_not_found", "scene is unavailable")
            try:
                current = SceneDocument.model_validate_json(scene_row["value_json"])
                working = SceneWorkingCopy.model_validate_json(working_row["value_json"])
            except ValidationError as exc:
                raise SceneError("scene_record_invalid", "scene or working record is unreadable") from exc
            if scene_row["current_revision_id"] != base_revision_id:
                raise SceneError("scene_revision_conflict", "scene current revision changed")
            if (
                revision.scene_id != current.id
                or revision.parent_revision_id != base_revision_id
                or revision.sequence != current.revision_count + 1
                or document.current_revision_id != revision.id
                or document.revision_count != revision.sequence
                or document.id != current.id
                or document.name != current.name
                or document.tags != current.tags
                or document.collection != current.collection
                or document.unit_meters != current.unit_meters
                or document.created_at != current.created_at
            ):
                raise SceneError("scene_record_invalid", "scene revision transition is invalid")
            self._insert_scene_revision(connection, revision)
            connection.execute(
                """UPDATE scene_documents SET value_json = ?, current_revision_id = ?, updated_at = ?
                   WHERE id = ?""",
                (document.model_dump_json(), revision.id, document.updated_at, document.id),
            )
            committed = working.model_copy(update={"state": "committed", "updated_at": now})
            connection.execute(
                """UPDATE scene_working_copies SET value_json = ?, state = 'committed', updated_at = ?
                   WHERE id = ?""",
                (committed.model_dump_json(), now, working_id),
            )
        self._notify_session("scenes")
        return document

    def scene_revision_for_preview(self, asset_id: str) -> str | None:
        """The revision this GLB is already the preview of, if any.

        版のプレビューをもう一度シーンにすると、同じものが二重に並ぶ。
        既にシーンがあるなら、そのシーンを開けばよい。
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM scene_revisions WHERE preview_asset_id = ? LIMIT 1", (asset_id,),
            ).fetchone()
        return str(row["id"]) if row is not None else None

    def get_scene(self, scene_id: str, owner: str) -> SceneDocument:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT value_json FROM scene_documents WHERE id = ? AND owner = ?
                   AND current_revision_id NOT IN (SELECT id FROM scene_revisions
                     WHERE source_asset_id IN (SELECT asset_id FROM library_trash)
                        OR preview_asset_id IN (SELECT asset_id FROM library_trash))""",
                (scene_id, owner),
            ).fetchone()
        if row is None:
            raise SceneError("scene_not_found", "scene is unavailable")
        try:
            return SceneDocument.model_validate_json(row["value_json"])
        except ValidationError as exc:
            raise SceneError("scene_record_invalid", "scene record is unreadable") from exc

    def list_scenes(self, owner: str, limit: int = 100) -> list[SceneDocument]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM scene_documents WHERE owner = ?
                   AND current_revision_id NOT IN (
                     SELECT id FROM scene_revisions WHERE preview_asset_id IN (SELECT asset_id FROM library_trash))
                   ORDER BY updated_at DESC LIMIT ?""",
                (owner, max(1, min(100, limit))),
            ).fetchall()
        return readable_rows(rows, SceneDocument, "value_json", kind="scene document")

    def list_scene_revisions(self, scene_id: str, owner: str) -> list[SceneRevision]:
        self.get_scene(scene_id, owner)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM scene_revisions WHERE scene_id = ?
                   AND source_asset_id NOT IN (SELECT asset_id FROM library_trash)
                   AND preview_asset_id NOT IN (SELECT asset_id FROM library_trash)
                   ORDER BY sequence""",
                (scene_id,),
            ).fetchall()
        return readable_rows(rows, SceneRevision, "value_json", kind="scene revision")

    def scene_runtime_reference_count(self, runtime_id: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT COUNT(DISTINCT scene_id) AS count FROM scene_revisions WHERE runtime_id = ?
                   AND source_asset_id NOT IN (SELECT asset_id FROM library_trash WHERE purged_at IS NOT NULL)""",
                (runtime_id,),
            ).fetchone()
        return int(row["count"])

    def active_scene_runtime_references(self, runtime_id: str) -> dict[str, int]:
        """Read removal blockers from one durable snapshot, not a UI projection.

        Expired working leases are still blockers until explicitly retired. A
        missing/unknown GUI pin blocks every runtime instead of guessing active.
        This snapshot does not itself serialize new admissions with deletion.
        """
        active = tuple(state.value for state in ACTIVE_BLENDER_SESSION_STATES)
        counts = {"recipe_jobs": 0, "working_copies": 0, "sessions": 0, "unresolved_sessions": 0}
        with self._connect() as connection:
            connection.execute("BEGIN")
            counts["recipe_jobs"] = int(connection.execute(
                """SELECT COUNT(*) FROM scene_recipe_tasks AS task
                   LEFT JOIN jobs AS job ON job.id = task.job_id
                   WHERE task.runtime_id = ? AND
                     (job.status IS NULL OR job.status NOT IN ('succeeded', 'failed', 'canceled'))""",
                (runtime_id,),
            ).fetchone()[0])
            counts["working_copies"] = int(connection.execute(
                "SELECT COUNT(*) FROM scene_working_copies WHERE runtime_id = ? AND state = 'active'",
                (runtime_id,),
            ).fetchone()[0])
            sessions = connection.execute(
                f"""SELECT session.runtime_id, session.value_json, session.owner, session.scene_id,
                           revision.runtime_id AS current_runtime_id
                    FROM blender_web_sessions AS session
                    LEFT JOIN scene_documents AS scene ON scene.id = session.scene_id
                    LEFT JOIN scene_revisions AS revision ON revision.id = scene.current_revision_id
                    WHERE session.state IN ({','.join('?' * len(active))})""", active,
            ).fetchall()
            for row in sessions:
                selected = row["runtime_id"]
                if selected is None:
                    try:
                        value = json.loads(row["value_json"])
                        if not isinstance(value, dict):
                            raise ValueError("session record is not an object")
                        working_id = value.get("working_id")
                        if working_id is None:
                            working_id = value.get("recovery_source_id")
                        if working_id is not None:
                            if not isinstance(working_id, str):
                                raise ValueError("session working identity is invalid")
                            working = connection.execute(
                                """SELECT runtime_id FROM scene_working_copies
                                   WHERE id = ? AND owner = ? AND scene_id = ?""",
                                (working_id, row["owner"], row["scene_id"]),
                            ).fetchone()
                            selected = working["runtime_id"] if working is not None else None
                        else:
                            selected = row["current_runtime_id"]
                    except (ValueError, TypeError):
                        selected = None
                if not selected:
                    counts["unresolved_sessions"] += 1
                elif selected == runtime_id:
                    counts["sessions"] += 1
        return counts

    def acquire_scene_working_copy(
        self, owner: str, value: SceneWorkingCopy, *, now: str
    ) -> SceneWorkingCopy:
        if value.state != "active":
            raise SceneError("scene_working_invalid", "new working copy must be active")
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            scene = connection.execute(
                "SELECT owner, current_revision_id FROM scene_documents WHERE id = ?",
                (value.scene_id,),
            ).fetchone()
            if scene is None or scene["owner"] != owner:
                raise SceneError("scene_not_found", "scene is unavailable")
            if scene["current_revision_id"] != value.base_revision_id:
                raise SceneError("scene_revision_conflict", "scene current revision changed")
            expired = connection.execute(
                """SELECT id, value_json FROM scene_working_copies
                   WHERE scene_id = ? AND state = 'active' AND expires_at <= ?""",
                (value.scene_id, now),
            ).fetchall()
            for row in expired:
                try:
                    record = SceneWorkingCopy.model_validate_json(row["value_json"])
                except ValidationError:
                    connection.execute(
                        "UPDATE scene_working_copies SET state = 'expired', updated_at = ? WHERE id = ?",
                        (now, row["id"]),
                    )
                    continue
                record = record.model_copy(
                    update={"state": "expired", "updated_at": now}
                )
                connection.execute(
                    """UPDATE scene_working_copies
                       SET value_json = ?, state = 'expired', updated_at = ? WHERE id = ?""",
                    (record.model_dump_json(), now, record.id),
                )
            active = connection.execute(
                """SELECT id FROM scene_working_copies
                   WHERE scene_id = ? AND state = 'active' LIMIT 1""",
                (value.scene_id,),
            ).fetchone()
            if active is not None:
                raise SceneError("scene_working_locked", "scene already has an active writer")
            connection.execute(
                """INSERT INTO scene_working_copies
                   (id, scene_id, owner, base_revision_id, runtime_id, value_json, state,
                    expires_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    value.id,
                    value.scene_id,
                    owner,
                    value.base_revision_id,
                    value.runtime_id,
                    value.model_dump_json(),
                    value.state,
                    value.expires_at,
                    value.created_at,
                    value.updated_at,
                ),
            )
        self._notify_session("scenes")
        return value

    def get_scene_working_copy(self, owner: str, working_id: str) -> SceneWorkingCopy:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT value_json FROM scene_working_copies
                   WHERE id = ? AND owner = ?""",
                (working_id, owner),
            ).fetchone()
        if row is None:
            raise SceneError("scene_working_not_found", "working copy is unavailable")
        try:
            return SceneWorkingCopy.model_validate_json(row["value_json"])
        except ValidationError as exc:
            raise SceneError("scene_working_invalid", "working copy is unreadable") from exc

    def renew_scene_working_copy(
        self, owner: str, value: SceneWorkingCopy, *, now: str
    ) -> SceneWorkingCopy:
        with self._lock, self._connect() as connection:
            current = connection.execute(
                "SELECT owner, state, expires_at FROM scene_working_copies WHERE id = ?",
                (value.id,),
            ).fetchone()
            if current is None or current["owner"] != owner:
                raise SceneError("scene_working_not_found", "working copy is unavailable")
            if current["state"] != "active" or current["expires_at"] <= now:
                raise SceneError("scene_working_expired", "working copy lease expired")
            cursor = connection.execute(
                """UPDATE scene_working_copies
                   SET value_json = ?, expires_at = ?, updated_at = ?
                   WHERE id = ? AND owner = ? AND state = 'active' AND expires_at > ?""",
                (
                    value.model_dump_json(),
                    value.expires_at,
                    value.updated_at,
                    value.id,
                    owner,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                raise SceneError("scene_working_expired", "working copy lease expired")
        self._notify_session("scenes")
        return value

    def finish_scene_working_copy(
        self, owner: str, working_id: str, state: str, *, now: str
    ) -> SceneWorkingCopy:
        if state not in {"released", "committed", "recovery"}:
            raise ValueError("working copy terminal state is invalid")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """SELECT owner, state, value_json FROM scene_working_copies
                   WHERE id = ?""",
                (working_id,),
            ).fetchone()
            if row is None or row["owner"] != owner:
                raise SceneError("scene_working_not_found", "working copy is unavailable")
            if row["state"] != "active":
                raise SceneError("scene_working_not_active", "working copy is not active")
            try:
                current = SceneWorkingCopy.model_validate_json(row["value_json"])
            except ValidationError as exc:
                raise SceneError("scene_working_invalid", "working copy is unreadable") from exc
            value = current.model_copy(update={"state": state, "updated_at": now})
            connection.execute(
                """UPDATE scene_working_copies SET value_json = ?, state = ?, updated_at = ?
                   WHERE id = ?""",
                (value.model_dump_json(), state, now, working_id),
            )
        self._notify_session("scenes")
        return value

    def retire_scene_recovery(self, owner: str, working_id: str, *, now: str) -> SceneWorkingCopy:
        """Mark one consumed recovery candidate released without touching its bytes."""
        owner = validate_scene_owner(owner)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """SELECT owner, state, value_json FROM scene_working_copies
                   WHERE id = ?""",
                (working_id,),
            ).fetchone()
            if row is None or row["owner"] != owner:
                raise SceneError("scene_working_not_found", "working copy is unavailable")
            if row["state"] != "recovery":
                raise SceneError("scene_recovery_unavailable", "recovery candidate is unavailable")
            try:
                current = SceneWorkingCopy.model_validate_json(row["value_json"])
            except ValidationError as exc:
                raise SceneError("scene_working_invalid", "working copy is unreadable") from exc
            value = current.model_copy(update={"state": "released", "updated_at": now})
            connection.execute(
                """UPDATE scene_working_copies SET value_json = ?, state = 'released', updated_at = ?
                   WHERE id = ?""",
                (value.model_dump_json(), now, working_id),
            )
        self._notify_session("scenes")
        return value

    def list_scene_working_copies(self, owner: str) -> list[SceneWorkingCopy]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM scene_working_copies WHERE owner = ?
                   ORDER BY updated_at DESC LIMIT 100""",
                (owner,),
            ).fetchall()
        return readable_rows(rows, SceneWorkingCopy, "value_json", kind="scene working copy")

    def expire_scene_working_copies(self, now: str) -> int:
        changed = 0
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """SELECT id, value_json FROM scene_working_copies
                   WHERE state = 'active' AND expires_at <= ?""",
                (now,),
            ).fetchall()
            for row in rows:
                try:
                    current = SceneWorkingCopy.model_validate_json(row["value_json"])
                    value_json = current.model_copy(
                        update={"state": "expired", "updated_at": now}
                    ).model_dump_json()
                except ValidationError:
                    value_json = row["value_json"]
                connection.execute(
                    """UPDATE scene_working_copies
                       SET value_json = ?, state = 'expired', updated_at = ? WHERE id = ?""",
                    (value_json, now, row["id"]),
                )
                changed += 1
        if changed:
            self._notify_session("scenes")
        return changed

    def get_preferences(self, subject: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT values_json FROM preferences WHERE subject = ?", (subject,)
            ).fetchone()
        return json.loads(row["values_json"]) if row else {}

    def set_preferences(self, subject: str, values: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps(values, ensure_ascii=False)
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO preferences (subject, values_json, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(subject) DO UPDATE SET values_json = excluded.values_json,
                   updated_at = excluded.updated_at""",
                (subject, payload, utc_now()),
            )
        self._notify_session("preferences")
        return values

    def create_model_operation(
        self,
        model_id: str,
        action: ModelOperationAction,
        *,
        bytes_total: int,
    ) -> ModelOperation:
        now = utc_now()
        operation_id = f"modelop_{uuid.uuid4().hex}"
        with self._lock, self._connect() as connection:
            active = connection.execute(
                """SELECT id FROM model_operations WHERE model_id = ?
                   AND state NOT IN (?, ?, ?) LIMIT 1""",
                (
                    model_id,
                    ModelOperationState.READY,
                    ModelOperationState.FAILED,
                    ModelOperationState.CANCELED,
                ),
            ).fetchone()
            if active is not None:
                raise ValueError("a model operation is already active")
            connection.execute(
                """INSERT INTO model_operations
                   (id, model_id, action, state, bytes_total, bytes_done, error_code,
                    error_message, host_job_id, result_json, cancel_requested, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 0, NULL, NULL, NULL, NULL, 0, ?, ?)""",
                (operation_id, model_id, action, ModelOperationState.QUEUED, bytes_total, now, now),
            )
        return self._notify_model_operation(self.get_model_operation(operation_id))

    def create_blender_web_session(self, owner: str, value: BlenderWebSession) -> BlenderWebSession:
        owner = validate_scene_owner(owner)
        if value.state != BlenderSessionState.QUEUED:
            raise ValueError("new Blender web session must be queued")
        active = tuple(state.value for state in ACTIVE_BLENDER_SESSION_STATES)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            scene = connection.execute(
                "SELECT owner FROM scene_documents WHERE id = ?", (value.scene_id,)
            ).fetchone()
            if scene is None or scene["owner"] != owner:
                raise SceneError("scene_not_found", "scene is unavailable")
            existing = connection.execute(
                f"""SELECT id FROM blender_web_sessions
                    WHERE state IN ({','.join('?' * len(active))}) LIMIT 1""",
                active,
            ).fetchone()
            if existing is not None:
                raise SceneError("blender_session_busy", "another Blender session is active")
            connection.execute(
                """INSERT INTO blender_web_sessions
                   (id, owner, scene_id, runtime_id, state, value_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    value.id, owner, value.scene_id, value.runtime_id, value.state,
                    value.model_dump_json(), value.created_at, value.updated_at,
                ),
            )
        self._notify_session("blender_sessions")
        return value

    def get_blender_web_session(self, owner: str, session_id: str) -> BlenderWebSession:
        owner = validate_scene_owner(owner)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM blender_web_sessions WHERE id = ? AND owner = ?",
                (session_id, owner),
            ).fetchone()
        if row is None:
            raise SceneError("blender_session_not_found", "Blender session is unavailable")
        try:
            return BlenderWebSession.model_validate_json(row["value_json"])
        except ValidationError as exc:
            raise SceneError("blender_session_invalid", "Blender session is unreadable") from exc

    def list_blender_web_sessions(self, owner: str, limit: int = 20) -> list[BlenderWebSession]:
        owner = validate_scene_owner(owner)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM blender_web_sessions WHERE owner = ?
                   ORDER BY updated_at DESC LIMIT ?""",
                (owner, max(1, min(100, limit))),
            ).fetchall()
        return readable_rows(rows, BlenderWebSession, "value_json", kind="Blender web session")

    def list_active_blender_web_sessions(self) -> list[tuple[str, BlenderWebSession]]:
        active = tuple(state.value for state in ACTIVE_BLENDER_SESSION_STATES)
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT owner, value_json FROM blender_web_sessions
                    WHERE state IN ({','.join('?' * len(active))}) ORDER BY created_at""",
                active,
            ).fetchall()
        values: list[tuple[str, BlenderWebSession]] = []
        for row in rows:
            try:
                values.append((str(row["owner"]), BlenderWebSession.model_validate_json(row["value_json"])))
            except ValidationError:
                logger.warning("skipping unreadable Blender web session record")
        return values

    def update_blender_web_session(
        self,
        owner: str,
        value: BlenderWebSession,
    ) -> BlenderWebSession:
        owner = validate_scene_owner(owner)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE blender_web_sessions
                   SET runtime_id = ?, state = ?, value_json = ?, updated_at = ?
                   WHERE id = ? AND owner = ?""",
                (
                    value.runtime_id, value.state, value.model_dump_json(), value.updated_at,
                    value.id, owner,
                ),
            )
            if cursor.rowcount != 1:
                raise SceneError("blender_session_not_found", "Blender session is unavailable")
        self._notify_session("blender_sessions")
        return value

    def create_blender_runtime_operation(
        self,
        runtime_id: str,
        version: str,
        action: BlenderRuntimeOperationAction,
        *,
        bytes_total: int,
        result: dict[str, Any] | None = None,
        host_owner: str | None = None,
    ) -> BlenderRuntimeOperation:
        if host_owner is not None:
            host_owner = validate_scene_owner(host_owner)
        now = utc_now()
        operation_id = f"blenderop_{uuid.uuid4().hex}"
        terminal = tuple(state.value for state in TERMINAL_BLENDER_RUNTIME_OPERATION_STATES)
        with self._lock, self._connect() as connection:
            active = connection.execute(
                f"""SELECT id FROM blender_runtime_operations WHERE runtime_id = ?
                    AND (state NOT IN ({','.join('?' * len(terminal))})
                         OR (publication_json IS NOT NULL
                             AND json_extract(publication_json, '$.phase') NOT IN ('committed', 'rolled_back'))) LIMIT 1""",
                (runtime_id, *terminal),
            ).fetchone()
            if active is not None:
                raise ValueError("a Blender runtime operation is already active")
            connection.execute(
                """INSERT INTO blender_runtime_operations
                   (id, runtime_id, version, action, state, bytes_total, bytes_done,
                    error_code, error_message, result_json, cancel_requested, created_at, updated_at,
                    host_owner)
                   VALUES (?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?, 0, ?, ?, ?)""",
                (
                    operation_id, runtime_id, version, action,
                    BlenderRuntimeOperationState.QUEUED, bytes_total,
                    json.dumps(result, ensure_ascii=False, separators=(",", ":"))
                    if result is not None else None,
                    now, now, host_owner,
                ),
            )
        operation = self.get_blender_runtime_operation(operation_id)
        self._notify_session("blender_runtime")
        return operation

    def get_blender_runtime_operation(self, operation_id: str) -> BlenderRuntimeOperation:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,)
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return self._blender_runtime_operation(row)

    def list_blender_runtime_operations(self, limit: int = 50) -> list[BlenderRuntimeOperation]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM blender_runtime_operations ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._blender_runtime_operation(row) for row in rows]

    def resumable_blender_runtime_operation_ids(self) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id FROM blender_runtime_operations
                   WHERE state = ? AND cancel_requested = 0 AND host_owner IS NULL
                   ORDER BY created_at""",
                (BlenderRuntimeOperationState.QUEUED,),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def update_blender_runtime_operation(
        self,
        operation_id: str,
        *,
        state: BlenderRuntimeOperationState | None = None,
        bytes_done: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> BlenderRuntimeOperation:
        values: dict[str, Any] = {"updated_at": utc_now()}
        if state is not None:
            values["state"] = state
        if bytes_done is not None:
            values["bytes_done"] = bytes_done
        values["error_code"] = error_code
        values["error_message"] = error_message
        if result is not None:
            values["result_json"] = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._connect() as connection:
            previous = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,)
            ).fetchone()
            if previous is None:
                raise KeyError(operation_id)
            if previous["host_terminal_json"] is not None:
                raise ValueError("Host setup terminal outcome is immutable")
            if previous["publication_json"] is not None:
                raise ValueError("Runtime publication requires its dedicated completion path")
            if previous["cancel_requested"] and previous["error_code"] == "host_context_lost":
                values["error_code"] = previous["error_code"]
                values["error_message"] = previous["error_message"]
            cursor = connection.execute(
                f"UPDATE blender_runtime_operations SET {assignments} WHERE id = ?",  # noqa: S608
                (*values.values(), operation_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(operation_id)
            self._journal_blender_terminal(connection, connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,)
            ).fetchone())
        operation = self.get_blender_runtime_operation(operation_id)
        self._notify_session("blender_runtime")
        return operation

    def request_blender_runtime_operation_cancel(
        self, operation_id: str
    ) -> BlenderRuntimeOperation:
        terminal = {state.value for state in TERMINAL_BLENDER_RUNTIME_OPERATION_STATES}
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if self._record_blender_publication_stop(connection, row, "cancel"):
                pass
            elif row["state"] not in terminal:
                if row["state"] == BlenderRuntimeOperationState.QUEUED:
                    connection.execute(
                        """UPDATE blender_runtime_operations
                           SET cancel_requested = 1, state = ?, updated_at = ? WHERE id = ?""",
                        (BlenderRuntimeOperationState.CANCELED, utc_now(), operation_id),
                    )
                else:
                    connection.execute(
                        """UPDATE blender_runtime_operations
                           SET cancel_requested = 1, updated_at = ? WHERE id = ?""",
                        (utc_now(), operation_id),
                    )
            self._journal_blender_terminal(connection, connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,)
            ).fetchone())
        operation = self.get_blender_runtime_operation(operation_id)
        self._notify_session("blender_runtime")
        return operation

    def blender_runtime_operation_cancel_requested(self, operation_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT cancel_requested FROM blender_runtime_operations WHERE id = ?",
                (operation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return bool(row["cancel_requested"])

    @staticmethod
    def _journal_blender_terminal(connection: sqlite3.Connection, row: sqlite3.Row) -> None:
        """Persist an outcome atomically with local completion; never persist runtime paths."""
        statuses = {"ready": "succeeded", "failed": "failed", "canceled": "canceled"}
        if row["publication_json"] is not None:
            if PublicationJournal.model_validate_json(row["publication_json"]).phase not in {"committed", "rolled_back"}:
                return
        if (row["host_job_id"] is None or row["host_terminal_json"] is not None
                or row["state"] not in statuses):
            return
        payload: dict[str, Any] = {
            "status": statuses[row["state"]],
            "result": {"operation_id": row["id"], "runtime_id": row["runtime_id"],
                       "state": row["state"]},
        }
        if row["state"] == "failed":
            payload["error"] = "Blender setup failed; inspect the local operation"
        connection.execute(
            "UPDATE blender_runtime_operations SET host_terminal_json = ? WHERE id = ?",
            (json.dumps(payload, separators=(",", ":")), row["id"]),
        )

    def blender_runtime_host_journal(self, operation_id: str, owner: str) -> dict[str, Any]:
        """Internal owner-scoped journal, not the public operation response."""
        owner = validate_scene_owner(owner)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ? AND host_owner = ?",
                (operation_id, owner),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return {
            "host_job_id": row["host_job_id"],
            "terminal": json.loads(row["host_terminal_json"]) if row["host_terminal_json"] else None,
            "sent": bool(row["host_terminal_sent"]),
            "reconciliation": json.loads(row["host_terminal_reconciliation_json"])
            if row["host_terminal_reconciliation_json"] else None,
        }

    def blender_runtime_operation_notices(self, owner: str | None) -> dict[str, list[str]]:
        """Worker-only, owner-scoped workspace projection; no private identities."""
        if owner is not None:
            owner = validate_scene_owner(owner)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id, publication_json, result_json, host_terminal_json,
                   host_terminal_sent, host_terminal_reconciliation_json
                   FROM blender_runtime_operations WHERE host_owner IS ?
                   ORDER BY created_at DESC LIMIT 50""", (owner,),
            ).fetchall()
        result: dict[str, list[str]] = {}
        for row in rows:
            notices: list[str] = []
            if row["publication_json"]:
                publication = PublicationJournal.model_validate_json(row["publication_json"])
                phase_notice = {"committing": "publication_in_progress",
                                "recovery_required": "publication_recovery_required",
                                "rolled_back": "publication_rolled_back"}.get(publication.phase)
                if phase_notice:
                    notices.append(phase_notice)
                elif json.loads(row["result_json"] or "{}").get("publication_recovered") is True:
                    notices.append("publication_recovered")
                notices.extend("late_cancel" if stop == "cancel" else "late_context_lost"
                               for stop in publication.stop_requests)
            if row["host_terminal_json"] and not row["host_terminal_sent"]:
                notices.append("host_mismatch" if row["host_terminal_reconciliation_json"] else "host_pending")
            if notices:
                result[str(row["id"])] = notices
        return result

    def check_blender_runtime_operation_owner(self, operation_id: str, owner: str | None) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT host_owner FROM blender_runtime_operations WHERE id = ?", (operation_id,)
            ).fetchone()
        if row is None or row["host_owner"] != owner:
            raise KeyError(operation_id)

    def abort_blender_runtime_host_operation(self, operation_id: str, owner: str) -> None:
        """Signal a lost-authentication stop without claiming the runner has exited."""
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None or row["host_owner"] != owner:
                raise KeyError(operation_id)
            before_changes = connection.total_changes
            if not self._record_blender_publication_stop(connection, row, "host_context_lost"):
                connection.execute(
                    """UPDATE blender_runtime_operations SET cancel_requested = 1,
                       error_code = 'host_context_lost',
                       error_message = 'Host setup authorization or execution context was lost', updated_at = ?
                       WHERE id = ? AND state NOT IN ('ready', 'failed', 'canceled')""",
                    (utc_now(), operation_id),
                )
            changed = connection.total_changes > before_changes
        if changed:
            self._notify_session("blender_runtime")

    @staticmethod
    def _record_blender_publication_stop(
        connection: sqlite3.Connection, row: sqlite3.Row, reason: str,
    ) -> bool:
        if row["publication_json"] is None:
            return False
        publication = PublicationJournal.model_validate_json(row["publication_json"])
        if publication.phase in {"committed", "rolled_back"}:
            return True  # The completed outcome stays immutable.
        if reason not in {"cancel", "host_context_lost"}:
            raise ValueError("Invalid publication stop reason")
        if reason not in publication.stop_requests:
            publication = PublicationJournal.model_validate({
                **publication.model_dump(), "stop_requests": [*publication.stop_requests, reason],
            })
            connection.execute(
                "UPDATE blender_runtime_operations SET publication_json = ?, updated_at = ? WHERE id = ?",
                (publication.model_dump_json(), utc_now(), row["id"]),
            )
        return True

    def begin_blender_publication(
        self, operation_id: str, identity: PublicationIdentity,
    ) -> PublicationJournal:
        """Call off-loop, after registry lock acquisition and before publication.

        BEGIN IMMEDIATE arbitrates against stops even through another Store
        connection. This records intent, not proof that filesystem I/O succeeded.
        """
        identity = PublicationIdentity.model_validate(identity.model_dump())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if (row["runtime_id"], row["version"], row["action"]) != (
                    identity.runtime_id, identity.version, identity.action):
                raise ValueError("Publication identity does not match the operation")
            if row["publication_json"] is not None:
                previous = PublicationJournal.model_validate_json(row["publication_json"])
                if previous.identity != identity or previous.phase != "committing":
                    raise ValueError("Publication identity or phase cannot be replaced")
                return previous
            if (row["state"] != "probing" or row["cancel_requested"] or row["error_code"]
                    or row["host_terminal_json"] is not None):
                raise ValueError("Stopped or unprepared operation cannot start publication")
            publication = PublicationJournal(phase="committing", identity=identity, started_at=utc_now())
            connection.execute(
                "UPDATE blender_runtime_operations SET publication_json = ?, updated_at = ? WHERE id = ?",
                (publication.model_dump_json(), utc_now(), operation_id),
            )
        self._notify_session("blender_runtime")
        return publication

    def blender_publication(self, operation_id: str) -> PublicationJournal | None:
        """Internal journal; never include it in the public operation schema."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT publication_json FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return PublicationJournal.model_validate_json(row["publication_json"]) if row["publication_json"] else None

    def blender_publication_high_watermark(self) -> int:
        """Bound one startup sweep; never chase operations created afterwards."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(rowid), 0) AS last FROM blender_runtime_operations WHERE publication_json IS NOT NULL",
            ).fetchone()
        return int(row["last"])

    def blender_publication_startup_batch(self, after: int, through: int) -> list[tuple[int, str]]:
        """Private paginated maintenance, excluding live committing operations."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT rowid AS cursor, id FROM blender_runtime_operations
                   WHERE rowid > ? AND rowid <= ? AND publication_json IS NOT NULL
                     AND json_extract(publication_json, '$.phase') IN ('recovery_required', 'committed', 'rolled_back')
                   ORDER BY rowid LIMIT 50""", (after, through),
            ).fetchall()
        return [(int(row["cursor"]), str(row["id"])) for row in rows]

    def complete_blender_publication(
        self, operation_id: str, identity: PublicationIdentity, result: dict[str, Any],
    ) -> BlenderRuntimeOperation:
        """Persist verified live publication and its Host outbox together.

        The caller must verify the actual runtime before calling. Recovery of an
        uncertain interrupted commit requires a separate verification path.
        """
        return self._complete_blender_publication(operation_id, identity, result, recovery=False)

    def require_blender_publication_recovery(self, operation_id: str) -> None:
        """Quarantine uncertain I/O without fabricating a Host terminal outcome."""
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT publication_json FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["publication_json"] is None:
                raise ValueError("Publication was not started")
            publication = PublicationJournal.model_validate_json(row["publication_json"])
            if publication.phase in {"committed", "rolled_back"}:
                return
            publication.phase = "recovery_required"
            connection.execute(
                """UPDATE blender_runtime_operations SET publication_json = ?, state = 'failed',
                   error_code = 'blender_publication_recovery_required',
                   error_message = 'Runtime publication requires identity verification', updated_at = ?
                   WHERE id = ?""",
                (publication.model_dump_json(), utc_now(), operation_id),
            )
        self._notify_session("blender_runtime")

    def recover_blender_publication(
        self, operation_id: str, identity: PublicationIdentity, result: dict[str, Any],
    ) -> BlenderRuntimeOperation:
        """For the identity-verifying recovery adapter, not normal completion."""
        return self._complete_blender_publication(operation_id, identity, result, recovery=True)

    def rollback_blender_publication(
        self, operation_id: str, identity: PublicationIdentity,
    ) -> BlenderRuntimeOperation:
        """Called only after verifying the unpublished filesystem/registry state."""
        identity = PublicationIdentity.model_validate(identity.model_dump())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["publication_json"] is None:
                raise ValueError("Publication was not started")
            publication = PublicationJournal.model_validate_json(row["publication_json"])
            if publication.identity != identity:
                raise ValueError("Publication rollback identity mismatch")
            if publication.phase == "rolled_back":
                return self.get_blender_runtime_operation(operation_id)
            if publication.phase != "recovery_required" or row["host_terminal_json"] is not None:
                raise ValueError("Publication is not awaiting rollback")
            lost = "host_context_lost" in publication.stop_requests
            canceled = "cancel" in publication.stop_requests and not lost
            state = "canceled" if canceled else "failed"
            code = "host_context_lost" if lost else (None if canceled else "blender_publication_rolled_back")
            publication.phase = "rolled_back"
            publication.completed_at = utc_now()
            result = {"runtime_id": identity.runtime_id, "version": identity.version,
                "publication_rolled_back": True, "publication_stop_requests": publication.stop_requests}
            connection.execute(
                """UPDATE blender_runtime_operations SET publication_json = ?, state = ?,
                   error_code = ?, error_message = ?, result_json = ?, updated_at = ? WHERE id = ?""",
                (publication.model_dump_json(), state, code,
                 None if canceled else "Runtime publication was rolled back; previous registration was preserved",
                 json.dumps(result, separators=(",", ":")), utc_now(), operation_id),
            )
            self._journal_blender_terminal(connection, connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone())
        self._notify_session("blender_runtime")
        return self.get_blender_runtime_operation(operation_id)

    def _complete_blender_publication(
        self, operation_id: str, identity: PublicationIdentity, result: dict[str, Any], *, recovery: bool,
    ) -> BlenderRuntimeOperation:
        identity = PublicationIdentity.model_validate(identity.model_dump())
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["publication_json"] is None:
                raise ValueError("Publication was not started")
            publication = PublicationJournal.model_validate_json(row["publication_json"])
            committed_result = {**result, "publication_stop_requests": publication.stop_requests}
            if (publication.identity == identity and publication.phase == "committed"
                    and json.loads(row["result_json"]) == committed_result):
                return self.get_blender_runtime_operation(operation_id)
            expected_phase = "recovery_required" if recovery else "committing"
            if publication.identity != identity or publication.phase != expected_phase:
                raise ValueError("Publication completion identity or phase mismatch")
            if row["host_terminal_json"] is not None or row["cancel_requested"]:
                raise ValueError("Publication state is inconsistent")
            publication.phase = "committed"
            publication.completed_at = utc_now()
            connection.execute(
                """UPDATE blender_runtime_operations SET publication_json = ?, state = 'ready',
                   bytes_done = bytes_total, error_code = NULL, error_message = NULL,
                   result_json = ?, updated_at = ? WHERE id = ?""",
                (publication.model_dump_json(), json.dumps(committed_result, separators=(",", ":")),
                 utc_now(), operation_id),
            )
            self._journal_blender_terminal(connection, connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ?", (operation_id,),
            ).fetchone())
        self._notify_session("blender_runtime")
        return self.get_blender_runtime_operation(operation_id)

    def pending_blender_runtime_host_terminals(self, owner: str) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id FROM blender_runtime_operations WHERE host_owner = ?
                   AND host_terminal_json IS NOT NULL AND host_terminal_sent = 0
                   ORDER BY created_at LIMIT 50""", (validate_scene_owner(owner),),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def bind_blender_runtime_host_job(self, operation_id: str, owner: str, host_job_id: str) -> None:
        """Bind only a reserved queued operation; callers supply a verified Host child."""
        owner = validate_scene_owner(owner)
        if (not isinstance(host_job_id, str) or not 1 <= len(host_job_id) <= 128
                or any(not (char.isascii() and (char.isalnum() or char in "_-"))
                       for char in host_job_id)):
            raise ValueError("invalid Host job ID")
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ? AND host_owner = ?",
                (operation_id, owner),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["host_job_id"] == host_job_id:
                return
            if row["host_job_id"] is not None or row["state"] != "queued" or row["cancel_requested"]:
                raise ValueError("Host job binding is unavailable or already fixed")
            connection.execute(
                "UPDATE blender_runtime_operations SET host_job_id = ?, updated_at = ? WHERE id = ?",
                (host_job_id, utc_now(), operation_id),
            )

    def reconcile_blender_runtime_terminal(
        self, operation_id: str, owner: str, receipt: dict[str, Any],
    ) -> bool:
        """Record a validated Host receipt; mismatched terminal outcomes remain unsent."""
        owner = validate_scene_owner(owner)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM blender_runtime_operations WHERE id = ? AND host_owner = ?",
                (operation_id, owner),
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if (row["host_terminal_json"] is None
                    or receipt.get("host_job_id") != row["host_job_id"]
                    or receipt.get("disposition") not in {"applied", "already_terminal"}
                    or receipt.get("status") not in {"succeeded", "failed", "canceled", "interrupted"}
                    or type(receipt.get("terminal_matches")) is not bool):
                raise ValueError("invalid Host terminal receipt")
            payload = json.loads(row["host_terminal_json"])
            matched = receipt["terminal_matches"] is True and receipt["status"] == payload["status"]
            safe_receipt = {key: receipt[key] for key in
                            ("host_job_id", "status", "disposition", "terminal_matches")}
            encoded_receipt = json.dumps(safe_receipt, separators=(",", ":"))
            changed = not row["host_terminal_sent"] and (
                bool(row["host_terminal_sent"]) != matched
                or row["host_terminal_reconciliation_json"] != encoded_receipt)
            if changed:
                connection.execute(
                    """UPDATE blender_runtime_operations SET host_terminal_sent = ?,
                       host_terminal_reconciliation_json = ? WHERE id = ?""",
                    (int(matched), encoded_receipt, operation_id),
                )
            sent = bool(row["host_terminal_sent"]) or matched
        if changed:
            self._notify_session("blender_runtime")
        return sent

    def get_model_operation(self, operation_id: str) -> ModelOperation:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM model_operations WHERE id = ?", (operation_id,)
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return self._model_operation(row)

    def list_model_operations(self, limit: int = 100) -> list[ModelOperation]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM model_operations ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._model_operation(row) for row in rows]

    def clear_finished_model_operations(self) -> int:
        """Drop the settled rows so the download list is only what still matters.

        Running rows are kept whatever the caller asks: forgetting an operation
        that is still writing to disk would leave a download nobody can cancel.
        """
        with self._lock, self._connect() as connection:
            settled = sorted(state.value for state in TERMINAL_MODEL_OPERATION_STATES)
            cursor = connection.execute(
                f"DELETE FROM model_operations WHERE state IN ({','.join('?' * len(settled))})",
                settled,
            )
        return int(cursor.rowcount or 0)

    def resumable_model_operation_ids(self) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id FROM model_operations WHERE state = ? AND action != ?
                   AND cancel_requested = 0
                   ORDER BY created_at""",
                (ModelOperationState.QUEUED, ModelOperationAction.EVALUATE),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def update_model_operation(
        self,
        operation_id: str,
        *,
        state: ModelOperationState | None = None,
        bytes_done: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        host_job_id: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> ModelOperation:
        values: dict[str, Any] = {"updated_at": utc_now()}
        if state is not None:
            values["state"] = state
        if bytes_done is not None:
            values["bytes_done"] = bytes_done
        values["error_code"] = error_code
        values["error_message"] = error_message
        if host_job_id is not None:
            values["host_job_id"] = host_job_id
        if result is not None:
            values["result_json"] = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        assignments = ", ".join(f"{name} = ?" for name in values)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE model_operations SET {assignments} WHERE id = ?",  # noqa: S608 - fixed columns
                (*values.values(), operation_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(operation_id)
        return self._notify_model_operation(self.get_model_operation(operation_id))

    def request_model_operation_cancel(self, operation_id: str) -> ModelOperation:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT state FROM model_operations WHERE id = ?", (operation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(operation_id)
            if row["state"] not in {state.value for state in TERMINAL_MODEL_OPERATION_STATES}:
                # まだ順番を待っているだけなら、止めるものが無い。旗を立てても
                # 走り出すまで誰も見ないので、押しても何も起きないように見える
                # （実測: cancel_requested=1 のまま queued で止まっていた）。
                # 走っていないものは、その場で終わらせる。
                if row["state"] == ModelOperationState.QUEUED:
                    connection.execute(
                        """UPDATE model_operations SET cancel_requested = 1, state = ?,
                           updated_at = ? WHERE id = ?""",
                        (ModelOperationState.CANCELED, utc_now(), operation_id),
                    )
                else:
                    connection.execute(
                        "UPDATE model_operations SET cancel_requested = 1, updated_at = ? WHERE id = ?",
                        (utc_now(), operation_id),
                    )
        return self._notify_model_operation(self.get_model_operation(operation_id))

    def model_operation_cancel_requested(self, operation_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT cancel_requested FROM model_operations WHERE id = ?", (operation_id,)
            ).fetchone()
        if row is None:
            raise KeyError(operation_id)
        return bool(row["cancel_requested"])

    def create_reference_collection(self, value: ReferenceCollectionInput) -> ReferenceCollection:
        for asset_id in value.asset_ids:
            self.get_asset(asset_id)
        now = utc_now()
        result = ReferenceCollection(
            id=f"refs_{uuid.uuid4().hex}",
            created_at=now,
            updated_at=now,
            **value.model_dump(),
        )
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO reference_collections (id, value_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (result.id, result.model_dump_json(), now, now),
            )
        self._notify_session("reference_collections")
        return result

    def get_reference_collection(self, collection_id: str) -> ReferenceCollection:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM reference_collections WHERE id = ?", (collection_id,)
            ).fetchone()
        if row is None:
            raise KeyError(collection_id)
        return ReferenceCollection.model_validate_json(row["value_json"])

    def list_reference_collections(self) -> list[ReferenceCollection]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT value_json FROM reference_collections ORDER BY created_at DESC"
            ).fetchall()
        return readable_rows(rows, ReferenceCollection, "value_json", kind="reference collection")

    def delete_reference_collection(self, collection_id: str) -> None:
        if any(item.reference_collection_id == collection_id for item in self.list_profiles()):
            raise ValueError("reference collection is used by a profile")
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM reference_collections WHERE id = ?", (collection_id,))
            if cursor.rowcount != 1:
                raise KeyError(collection_id)
        self._notify_session("reference_collections")

    def create_profile(self, value: ProfileInput) -> Profile:
        if value.reference_collection_id is not None:
            self.get_reference_collection(value.reference_collection_id)
        now = utc_now()
        result = Profile(
            id=f"{value.kind}_{uuid.uuid4().hex}",
            created_at=now,
            updated_at=now,
            **value.model_dump(),
        )
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO profiles (id, value_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (result.id, result.model_dump_json(), now, now),
            )
        self._notify_session("profiles")
        return result

    def get_profile(self, profile_id: str) -> Profile:
        with self._connect() as connection:
            row = connection.execute("SELECT value_json FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if row is None:
            raise KeyError(profile_id)
        return Profile.model_validate_json(row["value_json"])

    def list_profiles(self) -> list[Profile]:
        with self._connect() as connection:
            rows = connection.execute("SELECT value_json FROM profiles ORDER BY created_at DESC").fetchall()
        return readable_rows(rows, Profile, "value_json", kind="profile")

    def delete_profile(self, profile_id: str) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
            if cursor.rowcount != 1:
                raise KeyError(profile_id)
        self._notify_session("profiles")

    def create_creative_batch(self, value: CreativeBatchRecord) -> CreativeBatchRecord:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO creative_batches (id, value_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (value.id, value.model_dump_json(), value.created_at, value.updated_at),
            )
        self._notify_session("creative_batches")
        return value

    def update_creative_batch(self, value: CreativeBatchRecord) -> CreativeBatchRecord:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE creative_batches SET value_json = ?, updated_at = ? WHERE id = ?",
                (value.model_dump_json(), value.updated_at, value.id),
            )
            if cursor.rowcount != 1:
                raise KeyError(value.id)
        self._notify_session("creative_batches")
        return value

    def get_creative_batch(self, batch_id: str) -> CreativeBatchRecord:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM creative_batches WHERE id = ?", (batch_id,)
            ).fetchone()
        if row is None:
            raise KeyError(batch_id)
        return CreativeBatchRecord.model_validate_json(row["value_json"])

    def list_creative_batches(self, limit: int = 100) -> list[CreativeBatchRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT value_json FROM creative_batches ORDER BY created_at DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()
        return readable_rows(rows, CreativeBatchRecord, "value_json", kind="creative batch")

    def list_view_candidate_batches(self, source_asset_id: str, offset: int = 0) -> list[CreativeBatchRecord]:
        """Search persisted source context before pagination, including cleared Jobs."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT value_json FROM creative_batches
                   WHERE json_extract(value_json, '$.axis') = 'view'
                   AND json_extract(value_json, '$.child_plans[0].view_candidate.source_asset_id') = ?
                   ORDER BY created_at DESC, id DESC LIMIT 11 OFFSET ?""",
                (source_asset_id, offset),
            ).fetchall()
        return readable_rows(rows, CreativeBatchRecord, "value_json", kind="view candidate batch")

    def create_creative_composition(
        self, value: CreativeCompositionRecord
    ) -> CreativeCompositionRecord:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO creative_compositions (id, value_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (value.id, value.model_dump_json(), value.created_at, value.updated_at),
            )
        self._notify_session("creative_compositions")
        return value

    def update_creative_composition(
        self, value: CreativeCompositionRecord
    ) -> CreativeCompositionRecord:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE creative_compositions SET value_json = ?, updated_at = ? WHERE id = ?",
                (value.model_dump_json(), value.updated_at, value.id),
            )
            if cursor.rowcount != 1:
                raise KeyError(value.id)
        self._notify_session("creative_compositions")
        return value

    def get_creative_composition(self, composition_id: str) -> CreativeCompositionRecord:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value_json FROM creative_compositions WHERE id = ?", (composition_id,)
            ).fetchone()
        if row is None:
            raise KeyError(composition_id)
        return CreativeCompositionRecord.model_validate_json(row["value_json"])

    def list_creative_compositions(self, limit: int = 100) -> list[CreativeCompositionRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT value_json FROM creative_compositions ORDER BY created_at DESC LIMIT ?",
                (max(1, min(100, limit)),),
            ).fetchall()
        return readable_rows(rows, CreativeCompositionRecord, "value_json", kind="creative composition")

    def _asset_row(self, asset_id: str) -> sqlite3.Row:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            raise KeyError(asset_id)
        return row

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        request, record_state = Store._job_request(row["request_json"], job_id=str(row["id"]))
        encoded = json.loads(row["error_json"]) if row["error_json"] else None
        error = (_public_stored_error(ErrorDetail.model_validate(encoded), request.operation,
                                      schema=encoded.get("_public_error_schema")) if encoded else None)
        return Job(
            id=row["id"],
            status=row["status"],
            phase=row["phase"],
            progress=row["progress"],
            request=request,
            asset_ids=json.loads(row["asset_ids_json"]),
            error=error,
            record_state=record_state,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _job_request(request_json: str, *, job_id: str) -> tuple[JobRequest, str]:
        """保存済み request を読む。厳格版で読めなければ寛容版へ落とす。

        読み出しで契約境界を再検証すると、加法的に広げた版が書いた行を
        古い版が読めず、1 行の不整合が一覧全体を落とす。行単位で degraded
        にして残し、コレクションごと失わせない。
        """
        try:
            return JobRequest.model_validate_json(request_json), "ok"
        except ValidationError as exc:
            logger.warning(
                "job %s request is not readable by the current contract; "
                "serving it as degraded (%d validation errors)",
                job_id,
                exc.error_count(),
            )
        try:
            return StoredJobRequest.model_validate_json(request_json), "degraded"
        except ValidationError:
            logger.exception("job %s request is unreadable even leniently", job_id)
            return StoredJobRequest(), "degraded"

    @staticmethod
    def _model_operation(row: sqlite3.Row) -> ModelOperation:
        code, message = row["error_code"], row["error_message"]
        if row["action"] == ModelOperationAction.EVALUATE and row["state"] == ModelOperationState.FAILED:
            # Historical evaluators stored raw child diagnostics. Normalize the
            # administrative history view, not the underlying operation record.
            allowed = {
                "host_capability_not_granted", "host_context_lost", "host_unreachable", "host_request_rejected",
                "invalid_host_response", "model_evaluation_failed", "model_evaluation_invalid_output",
                "model_evaluation_timeout", "model_evaluation_unsupported", "model_evaluation_unmeasured",
                "model_not_found", "model_runtime_unavailable", "model_verify_failed", "resource_oom",
                "resource_unavailable", "service_restarted",
            }
            code = code if code in allowed else "model_evaluation_failed"
            message = {
                "resource_oom": "Model evaluation exceeded the available memory",
                "model_evaluation_timeout": "Model evaluation timed out",
                "model_evaluation_unsupported": "This model does not support evaluation",
                "model_evaluation_invalid_output": "Model evaluation produced an invalid result",
                "model_runtime_unavailable": "The model evaluation runtime is unavailable",
                "service_restarted": "Model evaluation was interrupted by restart",
            }.get(code, "Model evaluation did not complete; see its failure code")
        return ModelOperation(
            id=row["id"], model_id=row["model_id"], action=row["action"], state=row["state"],
            bytes_total=row["bytes_total"], bytes_done=row["bytes_done"],
            error_code=code, error_message=message,
            host_job_id=row["host_job_id"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            cancel_requested=bool(row["cancel_requested"]), created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _blender_runtime_operation(row: sqlite3.Row) -> BlenderRuntimeOperation:
        return BlenderRuntimeOperation(
            id=row["id"], runtime_id=row["runtime_id"], version=row["version"],
            action=row["action"], state=row["state"], bytes_total=row["bytes_total"],
            bytes_done=row["bytes_done"], error_code=row["error_code"],
            error_message=row["error_message"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            cancel_requested=bool(row["cancel_requested"]), created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
