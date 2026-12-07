"""Configuration shared by the API and the local worker."""

from functools import lru_cache
from pathlib import Path
import re
from typing import Literal

from pydantic import Field, SecretStr, UUID4, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.app.core.task_contract import DEFAULT_MODEL_REVISION
from trainer.contracts import PositiveInt, Revision, Sha256

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    app_name: str = "LLMCloud"
    app_env: str = "development"
    api_prefix: str = "/api/v1"
    data_dir: Path = PROJECT_ROOT / "data"
    log_dir: Path = PROJECT_ROOT / "logs"
    database_url: str = ""
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    redis_url: str = "redis://127.0.0.1:6379/0"
    celery_result_backend: str = "redis://127.0.0.1:6379/1"
    training_queue: str = "gpu"
    default_model: Literal["Qwen/Qwen2.5-0.5B-Instruct"] = "Qwen/Qwen2.5-0.5B-Instruct"
    default_model_revision: Revision = DEFAULT_MODEL_REVISION
    training_precision: Literal["bf16", "fp32"] = "bf16"
    training_max_steps: PositiveInt | None = None
    task_publish_timeout_seconds: float = Field(default=1.0, gt=0, le=5, allow_inf_nan=False)
    auth_enabled: bool = False
    auth_cookie_secure: bool = False
    auth_session_seconds: int = Field(default=43200, ge=300, le=604800)

    compute_enabled: bool = False
    compute_admin_ids: list[UUID4] = Field(default_factory=list)
    compute_admin_invite: SecretStr | None = None
    compute_platform_user_ids: list[UUID4] = Field(default_factory=list)
    compute_platform_default_allowed: bool | None = None
    compute_queue_limit: int = Field(default=24, ge=1, le=1000)
    compute_account_queue_limit: int = Field(default=3, ge=1, le=100)
    compute_account_running_limit: int = Field(default=1, ge=1, le=16)
    compute_queue_seconds: int = Field(default=86400, ge=1)
    compute_run_seconds: int = Field(default=1800, ge=1)
    compute_heartbeat_timeout_seconds: int = Field(default=30, ge=10)
    compute_min_free_bytes: int = Field(default=512 * 1024**2, ge=0)
    compute_staging_bytes: int = Field(default=8 * 1024**3, ge=320 * 1024**2)
    compute_staging_retention_seconds: int = Field(default=86400, ge=600)
    compute_default_min_memory_mib: int = Field(default=6000, ge=1)
    compute_default_max_seq_length: int = Field(default=512, ge=64, le=2048)
    compute_default_max_batch: int = Field(default=1, ge=1, le=4)
    compute_default_max_steps: int = Field(default=100, ge=1)
    compute_default_template_sha256: Sha256 | None = None
    compute_second_enabled: bool = False
    compute_second_revision: Revision | None = None
    compute_second_template_sha256: Sha256 | None = None
    compute_second_min_memory_mib: int = Field(default=16384, ge=1)
    compute_second_max_seq_length: int = Field(default=512, ge=64, le=2048)
    compute_second_max_batch: int = Field(default=1, ge=1, le=4)
    compute_second_max_steps: int = Field(default=100, ge=1)

    @field_validator("compute_admin_invite")
    @classmethod
    def validate_compute_admin_invite(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not re.fullmatch(r"[0-9a-f]{32}:[0-9]{6}", value.get_secret_value()):
            raise ValueError("Invalid administrator invitation. Use scripts/configure_admin_invite.py")
        return value

    @property
    def admin_registration_invite(self) -> tuple[str, str] | None:
        if self.compute_enabled and self.auth_enabled and self.compute_admin_invite is not None:
            invite_id, code = self.compute_admin_invite.get_secret_value().split(":", 1)
            return invite_id, code
        return None

    @model_validator(mode="after")
    def validate_compute(self):
        if self.compute_enabled and (not self.auth_enabled or not self.resolved_database_url.startswith("sqlite")):
            raise ValueError("Remote compute requires authenticated accounts and SQLite")
        if self.compute_enabled and self.api_prefix != "/api/v1":
            raise ValueError("Remote compute uses the Agent protocol at /api/v1")
        if self.compute_enabled and self.app_env == "production" and not self.auth_cookie_secure:
            raise ValueError("Production remote compute requires secure session cookies")
        if self.compute_second_enabled and not (
                self.compute_enabled and self.compute_second_revision and self.compute_second_template_sha256):
            raise ValueError("Publishing the second model requires its audited revision and template hash")
        return self

    @model_validator(mode="after")
    def require_explicit_account_origins(self):
        if self.auth_enabled and "*" in self.cors_origins:
            raise ValueError("Account mode requires explicit CORS origins")
        return self

    @field_validator("training_max_steps", mode="before")
    @classmethod
    def parse_internal_step_limit(cls, value):
        # Environment variables are text; direct bool/float values stay invalid.
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            return int(value)
        return value

    @field_validator("data_dir", "log_dir", mode="before")
    @classmethod
    def resolve_path(cls, value: str | Path) -> Path:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @property
    def resolved_database_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'llmcloud.db'}"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir / "datasets",
            self.data_dir / "models",
            self.data_dir / "outputs",
            self.log_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
