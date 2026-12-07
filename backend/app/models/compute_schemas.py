"""Wire contracts for outbound GPU agents and account-owned compute."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4

from trainer.contracts import BaseModelId, NonNegativeInt, PositiveInt, Revision, RuntimeOptions, Sha256
from trainer.lora_config import TrainingConfig

PROTOCOL_VERSION = 1
CHUNK_BYTES = 512 * 1024
STREAM_BYTES = 32 * 1024 * 1024
BUNDLE_BYTES = 256 * 1024 * 1024
JSON_BYTES = 64 * 1024

NodeKind = Literal["platform", "personal"]
Precision = Literal["bf16", "fp32"]
Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")]
Secret = Annotated[str, Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")]


class ComputeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlatformTarget(ComputeModel):
    kind: Literal["platform"] = "platform"


class PersonalTarget(ComputeModel):
    kind: Literal["personal"]
    node_id: UUID4


ComputeTarget = Annotated[PlatformTarget | PersonalTarget, Field(discriminator="kind")]


class ExecutionView(ComputeModel):
    target: ComputeTarget
    phase: Literal["queued", "waiting_gpu", "waiting_model", "waiting_storage", "assigned", "training",
                   "disconnected", "uploading", "archiving", "archived", "failed"]
    diagnostic: str | None = None


class EnrollmentRequest(ComputeModel):
    kind: NodeKind
    name: Name


class EnrollmentCode(ComputeModel):
    code: Secret
    expires_at: float


class EnrollAgent(ComputeModel):
    code: Secret


class AgentCredential(ComputeModel):
    node_id: UUID4
    token: Secret


class CachedRevision(ComputeModel):
    model_id: BaseModelId
    revision: Revision
    template_sha256: Sha256 | None = None


class Heartbeat(ComputeModel):
    protocol: int = Field(ge=1, le=65535, strict=True)
    agent_version: Name
    gpu: Name | None = None
    memory_mib: int = Field(default=0, ge=0, le=1_000_000, strict=True)
    precisions: list[Precision] = Field(default_factory=list, max_length=2)
    models: list[CachedRevision] = Field(default_factory=list, max_length=32)
    execution_id: UUID4 | None = None
    phase: Literal["assigned", "training", "uploading"] | None = None


class NodeChange(ComputeModel):
    accepting: bool | None = None
    revoke: bool = False
    rotate: bool = False
    stopped_execution_id: UUID4 | None = None


class StoppedExecution(ComputeModel):
    node_id: UUID4
    execution_id: UUID4
    confirmed_stopped: Literal[True]


class NodeView(ComputeModel):
    id: UUID4
    name: str
    kind: NodeKind
    online: bool
    accepting: bool
    last_seen: float | None
    revoked: bool
    compatible: bool
    inventory: Heartbeat | None
    active_execution_id: UUID4 | None
    active_task_id: UUID4 | None
    can_release: bool


class ComputeOverview(ComputeModel):
    admin: bool
    platform_allowed: bool
    queue_limit: int
    account_queue_limit: int
    account_running_limit: int
    account_queued: int
    account_running: int
    platform_queued: int | None = None
    nodes: list[NodeView]
    central_storage_ready: bool
    platform_online: bool
    platform_ready: list[CachedRevision]


class PlatformAccessChange(ComputeModel):
    allowed: bool = Field(strict=True)


class PlatformUserAccess(PlatformAccessChange):
    id: UUID4
    username: str
    display_name: str | None


class PlatformUserPage(ComputeModel):
    users: list[PlatformUserAccess]
    has_more: bool


class FileDigest(ComputeModel):
    size_bytes: NonNegativeInt
    sha256: Sha256


class StreamAck(ComputeModel):
    next_offset: NonNegativeInt


class TrainingFinish(ComputeModel):
    kind: Literal["training"]
    manifest_sha256: Sha256
    metrics: FileDigest
    log: FileDigest


class FailureFinish(ComputeModel):
    kind: Literal["failure"]
    code: Literal["INVALID_DATASET", "MODEL_NOT_CACHED", "MODEL_LOAD_FAILED",
                  "NO_SUPERVISED_TOKENS", "CUDA_OUT_OF_MEMORY", "TRAINING_FAILED",
                  "ARTIFACT_WRITE_FAILED", "WORKER_INTERRUPTED", "REMOTE_TIMEOUT",
                  "INVALID_ARTIFACT", "INFERENCE_FAILED", "VALIDATION_ERROR"]


class InferenceFinish(ComputeModel):
    kind: Literal["inference"]
    result: dict


class RemoteSnapshot(ComputeModel):
    contract_version: Literal["1.0.0"]
    task_id: UUID4
    dataset_id: UUID4
    dataset_sha256: Sha256
    dataset_size_bytes: PositiveInt
    dataset_row_count: PositiveInt
    base_model: BaseModelId
    model_revision: Revision
    config: TrainingConfig
    runtime: RuntimeOptions


class AgentAssignment(ComputeModel):
    id: UUID4
    kind: Literal["training", "inference"]
    deadline: float
    remaining_seconds: float
    cancelled: bool
    snapshot: RemoteSnapshot
    offsets: dict[Literal["metrics", "log"], NonNegativeInt]
    request: dict | None
    manifest_sha256: Sha256 | None


class AgentExecution(ComputeModel):
    state: Literal["running", "archiving", "finished", "failed"]
    offsets: dict[Literal["metrics", "log"], NonNegativeInt]


class HeartbeatReceipt(ComputeModel):
    accepting: bool
    cancel: bool
    execution_id: UUID4 | None


class FinishReceipt(ComputeModel):
    archived: bool


class AgentFinish(ComputeModel):
    outcome: Annotated[TrainingFinish | FailureFinish | InferenceFinish, Field(discriminator="kind")]
