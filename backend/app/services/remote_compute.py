"""Account policy, SQLite scheduling and execution ownership for GPU agents."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import logging
from secrets import token_urlsafe
from time import time
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.task_contract import TaskStatus
from backend.app.models.compute_entities import (
    ComputeAdminInvite, ComputeEnrollment, ComputeNode, ComputePlatformAccess, RemoteExecution,
)
from backend.app.models.compute_schemas import PROTOCOL_VERSION, ExecutionView, Heartbeat
from backend.app.models.entities import User, utcnow
from backend.app.models.error_schemas import ApiErrorCode
from backend.app.services.errors import DatasetServiceError
from backend.app.services.task_records import execution_spec, transition_time
from backend.app.services.task_repository import TABLE

ACTIVE = ("reserved", "running", "archiving")
logger = logging.getLogger(__name__)


def reject(code, message, status):
    return DatasetServiceError(ApiErrorCode(code), message, status)


def conflict(message):
    return reject("COMPUTE_CONFLICT", message, 409)


def not_found():
    return reject("NOT_FOUND", "算力资源不存在。", 404)


def secret_hash(value):
    return sha256(value.encode("ascii")).hexdigest()


def task_row(session, task_id):
    return session.execute(select(TABLE).where(TABLE.c.id == task_id)).mappings().one()


def fail_training(session, execution, code, message):
    session.execute(TABLE.update().where(TABLE.c.id == execution.task_id,
        TABLE.c.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING])).values(
        status=TaskStatus.FAILED, error_code=code, error_message=message,
        finished_at=transition_time(task_row(session, execution.task_id), utcnow())))
    execution.state = "failed"
    execution.diagnostic = message
    execution.last_activity = time()


class RemoteCompute:
    def __init__(self, settings, sessions):
        self.settings = settings
        self.sessions = sessions
        self.storage = None

    @contextmanager
    def transaction(self, *, write=True):
        try:
            with self.sessions.begin() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
                yield session
        except SQLAlchemyError as error:
            logger.warning("remote_database_failed reason=%s sqlite=%s", type(error).__name__,
                           getattr(getattr(error, "orig", None), "sqlite_errorname", None))
            raise reject("DATABASE_UNAVAILABLE", "算力状态存储暂不可用。", 503) from None

    def admin(self, session, user_id):
        if user_id in {str(value) for value in self.settings.compute_admin_ids}:
            return True
        return session.scalar(select(ComputeAdminInvite.id).where(
            ComputeAdminInvite.redeemed_by == user_id, ComputeAdminInvite.redeemed_at.is_not(None))) is not None

    def platform_allowed(self, session, user_id):
        return self.admin(session, user_id) or self.ordinary_platform_allowed(
            user_id, session.get(ComputePlatformAccess, user_id))

    def ordinary_platform_allowed(self, user_id, access):
        if access is not None:
            return access.allowed
        legacy_ids = {str(value) for value in self.settings.compute_platform_user_ids}
        default = self.settings.compute_platform_default_allowed
        return (not legacy_ids if default is None else default) or user_id in legacy_ids

    def list_platform_users(self, actor_id, username, offset, limit):
        with self.transaction(write=False) as session:
            self.require_platform_admin(session, actor_id)
            invited_admins = select(ComputeAdminInvite.redeemed_by).where(
                ComputeAdminInvite.redeemed_by.is_not(None), ComputeAdminInvite.redeemed_at.is_not(None))
            query = select(User, ComputePlatformAccess).outerjoin(
                ComputePlatformAccess, ComputePlatformAccess.user_id == User.id).where(
                User.password_hash.is_not(None),
                User.id.not_in([str(value) for value in self.settings.compute_admin_ids]),
                User.id.not_in(invited_admins))
            if username:
                query = query.where(User.username.startswith(username.lower(), autoescape=True))
            rows = session.execute(query.order_by(User.username).offset(offset).limit(limit + 1)).all()
            return {"users": [self.platform_user(user, access) for user, access in rows[:limit]],
                    "has_more": len(rows) > limit}

    def change_platform_access(self, actor_id, user_id, allowed):
        user_id = str(user_id)
        with self.transaction() as session:
            self.require_platform_admin(session, actor_id)
            user = session.get(User, user_id)
            if user is None or user.password_hash is None or self.admin(session, user_id):
                raise not_found()
            access = session.get(ComputePlatformAccess, user_id)
            if access is None:
                access = ComputePlatformAccess(user_id=user_id, allowed=allowed)
                session.add(access)
            else:
                access.allowed = allowed
            return self.platform_user(user, access)

    def require_platform_admin(self, session, user_id):
        if not self.admin(session, user_id):
            raise reject("ORIGIN_REJECTED", "只有管理员可以管理平台 GPU 使用权限。", 403)

    def platform_user(self, user, access):
        return dict(id=user.id, username=user.username, display_name=user.display_name,
                    allowed=self.ordinary_platform_allowed(user.id, access))

    def issue(self, user_id, body):
        code = token_urlsafe(32)
        now = time()
        expires = now + 600
        with self.transaction() as session:
            if body.kind == "platform" and not self.admin(session, user_id):
                raise reject("ORIGIN_REJECTED", "只有管理员可以绑定平台节点。", 403)
            session.query(ComputeEnrollment).filter(ComputeEnrollment.expires_at < now).delete()
            pending = session.scalar(select(func.count()).select_from(ComputeEnrollment).where(
                ComputeEnrollment.issuer_id == user_id, ComputeEnrollment.consumed_at.is_(None)))
            if pending >= 5:
                raise reject("COMPUTE_QUOTA", "待使用的绑定码过多，请等待过期。", 429)
            session.add(ComputeEnrollment(code_hash=secret_hash(code), issuer_id=user_id,
                owner_id=user_id if body.kind == "personal" else None, kind=body.kind, name=body.name,
                expires_at=expires))
        return {"code": code, "expires_at": expires}

    def enroll(self, body):
        token = token_urlsafe(32)
        identifier = str(uuid4())
        with self.transaction() as session:
            grant = session.get(ComputeEnrollment, secret_hash(body.code))
            if grant is None or grant.consumed_at is not None or grant.expires_at <= time():
                raise reject("AUTH_REQUIRED", "绑定码无效或已过期。", 401)
            if grant.kind == "platform" and not self.admin(session, grant.issuer_id):
                raise reject("AUTH_REQUIRED", "平台绑定授权已失效。", 401)
            grant.consumed_at = time()
            session.add(ComputeNode(id=identifier, kind=grant.kind, owner_id=grant.owner_id,
                name=grant.name, token_hash=secret_hash(token), accepting=grant.kind == "personal"))
        return {"node_id": identifier, "token": token}

    def authenticate(self, session, token):
        node = session.scalar(select(ComputeNode).where(ComputeNode.token_hash == token,
                                                        ComputeNode.revoked_at.is_(None)))
        if node is None:
            raise reject("AUTH_REQUIRED", "节点凭据无效。", 401)
        return node

    def online(self, node):
        return node.last_seen is not None and time() - node.last_seen < self.settings.compute_heartbeat_timeout_seconds

    def active(self, session, node_id):
        return session.scalar(select(RemoteExecution).where(RemoteExecution.node_id == node_id,
                                                             RemoteExecution.state.in_(ACTIVE)))

    def node_view(self, session, node):
        active = self.active(session, node.id)
        return dict(id=node.id, name=node.name, kind=node.kind, online=self.online(node),
            accepting=node.accepting, last_seen=node.last_seen, revoked=node.revoked_at is not None,
            compatible=self.compatible(node), inventory=node.inventory,
            active_execution_id=active.id if active else None, active_task_id=active.task_id if active else None,
            can_release=not node.accepting and active is None)

    def overview(self, user_id):
        from backend.app.services.compute_catalog import catalog
        with self.transaction(write=False) as session:
            admin = self.admin(session, user_id)
            allowed = admin or self.ordinary_platform_allowed(
                user_id, session.get(ComputePlatformAccess, user_id))
            nodes = list(session.scalars(select(ComputeNode).where(ComputeNode.revoked_at.is_(None))
                                         .order_by(ComputeNode.name, ComputeNode.id)))
            platform = [node for node in nodes if node.kind == "platform"]
            visible = [node for node in nodes if node.owner_id == user_id or (admin and node.kind == "platform")]
            available = [node for node in platform if self.online(node) and node.accepting]
            ready = [dict(model_id=entry.id, revision=entry.revision, template_sha256=entry.template_sha256)
                for entry in catalog(self.settings) if entry.enabled and any(
                    self.ready(node, entry, self.settings.training_precision) for node in available)]
            return dict(admin=admin, platform_allowed=allowed, queue_limit=self.settings.compute_queue_limit,
                account_queue_limit=self.settings.compute_account_queue_limit,
                account_running_limit=self.settings.compute_account_running_limit,
                account_queued=self.count(session, RemoteExecution.owner_id == user_id, RemoteExecution.state == "queued"),
                account_running=self.count(session, RemoteExecution.owner_id == user_id, RemoteExecution.state.in_(ACTIVE)),
                platform_queued=self.count(session, RemoteExecution.target_kind == "platform",
                                           RemoteExecution.state == "queued") if admin else None,
                nodes=[self.node_view(session, node) for node in visible],
                central_storage_ready=self.disk_ready(session),
                platform_online=any(self.online(node) for node in platform),
                platform_ready=ready)

    def change_node(self, user_id, node_id, body):
        with self.transaction() as session:
            node = session.get(ComputeNode, str(node_id))
            if node is None or node.revoked_at is not None or not (
                    node.owner_id == user_id or (node.kind == "platform" and self.admin(session, user_id))):
                raise not_found()
            active = self.active(session, node.id)
            if body.stopped_execution_id is not None:
                if node.kind != "platform" or not self.admin(session, user_id):
                    raise reject("ORIGIN_REJECTED", "只有管理员可以对账平台执行。", 403)
                self.confirm_stopped(session, node, active, body.stopped_execution_id)
                active = None
            if (body.revoke or body.rotate) and active is not None:
                raise conflict("节点仍有活跃执行或等待归档。")
            if body.accepting is not None:
                node.accepting = body.accepting
            if body.revoke:
                node.accepting = False
                node.revoked_at = time()
                for execution in session.scalars(select(RemoteExecution).where(
                        RemoteExecution.state == "queued", RemoteExecution.target_node_id == node.id)):
                    fail_training(session, execution, "COMPUTE_REVOKED", "所选个人节点已撤销。")
            if body.rotate:
                if body.revoke:
                    raise conflict("撤销和轮换需要分别操作。")
                token = token_urlsafe(32)
                node.token_hash = secret_hash(token)
                node.last_seen = None
                node.inventory = None
                return {"node_id": node.id, "token": token}
            session.flush()
            return self.node_view(session, node)

    def reconcile(self, user_id, body):
        with self.transaction() as session:
            if not self.admin(session, user_id):
                raise reject("ORIGIN_REJECTED", "只有管理员可以对账已停的执行。", 403)
            node = session.get(ComputeNode, str(body.node_id))
            if node is None:
                raise not_found()
            self.confirm_stopped(session, node, self.active(session, node.id), body.execution_id)

    def confirm_stopped(self, session, node, active, execution_id):
        if (active is None or active.id != str(execution_id) or active.state == "archiving"
                or node.accepting or self.online(node)):
            raise conflict("停止接单并确认节点离线后，才能对账指定的执行。")
        self.fail_execution(session, active, "WORKER_INTERRUPTED")

    def heartbeat(self, token, body: Heartbeat):
        with self.transaction() as session:
            node = self.authenticate(session, token)
            node.last_seen = time()
            node.inventory = body.model_dump(mode="json")
            active = self.active(session, node.id)
            if active and str(body.execution_id) == active.id and active.state == "running":
                active.phase = body.phase or active.phase
                active.last_activity = time()
            return {"accepting": node.accepting, "cancel": bool(active and active.cancelled),
                    "execution_id": active.id if active else None}

    @staticmethod
    def compatible(node):
        inventory = node.inventory
        return bool(inventory and inventory["protocol"] == PROTOCOL_VERSION
                    and inventory["gpu"] and inventory["memory_mib"] > 0 and inventory["precisions"])

    @staticmethod
    def count(session, *conditions):
        return session.scalar(select(func.count()).select_from(RemoteExecution).where(*conditions))

    def disk_ready(self, session):
        active = self.count(session, RemoteExecution.kind == "training", RemoteExecution.state.in_(ACTIVE))
        return self.storage.can_claim(active)

    def target_nodes(self, session, target, user_id, *, check_access=True):
        nodes = select(ComputeNode).where(ComputeNode.revoked_at.is_(None))
        if target.kind == "personal":
            node = session.scalar(nodes.where(ComputeNode.id == str(target.node_id),
                ComputeNode.owner_id == user_id, ComputeNode.kind == "personal"))
            if node is None:
                raise not_found()
            return [node]
        if check_access and not self.platform_allowed(session, user_id):
            raise reject("ORIGIN_REJECTED", "该账户未获得平台 GPU 使用权限。", 403)
        return list(session.scalars(nodes.where(ComputeNode.kind == "platform")))

    def hardware_matches(self, node, entry, precision):
        return (self.compatible(node) and node.inventory["memory_mib"] >= entry.min_memory_mib
                and precision in node.inventory["precisions"])

    def ready(self, node, entry, precision):
        return self.hardware_matches(node, entry, precision) and any(
            cache["model_id"] == entry.id and cache["revision"] == entry.revision
            and (entry.template_sha256 is None or cache.get("template_sha256") == entry.template_sha256)
            for cache in node.inventory["models"])

    def snapshot_entry(self, execution, row):
        from backend.app.services.compute_catalog import historical_entry
        entry = historical_entry(self.settings, row["base_model"], row["model_revision"])
        return replace(entry, **(execution.model_requirements or {}))

    def queue(self, session, task_id, owner_id, target, entry, runtime):
        now = time()
        self.expire_queue(session, now)
        nodes = self.target_nodes(session, target, owner_id)
        known = [node for node in nodes if self.compatible(node)]
        if known and len(known) == len(nodes) and not any(self.hardware_matches(node, entry, runtime.precision) for node in known):
            raise reject("COMPUTE_UNAVAILABLE", "所选节点的显存或训练精度不满足模型要求。", 422)
        if (self.count(session, RemoteExecution.state == "queued") >= self.settings.compute_queue_limit
                or self.count(session, RemoteExecution.state == "queued",
                    RemoteExecution.owner_id == owner_id) >= self.settings.compute_account_queue_limit):
            raise reject("COMPUTE_QUOTA", "训练排队额度已满，请取消等待任务或稍后重试。", 429)
        session.add(RemoteExecution(id=str(uuid4()), kind="training", task_id=task_id, owner_id=owner_id,
            target_kind=target.kind, target_node_id=str(target.node_id) if target.kind == "personal" else None,
            state="queued", phase="queued", created_at=now, last_activity=now,
            model_requirements={"min_memory_mib": entry.min_memory_mib, "template_sha256": entry.template_sha256},
            deadline=now + self.settings.compute_queue_seconds))

    def expire_queue(self, session, now):
        for execution in session.scalars(select(RemoteExecution).where(
                RemoteExecution.state == "queued", RemoteExecution.deadline <= now)):
            fail_training(session, execution, "QUEUE_EXPIRED", "GPU 排队有效期已过，请重新提交。")
        for execution in session.scalars(select(RemoteExecution).where(
                RemoteExecution.state == "reserved", RemoteExecution.claim_deadline <= now)):
            self.fail_execution(session, execution, "INFERENCE_UNAVAILABLE")
        for execution in session.scalars(select(RemoteExecution).where(
                RemoteExecution.kind == "inference", RemoteExecution.state == "running",
                RemoteExecution.deadline <= now)):
            execution.cancelled = True
        session.flush()

    def cancel_training(self, task_id, owner_id):
        with self.transaction() as session:
            execution = self.training(session, str(task_id))
            if execution is None or execution.owner_id != owner_id:
                raise not_found()
            if execution.state == "failed" and task_row(session, execution.task_id)["error_code"] == "TASK_CANCELLED":
                return
            if execution.state != "queued":
                raise conflict("任务已经领取或进入终态。")
            fail_training(session, execution, "TASK_CANCELLED", "用户已取消排队任务。")

    @staticmethod
    def training(session, task_id):
        return session.scalar(select(RemoteExecution).where(RemoteExecution.kind == "training",
                                                            RemoteExecution.task_id == task_id))

    @staticmethod
    def target(execution):
        result = {"kind": execution.target_kind}
        if execution.target_kind == "personal":
            result["node_id"] = execution.target_node_id
        return result

    def view(self, task):
        with self.transaction(write=False) as session:
            execution = self.training(session, str(task.id))
            if execution is None:
                return None
            phase = execution.phase
            if execution.state == "queued":
                if execution.target_kind == "platform" and not self.platform_allowed(session, execution.owner_id):
                    return ExecutionView(target=self.target(execution), phase=phase,
                                         diagnostic="管理员已暂停该账户使用平台 GPU。")
                nodes = self.target_nodes(session, task_target(self.target(execution)),
                                          execution.owner_id, check_access=False)
                available = [node for node in nodes if self.online(node) and node.accepting]
                row = task_row(session, execution.task_id)
                entry = self.snapshot_entry(execution, row)
                if not available:
                    phase = "waiting_gpu"
                elif not any(self.ready(node, entry, row["runtime_options"]["precision"]) for node in available):
                    phase = "waiting_model"
                elif not self.disk_ready(session):
                    phase = "waiting_storage"
            elif execution.state == "running" and not self.online(session.get(ComputeNode, execution.node_id)):
                phase = "disconnected"
            elif execution.state in ("finished", "failed", "archiving"):
                phase = {"finished": "archived", "failed": "failed", "archiving": "archiving"}[execution.state]
            return ExecutionView(target=self.target(execution), phase=phase, diagnostic=execution.diagnostic)

    def assigned(self, session, token, execution_id, *, kind=None, states=("running",)):
        node = self.authenticate(session, token)
        execution = session.get(RemoteExecution, str(execution_id))
        if execution is None or execution.node_id != node.id or (kind and execution.kind != kind):
            raise not_found()
        if execution.state not in states:
            raise conflict("该执行已停止或当前阶段不允许此操作。")
        return execution

    def claim(self, token):
        with self.transaction() as session:
            node = self.authenticate(session, token)
            now = time()
            self.expire_queue(session, now)
            current = self.active(session, node.id)
            if current is not None:
                if current.state == "reserved":
                    current.state = "running"
                return self.assignment(session, current)
            if not (node.accepting and self.online(node) and self.compatible(node) and self.disk_ready(session)):
                return None
            candidates = session.scalars(select(RemoteExecution).where(
                RemoteExecution.state == "queued", RemoteExecution.target_kind == node.kind,
                RemoteExecution.target_node_id.is_(None) if node.kind == "platform" else
                RemoteExecution.target_node_id == node.id).order_by(RemoteExecution.created_at, RemoteExecution.id))
            for execution in candidates:
                if node.kind == "platform" and not self.platform_allowed(session, execution.owner_id):
                    continue
                if self.count(session, RemoteExecution.owner_id == execution.owner_id,
                              RemoteExecution.state.in_(ACTIVE)) >= self.settings.compute_account_running_limit:
                    continue
                row = task_row(session, execution.task_id)
                entry = self.snapshot_entry(execution, row)
                if not self.ready(node, entry, row["runtime_options"]["precision"]):
                    continue
                updated = session.execute(TABLE.update().where(TABLE.c.id == execution.task_id,
                    TABLE.c.status == TaskStatus.QUEUED).values(status=TaskStatus.RUNNING,
                    worker_id=node.id, claim_token=execution.id, started_at=transition_time(row, utcnow())))
                if updated.rowcount != 1:
                    raise conflict("训练任务状态已变化。")
                execution.node_id = node.id
                execution.state = "running"
                execution.phase = "assigned"
                execution.deadline = now + self.settings.compute_run_seconds
                execution.last_activity = now
                return self.assignment(session, execution)
            return None

    def assignment(self, session, execution):
        spec = execution_spec(task_row(session, execution.task_id))
        return dict(id=execution.id, kind=execution.kind, deadline=execution.deadline,
            remaining_seconds=max(0, execution.deadline - time()), cancelled=execution.cancelled,
            snapshot=spec.model_dump(mode="json", exclude={"dataset_key"}),
            offsets={"metrics": execution.metrics_offset, "log": execution.log_offset},
            request=execution.inference_request, manifest_sha256=task_row(session, execution.task_id)["manifest_sha256"])

    @staticmethod
    def fail_execution(session, execution, code):
        if execution.kind == "inference":
            execution.state = "failed"
            execution.diagnostic = {"REMOTE_TIMEOUT": "INFERENCE_TIMEOUT",
                "WORKER_INTERRUPTED": "INFERENCE_FAILED", "INVALID_DATASET": "INFERENCE_FAILED",
                "MODEL_LOAD_FAILED": "INFERENCE_FAILED", "CUDA_OUT_OF_MEMORY": "INFERENCE_FAILED",
                "NO_SUPERVISED_TOKENS": "INFERENCE_FAILED", "TRAINING_FAILED": "INFERENCE_FAILED",
                "ARTIFACT_WRITE_FAILED": "INFERENCE_FAILED"}.get(code, code)
            execution.inference_request = None
            execution.last_activity = time()
        else:
            labels = {
                "INVALID_DATASET": "数据集与任务快照不一致。",
                "MODEL_NOT_CACHED": "GPU 上的固定模型缓存不可用。",
                "CUDA_OUT_OF_MEMORY": "GPU 显存不足。",
                "WORKER_INTERRUPTED": "节点确认原训练已停止，且没有可恢复的完整产物。",
                "REMOTE_TIMEOUT": "训练达到运行时限，节点已清理 GPU 进程。",
            }
            fail_training(session, execution, code, labels.get(code, "GPU 执行失败，请查看任务日志。"))


def task_target(raw):
    from pydantic import TypeAdapter
    from backend.app.models.compute_schemas import ComputeTarget
    return TypeAdapter(ComputeTarget).validate_python(raw)
