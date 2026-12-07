"""Additive remote-compute records. SQLite remains the scheduling authority."""

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, Index, Integer, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class ComputeNode(Base):
    __tablename__ = "compute_nodes"
    __table_args__ = (CheckConstraint(
        "(kind = 'platform' AND owner_id IS NULL) OR (kind = 'personal' AND owner_id IS NOT NULL)",
        name="compute_node_owner"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    accepting: Mapped[bool] = mapped_column(Boolean)
    last_seen: Mapped[float | None] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float)
    inventory: Mapped[dict | None] = mapped_column(JSON)


class ComputeEnrollment(Base):
    __tablename__ = "compute_enrollments"
    __table_args__ = (CheckConstraint(
        "(kind = 'platform' AND owner_id IS NULL) OR (kind = 'personal' AND owner_id = issuer_id)",
        name="compute_enrollment_owner"),)

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    issuer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(80))
    expires_at: Mapped[float] = mapped_column(Float, index=True)
    consumed_at: Mapped[float | None] = mapped_column(Float)


class ComputeAdminInvite(Base):
    __tablename__ = "compute_admin_invites"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    redeemed_at: Mapped[float | None] = mapped_column(Float)
    redeemed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), unique=True)


class ComputePlatformAccess(Base):
    __tablename__ = "compute_platform_access"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    allowed: Mapped[bool] = mapped_column(Boolean)


class RemoteExecution(Base):
    __tablename__ = "remote_executions"
    __table_args__ = (
        CheckConstraint("kind IN ('training','inference')", name="remote_kind"),
        CheckConstraint("state IN ('queued','reserved','running','archiving','finished','failed')",
                        name="remote_state"),
        CheckConstraint("state NOT IN ('reserved','running','archiving') OR node_id IS NOT NULL",
                        name="remote_active_node"),
        Index("remote_one_training", "task_id", unique=True, sqlite_where=text("kind = 'training'")),
        Index("remote_one_gpu_slot", "node_id", unique=True,
              sqlite_where=text("state IN ('reserved','running','archiving')")),
        Index("remote_schedule", "state", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(9))
    task_id: Mapped[str] = mapped_column(ForeignKey("training_tasks.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    target_kind: Mapped[str] = mapped_column(String(8))
    target_node_id: Mapped[str | None] = mapped_column(ForeignKey("compute_nodes.id"))
    node_id: Mapped[str | None] = mapped_column(ForeignKey("compute_nodes.id"), index=True)
    state: Mapped[str] = mapped_column(String(10))
    phase: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[float] = mapped_column(Float)
    last_activity: Mapped[float] = mapped_column(Float)
    deadline: Mapped[float] = mapped_column(Float)
    claim_deadline: Mapped[float | None] = mapped_column(Float)
    metrics_offset: Mapped[int] = mapped_column(Integer, default=0)
    log_offset: Mapped[int] = mapped_column(Integer, default=0)
    metrics_last: Mapped[dict | None] = mapped_column(JSON)
    model_requirements: Mapped[dict | None] = mapped_column(JSON)
    intent: Mapped[dict | None] = mapped_column(JSON)
    receipt: Mapped[dict | None] = mapped_column(JSON)
    inference_request: Mapped[dict | None] = mapped_column(JSON)
    inference_result: Mapped[dict | None] = mapped_column(JSON)
    diagnostic: Mapped[str | None] = mapped_column(String(200))
    cancelled: Mapped[bool] = mapped_column(Boolean, default=False)
