"""System API DTOs and the compatible TaskCreate import."""

from pydantic import BaseModel

# Preserve the original import used by integrations before task routes exist.
from backend.app.models.task_schemas import TaskCreate  # noqa: F401

SUPPORTED_MODELS = ("Qwen/Qwen2.5-0.5B-Instruct",)


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str
    version: str


class ModelInfo(BaseModel):
    revision: str | None = None
    default: bool | None = None
    enabled: bool | None = None
    min_gpu_memory_mib: int | None = None
    precision: str | None = None
    template_sha256: str | None = None
    max_seq_length: int | None = None
    max_batch: int | None = None
    max_steps: int | None = None
    id: str
    name: str
    description: str
