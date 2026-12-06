"""Bounded returns and crash-recoverable publication from remote GPU executions."""

from contextlib import contextmanager
from functools import wraps
from hashlib import sha256 as digest_bytes
import os
from pathlib import Path
import shutil
from time import time
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select

from backend.app.core.observability_contract import MAX_METRIC_LINE_BYTES
from backend.app.core.task_contract import TaskStatus
from backend.app.core.worker_lock import WorkerInstanceLock, WorkerLockBusy
from backend.app.models.compute_entities import RemoteExecution
from backend.app.models.compute_schemas import BUNDLE_BYTES, CHUNK_BYTES, STREAM_BYTES
from backend.app.models.entities import utcnow
from backend.app.services.dataset_paths import resolve_dataset_path
from backend.app.services.errors import DatasetServiceError
from backend.app.services.remote_compute import conflict, not_found, reject, task_row
from backend.app.services.task_observability import _metric, _ordered
from backend.app.services.task_records import execution_spec, transition_time
from backend.app.services.task_repository import TABLE
from trainer.artifacts import sha256, verify_training_artifacts
from trainer.contracts import TrainingError
from trainer.remote_files import ARTIFACT_FILES, bytes_match, fsync_dir, same_prefix

STATE_DIR = ".remote"
AUDIT_STATES = ("running", "archiving", "finished", "failed")


def serialized_write(method):
    @wraps(method)
    def guarded(self, token, execution_id, *args):
        with self.remote.transaction(write=False) as session:
            self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
        with self.archive_lock(str(execution_id)):
            return method(self, token, execution_id, *args)
    return guarded


class RemoteArtifacts:
    def __init__(self, remote):
        self.remote = remote
        self.settings = remote.settings
        self.data = self.settings.data_dir
        self.logs = self.settings.log_dir

    def prepare(self):
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.work / ".incoming").mkdir(mode=0o700, exist_ok=True)
        (self.logs / "tasks").mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.logs / "tasks" / STATE_DIR).mkdir(mode=0o700, exist_ok=True)

    @property
    def work(self):
        return self.data / "outputs" / STATE_DIR

    def bundle(self, execution_id, task_id):
        return self.work / execution_id / task_id

    def stream(self, execution_id, kind):
        if kind == "metrics":
            return self.work / execution_id / "metrics.stream"
        return self.logs / "tasks" / STATE_DIR / f"{execution_id}.log"

    def stream_ref(self, task, kind):
        with self.remote.transaction(write=False) as session:
            execution = self.remote.training(session, str(task.id))
            if execution is None or execution.state == "finished":
                return None
            offset = getattr(execution, f"{kind}_offset")
            path = self.stream(execution.id, kind)
            if execution.state == "archiving" and kind == "log" and not path.exists():
                path = path.parents[1] / f"{task.id}.log"
            root = self.data if kind == "metrics" else self.logs
            return root, path.relative_to(root).parts, offset

    def free(self, path):
        return shutil.disk_usage(path).free

    def can_claim(self, active_training):
        try:
            slots = active_training + 1
            data_reserve = slots * (BUNDLE_BYTES + STREAM_BYTES)
            log_reserve = slots * STREAM_BYTES
            floor = self.settings.compute_min_free_bytes
            if self.work.stat().st_dev == self.logs.stat().st_dev:
                disk_ready = self.free(self.work) >= floor + data_reserve + log_reserve
            else:
                disk_ready = self.free(self.work) >= floor + data_reserve and self.free(self.logs) >= floor + log_reserve
            return disk_ready and self.staged_size() + data_reserve + log_reserve <= self.settings.compute_staging_bytes
        except OSError:
            return False

    def staged_size(self):
        return sum(file.stat().st_size for root in (self.work, self.logs / "tasks" / STATE_DIR)
                   for file in root.rglob("*") if file.is_file())

    def ensure_space(self, path, amount):
        # Claims preserve a floor for in-flight work. Active uploads can use that reserve.
        if self.free(path) < amount or self.staged_size() + amount > self.settings.compute_staging_bytes:
            raise reject("STORAGE_UNAVAILABLE", "中央暂存空间不足，请释放空间后重传。", 503)

    @contextmanager
    def archive_lock(self, execution_id):
        lock = WorkerInstanceLock(self.work / execution_id)
        try:
            with lock:
                yield
        except WorkerLockBusy:
            raise reject("STORAGE_UNAVAILABLE", "该执行正在归档，请稍后重试。", 503) from None

    def dataset(self, token, execution_id):
        with self.remote.transaction(write=False) as session:
            execution = self.remote.assigned(session, token, execution_id, kind="training")
            spec = execution_spec(task_row(session, execution.task_id))
        path = resolve_dataset_path(self.data, spec.dataset_key)
        if not path.is_file() or path.stat().st_size != spec.dataset_size_bytes:
            raise reject("STORAGE_UNAVAILABLE", "原始训练数据不可用。", 503)
        return path, spec.dataset_size_bytes, spec.dataset_sha256

    @serialized_write
    def append(self, token, execution_id, kind, offset, data, checksum):
        if kind not in ("metrics", "log"):
            raise not_found()
        if len(data) > CHUNK_BYTES or offset + len(data) > STREAM_BYTES:
            raise reject("UPLOAD_TOO_LARGE", "执行流超过大小限制。", 413)
        if not data or digest_bytes(data).hexdigest() != checksum:
            raise conflict("流块摘要不匹配。")
        field = f"{kind}_offset"
        with self.remote.transaction() as session:
            execution = self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
            confirmed = getattr(execution, field)
            path = self.stream(execution.id, kind)
            if execution.state in ("archiving", "finished") and not path.exists():
                path = (self.data / "outputs" / execution.task_id / "metrics.jsonl" if kind == "metrics"
                        else self.logs / "tasks" / f"{execution.task_id}.log")
            end = offset + len(data)
            if offset < confirmed and end <= confirmed:
                if path.is_file():
                    with path.open("rb") as source:
                        source.seek(offset)
                        if source.read(len(data)) == data:
                            return {"next_offset": confirmed}
                raise conflict("重复回传与已确认内容不一致。")
            if offset != confirmed or execution.state != "running":
                raise conflict("回传偏移或执行阶段不匹配。")
            try:
                self.ensure_space(path.parent if path.parent.exists() else self.work, len(data))
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with path.open("r+b" if path.exists() else "x+b") as stream:
                    if stream.seek(0, os.SEEK_END) < confirmed:
                        raise conflict("已确认流文件缺失，请联系管理员对账。")
                    stream.truncate(confirmed)
                    stream.seek(confirmed)
                    stream.write(data)
                    if kind == "metrics":
                        self.progress(session, execution, stream, confirmed, end)
                    stream.flush()
                    os.fsync(stream.fileno())
                fsync_dir(path.parent)
                fsync_dir(path.parent.parent)
            except OSError:
                raise reject("STORAGE_UNAVAILABLE", "中央无法写入执行流，请稍后重传。", 503) from None
            setattr(execution, field, end)
            execution.last_activity = time()
            return {"next_offset": end}

    @staticmethod
    def progress(session, execution, stream, start, end):
        from trainer.contracts import TrainingProgress
        stream.seek(max(0, start - MAX_METRIC_LINE_BYTES))
        prefix = stream.read(min(start, MAX_METRIC_LINE_BYTES))
        boundary = prefix.rfind(b"\n") + 1
        if start >= MAX_METRIC_LINE_BYTES and not boundary:
            raise conflict("指标记录超过大小限制。")
        lines = (prefix[boundary:] + stream.read(end - start)).split(b"\n")
        if len(lines[-1]) >= MAX_METRIC_LINE_BYTES:
            raise conflict("指标记录超过大小限制。")
        previous = (TrainingProgress.model_validate(execution.metrics_last) if execution.metrics_last else None)
        row = task_row(session, execution.task_id)
        limit = row["runtime_options"]["max_steps"]
        for raw in lines[:-1]:
            event = _metric(raw)
            _ordered(previous, event)
            if (limit is not None and event.total_steps != limit) or event.kind != "train":
                raise conflict("指标与任务训练参数不匹配。")
            previous = event
        if previous and previous.step > row["current_step"]:
            session.execute(TABLE.update().where(TABLE.c.id == execution.task_id,
                TABLE.c.status == TaskStatus.RUNNING, TABLE.c.claim_token == execution.id).values(
                current_step=previous.step, total_steps=previous.total_steps, progress=previous.step / previous.total_steps))
            execution.metrics_last = previous.model_dump(mode="json")

    def reserve_upload(self, token, execution_id, size):
        with self.remote.transaction() as session:
            self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
            self.ensure_space(self.work, size)
            reserved = self.work / ".incoming" / str(uuid4())
            try:
                with reserved.open("xb") as destination:
                    destination.truncate(size)
            except OSError:
                reserved.unlink(missing_ok=True)
                raise reject("STORAGE_UNAVAILABLE", "中央无法暂存产物，请稍后重试。", 503) from None
            return reserved

    @serialized_write
    def receive_file(self, token, execution_id, name, source, size, checksum):
        relative = ARTIFACT_FILES.get(name)
        if relative is None:
            raise not_found()
        with self.remote.transaction() as session:
            execution = self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
            staged = self.bundle(execution.id, execution.task_id)
            root = staged if staged.exists() or execution.state == "running" else self.data / "outputs" / execution.task_id
            path = root / relative
            try:
                if path.exists() and path.stat().st_size == size and sha256(path) == checksum:
                    return {"size_bytes": size, "sha256": checksum}
                if execution.state != "running":
                    raise conflict("执行归档已经冻结。")
                if path.exists() and execution.diagnostic is None:
                    raise conflict("该文件已收到不同内容。")
                total = sum(file.stat().st_size for file in root.rglob("*") if file.is_file() and file != path)
                if total + size > BUNDLE_BYTES:
                    raise reject("UPLOAD_TOO_LARGE", "任务产物总量超过 256 MiB。", 413)
                # The HTTP spool owns its bytes until this atomic move.
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(source, path)
                for directory in (path.parent, root, root.parent, self.work):
                    fsync_dir(directory)
                execution.phase = "uploading"
                execution.last_activity = time()
            except OSError:
                raise reject("STORAGE_UNAVAILABLE", "产物暂存失败，请稍后重传。", 503) from None
            return {"size_bytes": size, "sha256": checksum}

    def _audit(self, execution, spec, outcome):
        staged = self.bundle(execution.id, str(spec.task_id))
        final = self.data / "outputs" / str(spec.task_id)
        source = final if final.exists() else staged
        if final.exists() and (staged.exists() or execution.state == "running"):
            raise conflict("正式产物路径已存在，请保留原文件并对账。")
        audit = verify_training_artifacts(source, outputs_root=source.parent, expected_task_id=spec.task_id,
                                          expected_revision=spec.model_revision)
        manifest = audit.manifest
        dataset = manifest.train_dataset
        snapshot = (dataset.sha256, dataset.size_bytes, dataset.row_count)
        if (sha256(audit.result.manifest_path) != outcome.manifest_sha256 or manifest.base_model != spec.base_model
                or manifest.config != spec.config or manifest.runtime != spec.runtime or manifest.validation_dataset
                or snapshot != (spec.dataset_sha256, spec.dataset_size_bytes, spec.dataset_row_count)):
            raise conflict("产物清单和固定任务快照不一致。")
        template = (execution.model_requirements or {}).get("template_sha256")
        if template and manifest.chat_template_sha256 != template:
            raise conflict("产物模型模板摘要不匹配。")
        metrics = self.stream(execution.id, "metrics")
        if execution.metrics_offset > outcome.metrics.size_bytes or not bytes_match(audit.result.metrics_path, outcome.metrics):
            raise conflict("最终指标的长度或摘要不匹配。")
        if execution.metrics_offset and metrics.exists() and not same_prefix(metrics, audit.result.metrics_path, execution.metrics_offset):
            raise conflict("最终指标与已确认流的前缀不一致。")
        if execution.state == "running" and execution.metrics_offset and not metrics.exists():
            raise conflict("中央已确认的指标流缺失。")
        staged_log = self.stream(execution.id, "log")
        final_log = self.logs / "tasks" / f"{spec.task_id}.log"
        if final_log.exists() and (staged_log.exists() or execution.state == "running"):
            raise conflict("正式日志路径已存在，请保留原文件并对账。")
        log = final_log if final_log.exists() else staged_log
        if execution.log_offset != outcome.log.size_bytes or not bytes_match(log, outcome.log, prefix=True):
            raise conflict("任务日志未同步完整或摘要不匹配。")
        return audit, source, final, log, final_log

    def finish_training(self, execution_id, outcome, *, token=None):
        request = outcome.model_dump(mode="json")
        if outcome.metrics.size_bytes > STREAM_BYTES or not 0 < outcome.log.size_bytes <= STREAM_BYTES:
            raise reject("UPLOAD_TOO_LARGE", "归档流长度超过允许范围。", 413)
        if token is not None:
            with self.remote.transaction(write=False) as session:
                current = self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
                if current.state == "finished" and current.receipt == request:
                    return {"archived": True}
                if current.state not in ("running", "archiving"):
                    raise conflict("执行已终止或完成回执不一致。")
        with self.archive_lock(str(execution_id)):
            try:
                return self._publish(str(execution_id), outcome, request, token)
            except (OSError, TrainingError, ValidationError, ValueError, DatasetServiceError) as error:
                with self.remote.transaction() as session:
                    execution = session.get(RemoteExecution, str(execution_id))
                    if execution and execution.state in ("running", "archiving"):
                        execution.diagnostic = ("中央写入或归档暂不可用，请重试。"
                            if isinstance(error, OSError) else "归档校验待确认，请核对暂存产物、日志和任务快照。")
                if isinstance(error, DatasetServiceError):
                    raise
                if isinstance(error, OSError):
                    raise reject("STORAGE_UNAVAILABLE", "中央归档暂不可用，请重试。", 503) from None
                raise conflict("训练产物未通过中央审计。") from None

    def _publish(self, execution_id, outcome, request, token):
        with self.remote.transaction(write=False) as session:
            current = (self.remote.assigned(session, token, execution_id, kind="training", states=AUDIT_STATES)
                       if token is not None else session.get(RemoteExecution, execution_id))
            if current.state == "finished" and current.receipt == request:
                return {"archived": True}
            initial = current.state == "running" and token is not None
            if not initial and (current.state != "archiving" or current.intent["finish"] != request):
                raise conflict("执行状态或重复完成请求不一致。")
            spec = execution_spec(task_row(session, current.task_id))
        # The per-execution lock freezes incoming bytes during the CPU audit.
        audit, source, final, log, final_log = self._audit(current, spec, outcome)
        if initial:
            with self.remote.transaction() as session:
                current = self.remote.assigned(session, token, execution_id, kind="training")
                current.state = "archiving"
                current.intent = {**(current.intent or {}), "finish": request}
                current.last_activity = time()
        # The committed intent freezes uploads before touching stable paths.
        if source != final:
            source.rename(final)
            fsync_dir(source.parent)
        fsync_dir(final.parent)
        if log != final_log:
            with log.open("r+b") as stream:
                stream.truncate(outcome.log.size_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            log.rename(final_log)
            fsync_dir(log.parent)
        fsync_dir(final_log.parent)
        self.commit_archive(execution_id, outcome, request, audit.manifest.summary)
        try:
            self.stream(execution_id, "metrics").unlink(missing_ok=True)
        except OSError:
            pass  # Published metrics take over the replay path.
        return {"archived": True}

    def commit_archive(self, execution_id, outcome, request, summary):
        with self.remote.transaction() as session:
            current = session.get(RemoteExecution, execution_id)
            updated = session.execute(TABLE.update().where(TABLE.c.id == current.task_id,
                TABLE.c.status == TaskStatus.RUNNING, TABLE.c.claim_token == current.id).values(
                status=TaskStatus.COMPLETED, current_step=summary.completed_steps,
                total_steps=summary.total_steps, progress=1.0, output_path=f"outputs/{current.task_id}",
                manifest_sha256=outcome.manifest_sha256, training_summary=summary.model_dump(mode="json"),
                finished_at=transition_time(task_row(session, current.task_id), utcnow())))
            if updated.rowcount != 1:
                raise conflict("归档完成前任务状态已变化，请对账。")
            current.state, current.receipt, current.diagnostic = "finished", request, None
            current.last_activity = time()

    def finish(self, token, execution_id, outcome):
        if outcome.kind == "training":
            return self.finish_training(execution_id, outcome, token=token)
        receipt = outcome.model_dump(mode="json")
        with self.remote.transaction() as session:
            execution = self.remote.assigned(session, token, execution_id, states=AUDIT_STATES)
            if execution.state in ("finished", "failed") and execution.receipt == receipt:
                return {"archived": execution.state == "finished"}
            if execution.state != "running":
                raise conflict("执行已冻结或完成请求与之前不同。")
            if outcome.kind == "inference":
                from backend.app.services.remote_inference import record_inference
                record_inference(session, execution, outcome)
            else:
                self.remote.fail_execution(session, execution, outcome.code)
            execution.receipt = receipt
            return {"archived": execution.state == "finished"}

    def maintenance(self):
        from backend.app.models.compute_schemas import TrainingFinish
        with self.remote.transaction() as session:
            self.remote.expire_queue(session, time())
            intents = [(row.id, row.intent["finish"]) for row in session.scalars(select(RemoteExecution).where(
                RemoteExecution.state == "archiving"))]
            expired = [(row.id, row.state) for row in session.scalars(select(RemoteExecution).where(
                RemoteExecution.state.in_(("failed", "finished")),
                RemoteExecution.last_activity < time() - self.settings.compute_staging_retention_seconds))]
            session.query(RemoteExecution).filter(RemoteExecution.kind == "inference",
                RemoteExecution.state.in_(("finished", "failed")), RemoteExecution.last_activity < time() - 600).delete()
        for execution_id, intent in intents:
            try:
                self.finish_training(execution_id, TrainingFinish.model_validate(intent))
            except DatasetServiceError:
                pass  # Leave the intent and files available for retrial and operator reconciliation.
        for temporary in (self.work / ".incoming").iterdir():
            try:
                if temporary.stat().st_mtime < time() - 600:
                    temporary.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
        for execution_id, _state in expired:
            directory = self.work / execution_id
            if directory.is_dir():
                for path in directory.iterdir():
                    if path.name != "worker.lock":
                        if path.is_dir():
                            shutil.rmtree(path)
                        else:
                            path.unlink(missing_ok=True)
            self.stream(execution_id, "log").unlink(missing_ok=True)
