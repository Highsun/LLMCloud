"""Published, pinned model entries and immutable task-version lookup."""

from dataclasses import dataclass, replace

from backend.app.services.remote_compute import reject
from trainer.model_cache import MODEL_ID as DEFAULT_MODEL, SECOND_MODEL_ID as SECOND_MODEL


@dataclass(frozen=True)
class ModelEntry:
    id: str
    revision: str | None
    min_memory_mib: int
    max_seq_length: int
    max_batch: int
    max_steps: int
    default: bool = False
    enabled: bool = True
    template_sha256: str | None = None


def catalog(settings):
    return [
        ModelEntry(DEFAULT_MODEL, settings.default_model_revision, settings.compute_default_min_memory_mib,
                   settings.compute_default_max_seq_length, settings.compute_default_max_batch,
                   settings.compute_default_max_steps, default=True,
                   template_sha256=settings.compute_default_template_sha256),
        ModelEntry(SECOND_MODEL, settings.compute_second_revision,
                   settings.compute_second_min_memory_mib, settings.compute_second_max_seq_length,
                   settings.compute_second_max_batch, settings.compute_second_max_steps,
                   enabled=settings.compute_second_enabled, template_sha256=settings.compute_second_template_sha256),
    ]


def historical_entry(settings, model_id, revision):
    return replace(next(entry for entry in catalog(settings) if entry.id == model_id), revision=revision)


def published_entry(settings, model_id, config):
    entry = next((item for item in catalog(settings) if item.id == model_id and item.enabled), None)
    if entry is None:
        raise reject("COMPUTE_UNAVAILABLE", "所选模型尚未发布。", 422)
    if (config.max_seq_length > entry.max_seq_length or config.per_device_train_batch_size > entry.max_batch
            or not set(config.target_modules).issubset({"q_proj", "v_proj"})
            or len(config.target_modules) != len(set(config.target_modules))):
        raise reject("COMPUTE_UNAVAILABLE", "训练参数超出所选模型已验证的限制。", 422)
    return entry
