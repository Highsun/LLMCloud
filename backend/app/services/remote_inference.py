"""Reserve a compatible remote GPU slot and accept its bounded inference result."""

from dataclasses import replace
from time import time

from pydantic import ValidationError

from backend.app.core.task_contract import TaskStatus
from backend.app.models.compute_entities import RemoteExecution
from backend.app.models.compute_schemas import PlatformTarget
from backend.app.models.inference_schemas import InferenceErrorCode, InferenceResponse
from backend.app.models.error_schemas import ErrorDetail
from backend.app.services.compute_catalog import historical_entry
from backend.app.services.inference_repository import FINISHED, RUNNING, WAITING
from backend.app.services.remote_compute import ACTIVE, conflict, task_row, task_target
from backend.app.services.task_repository import SqlTaskRepository
from backend.app.services.task_download import _manifest


def inference_error(code, message, status):
    from backend.app.services.errors import DatasetServiceError
    return DatasetServiceError(InferenceErrorCode(code), message, status, [ErrorDetail(
        loc=["body", "compute_target"], code="compute_unavailable", message=message, line=None, column=None)])


class RemoteInference:
    def __init__(self, remote, owner_id):
        self.remote, self.owner_id = remote, owner_id

    def reserve(self, job_id, body, claim_by, finish_by):
        from backend.app.core.observability_protocols import CompletedArtifactNotFound, CompletedArtifactNotReady
        repository = SqlTaskRepository(self.remote.sessions, user_id=self.owner_id)
        try:
            completed = repository.get_completed_artifact(body.task_id)
        except CompletedArtifactNotFound:
            return "TASK_NOT_FOUND"
        except CompletedArtifactNotReady:
            return "ARTIFACT_NOT_READY"
        manifest, _raw = _manifest(self.remote.settings, completed)
        spec = completed.spec
        entry = replace(historical_entry(self.remote.settings, spec.base_model, spec.model_revision),
                        template_sha256=manifest.chat_template_sha256)
        with self.remote.transaction() as session:
            now = time()
            self.remote.expire_queue(session, now)
            if now >= claim_by:
                return InferenceErrorCode.INFERENCE_UNAVAILABLE
            training = self.remote.training(session, str(body.task_id))
            target = body.compute_target or (task_target(self.remote.target(training)) if training else PlatformTarget())
            nodes = self.remote.target_nodes(session, target, self.owner_id)
            online = [node for node in nodes if self.remote.online(node) and node.accepting]
            if not online:
                raise inference_error("INFERENCE_UNAVAILABLE", "所选 GPU 离线或已停止接单。", 503)
            ready = [node for node in online if self.remote.ready(node, entry, spec.runtime.precision)]
            if not ready:
                raise inference_error("INFERENCE_UNAVAILABLE", "所选 GPU 未就绪，请检查 task 对应的模型版本和显存。", 503)
            if self.remote.count(session, RemoteExecution.owner_id == self.owner_id,
                    RemoteExecution.state.in_(ACTIVE)) >= self.remote.settings.compute_account_running_limit:
                return InferenceErrorCode.GPU_BUSY
            free = next((node for node in sorted(ready, key=lambda node: node.id)
                         if self.remote.active(session, node.id) is None), None)
            if free is None:
                return InferenceErrorCode.GPU_BUSY
            session.add(RemoteExecution(id=str(job_id), kind="inference", task_id=str(body.task_id),
                owner_id=self.owner_id, target_kind=target.kind,
                target_node_id=str(target.node_id) if target.kind == "personal" else None,
                node_id=free.id, state="reserved", phase="assigned", created_at=now, last_activity=now,
                deadline=finish_by, claim_deadline=claim_by, inference_request=body.model_dump(mode="json")))
            return None

    def get_inference(self, job_id):
        with self.remote.transaction(write=False) as session:
            job = session.get(RemoteExecution, str(job_id))
            if job is None:
                return None
            if job.state in ("finished", "failed"):
                return FINISHED, job.diagnostic, job.inference_result
            return (WAITING if job.state == "reserved" else RUNNING), None, None

    def stop_waiting(self, job_id):
        with self.remote.transaction() as session:
            job = session.get(RemoteExecution, str(job_id))
            if job is None or job.state != "reserved":
                return False
            self.remote.fail_execution(session, job, "INFERENCE_UNAVAILABLE")
            return True

    def cancel_inference(self, job_id):
        with self.remote.transaction() as session:
            job = session.get(RemoteExecution, str(job_id))
            if job is not None and job.state == "reserved":
                self.remote.fail_execution(session, job, "INFERENCE_UNAVAILABLE")
            elif job is not None and job.state == "running":
                job.cancelled = True


def record_inference(session, execution, outcome):
    if execution.kind != "inference" or execution.inference_request is None:
        raise conflict("推理结果与执行不匹配。")
    row = task_row(session, execution.task_id)
    try:
        result = InferenceResponse.model_validate(outcome.result)
    except ValidationError:
        raise conflict("推理结果格式无效。") from None
    request = execution.inference_request
    if (str(result.task_id), result.base_model, result.model_revision, result.mode, result.max_new_tokens) != (
            execution.task_id, row["base_model"], row["model_revision"], request["mode"], request["max_new_tokens"]):
        raise conflict("推理结果和任务快照不一致。")
    if execution.cancelled or time() >= execution.deadline:
        execution.state = "failed"
        execution.diagnostic = "INFERENCE_TIMEOUT"
    else:
        execution.state = "finished"
        execution.inference_result = result.model_dump(mode="json")
    execution.inference_request = None
    execution.last_activity = time()


def input_task(remote, token, execution_id):
    with remote.transaction(write=False) as session:
        job = remote.assigned(session, token, execution_id, kind="inference")
        if job.cancelled or time() >= job.deadline or task_row(session, job.task_id)["status"] != TaskStatus.COMPLETED:
            raise conflict("推理执行已取消、超时或产物不可用。")
        return job.task_id
