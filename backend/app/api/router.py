from fastapi import APIRouter, Request

from backend.app.models.schemas import HealthResponse, ModelInfo, SUPPORTED_MODELS

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health(request: Request) -> HealthResponse:
    """Liveness only; this endpoint does not probe Redis, GPU or model weights."""
    return HealthResponse(service=request.app.state.settings.app_name, version="0.1.0")


@router.get("/models", response_model=list[ModelInfo], response_model_exclude_none=True, tags=["models"])
def models(request: Request) -> list[ModelInfo]:
    """A model allowlist, not a claim that weights have already been downloaded."""
    settings = request.app.state.settings
    if settings.compute_enabled:
        from backend.app.services.compute_catalog import catalog
        return [ModelInfo(id=item.id, name=item.id.split("/")[-1],
            description="固定版本基础模型。", revision=item.revision, default=item.default,
            enabled=item.enabled, min_gpu_memory_mib=item.min_memory_mib, max_seq_length=item.max_seq_length,
            precision=settings.training_precision, template_sha256=item.template_sha256,
            max_batch=item.max_batch, max_steps=item.max_steps) for item in catalog(settings) if item.enabled]
    return [
        ModelInfo(
            id=model_id,
            name=model_id.split("/")[-1],
            description="MVP 基础模型；权重将在训练环境准备阶段下载。",
        )
        for model_id in SUPPORTED_MODELS
    ]
