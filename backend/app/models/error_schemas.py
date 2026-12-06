"""Public error shape shared by the HTTP exception handlers and clients."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, UUID4

from backend.app.core.dataset_contract import MAX_ERROR_DETAILS
from backend.app.core.observability_contract import ObservabilityErrorCode


class ApiErrorCode(StrEnum):
    AUTH_REQUIRED = "AUTH_REQUIRED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    USERNAME_UNAVAILABLE = "USERNAME_UNAVAILABLE"
    AUTH_DISABLED = "AUTH_DISABLED"
    ORIGIN_REJECTED = "ORIGIN_REJECTED"
    AUTH_RATE_LIMITED = "AUTH_RATE_LIMITED"
    INVALID_MULTIPART = "INVALID_MULTIPART"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    UPLOAD_TOO_LARGE = "UPLOAD_TOO_LARGE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_DATASET = "INVALID_DATASET"
    DATASET_NOT_FOUND = "DATASET_NOT_FOUND"
    TASK_NOT_FOUND = "TASK_NOT_FOUND"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
    DISPATCH_FAILED = "DISPATCH_FAILED"
    DISPATCH_UNCERTAIN = "DISPATCH_UNCERTAIN"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"
    DATABASE_UNAVAILABLE = "DATABASE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    HTTP_ERROR = "HTTP_ERROR"
    METRICS_CURSOR_INVALID = ObservabilityErrorCode.METRICS_CURSOR_INVALID.value
    METRICS_CORRUPTED = ObservabilityErrorCode.METRICS_CORRUPTED.value
    METRICS_UNAVAILABLE = ObservabilityErrorCode.METRICS_UNAVAILABLE.value
    LOGS_UNAVAILABLE = ObservabilityErrorCode.LOGS_UNAVAILABLE.value
    ARTIFACT_NOT_READY = ObservabilityErrorCode.ARTIFACT_NOT_READY.value
    INVALID_ARTIFACT = ObservabilityErrorCode.INVALID_ARTIFACT.value
    ARTIFACT_TOO_LARGE = ObservabilityErrorCode.ARTIFACT_TOO_LARGE.value
    DOWNLOAD_BUSY = ObservabilityErrorCode.DOWNLOAD_BUSY.value
    COMPUTE_UNAVAILABLE = "COMPUTE_UNAVAILABLE"
    COMPUTE_CONFLICT = "COMPUTE_CONFLICT"
    COMPUTE_QUOTA = "COMPUTE_QUOTA"


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    loc: list[str | int] = Field(min_length=1)
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    line: int | None = Field(ge=1)
    column: int | None = Field(ge=1)


class ApiError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: ApiErrorCode
    message: str = Field(min_length=1)
    details: list[ErrorDetail] = Field(max_length=MAX_ERROR_DETAILS)
    details_truncated: bool
    request_id: UUID4


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    error: ApiError
