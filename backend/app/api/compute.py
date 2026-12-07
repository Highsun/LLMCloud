"""Session-authenticated compute controls and bearer-scoped execution transport."""

from hashlib import sha256
from pathlib import Path
import re
from typing import Annotated, Literal

from anyio import fail_after, open_file
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import UUID4
from starlette.concurrency import run_in_threadpool

from backend.app.api.auth import require_user
from backend.app.models.compute_schemas import (
    AgentAssignment, AgentCredential, AgentExecution, AgentFinish, BUNDLE_BYTES, CHUNK_BYTES,
    ComputeOverview, EnrollAgent, EnrollmentCode, EnrollmentRequest, FileDigest, FinishReceipt,
    Heartbeat, HeartbeatReceipt, NodeChange, NodeView, PlatformAccessChange, PlatformUserAccess,
    PlatformUserPage, StoppedExecution, StreamAck,
)
from backend.app.models.error_schemas import ErrorResponse
from backend.app.services.remote_compute import not_found, reject, secret_hash
from trainer.remote_files import ARTIFACT_FILES

ERRORS = {status: {"model": ErrorResponse} for status in (400, 401, 403, 404, 409, 413, 422, 429, 503)}
browser = APIRouter(tags=["compute"], responses=ERRORS)
agent = APIRouter(prefix="/agents", tags=["agents"], responses=ERRORS)
bearer = HTTPBearer(auto_error=False, scheme_name="ComputeNodeBearer")


def compute(request: Request):
    service = request.app.state.remote_compute
    if not request.app.state.settings.compute_enabled or service is None:
        raise not_found()
    return service


async def browser_user(request: Request):
    compute(request)
    return (await require_user(request))["id"]


def node_token(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    compute(request)
    if (credentials is None or len(request.headers.getlist("authorization")) != 1
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", credentials.credentials)):
        raise reject("AUTH_REQUIRED", "需要节点凭据。", 401)
    return secret_hash(credentials.credentials)


Service = Annotated[object, Depends(compute)]
User = Annotated[str, Depends(browser_user)]
Token = Annotated[str, Depends(node_token)]
Digest = Annotated[str, Header(alias="X-Content-SHA256", pattern=r"^[0-9a-f]{64}$")]


@browser.post("/compute/enrollments", response_model=EnrollmentCode, status_code=201)
def issue(body: EnrollmentRequest, service: Service, user_id: User):
    return service.issue(user_id, body)


@browser.get("/compute/nodes", response_model=ComputeOverview)
def overview(service: Service, user_id: User):
    return service.overview(user_id)


@browser.patch("/compute/nodes/{node_id}", response_model=NodeView | AgentCredential)
def change(node_id: UUID4, body: NodeChange, service: Service, user_id: User):
    return service.change_node(user_id, node_id, body)


@browser.get("/compute/platform-users", response_model=PlatformUserPage)
def platform_users(response: Response, service: Service, actor_id: User,
                   username: Annotated[str, Query(max_length=64)] = "",
                   offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
                   limit: Annotated[int, Query(ge=1, le=50)] = 20):
    response.headers["Cache-Control"] = "no-store"
    return service.list_platform_users(actor_id, username.strip(), offset, limit)


@browser.patch("/compute/platform-users/{user_id}", response_model=PlatformUserAccess)
def change_platform_user(user_id: UUID4, body: PlatformAccessChange, service: Service, actor_id: User):
    return service.change_platform_access(actor_id, user_id, body.allowed)


@browser.post("/compute/reconcile", status_code=204)
def reconcile(body: StoppedExecution, service: Service, user_id: User):
    service.reconcile(user_id, body)
    return Response(status_code=204)


@browser.post("/tasks/{task_id}/cancel", status_code=204)
def cancel(task_id: UUID4, service: Service, user_id: User):
    service.cancel_training(task_id, user_id)
    return Response(status_code=204)


@agent.post("/enroll", response_model=AgentCredential, status_code=201)
def enroll(body: EnrollAgent, service: Service, request: Request):
    request.app.state.auth_service.throttle(request.client.host if request.client else "unknown")
    return service.enroll(body)


@agent.post("/heartbeat", response_model=HeartbeatReceipt)
def heartbeat(body: Heartbeat, service: Service, token: Token):
    return service.heartbeat(token, body)


@agent.post("/claim", response_model=AgentAssignment, responses={204: {"description": "没有匹配的排队任务"}})
def claim(service: Service, token: Token):
    current = service.claim(token)
    return Response(status_code=204) if current is None else current


@agent.get("/executions/{execution_id}", response_model=AgentExecution)
def execution(execution_id: UUID4, service: Service, token: Token):
    with service.transaction(write=False) as session:
        row = service.assigned(session, token, execution_id, states=("running", "archiving", "finished", "failed"))
        return {"state": row.state, "offsets": {"metrics": row.metrics_offset, "log": row.log_offset}}


@agent.get("/executions/{execution_id}/inputs/{kind}",
    responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def download_input(execution_id: UUID4, kind: Literal["dataset", "adapter"],
                         service: Service, token: Token, request: Request):
    if kind == "dataset":
        path, size, checksum = await run_in_threadpool(service.storage.dataset, token, execution_id)
        return FileResponse(path, media_type="application/octet-stream",
                            headers={"Content-Length": str(size), "X-Content-SHA256": checksum})
    from uuid import UUID
    from backend.app.api.task_download import prepare_response
    from backend.app.services.remote_inference import input_task
    task_id = await run_in_threadpool(input_task, service, token, execution_id)
    return await prepare_response(request.app.state.task_download_service, UUID(task_id), include_checksum=True)


def content_length(request, maximum):
    lengths = request.headers.getlist("content-length")
    if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
            or request.headers.get("content-encoding", "identity") != "identity"):
        raise reject("HTTP_ERROR", "需要有效的原始字节 Content-Length。", 400)
    size = int(lengths[0])
    if not 0 < size <= maximum:
        raise reject("UPLOAD_TOO_LARGE", "文件或流块超过大小限制。", 413)
    return size


async def raw_chunks(request, expected):
    count = 0
    async for chunk in request.stream():
        count += len(chunk)
        if count > expected:
            raise reject("UPLOAD_TOO_LARGE", "实际字节超过声明的长度。", 413)
        if chunk:
            yield chunk
    if count != expected:
        raise reject("HTTP_ERROR", "实际字节与声明的长度不符。", 400)


BINARY_BODY = {"requestBody": {"required": True, "content": {"application/octet-stream": {
    "schema": {"type": "string", "format": "binary"}}}}}


@agent.put("/executions/{execution_id}/streams/{kind}", response_model=StreamAck, openapi_extra=BINARY_BODY)
async def put_stream(execution_id: UUID4, kind: Literal["metrics", "log"], request: Request,
                     service: Service, token: Token, checksum: Digest,
                     offset: Annotated[int, Header(alias="X-Start-Offset", ge=0, le=2**31 - 1)]):
    size = content_length(request, CHUNK_BYTES)
    data = bytearray()
    try:
        with fail_after(30):
            async for chunk in raw_chunks(request, size):
                data.extend(chunk)
    except TimeoutError:
        raise reject("STORAGE_UNAVAILABLE", "流块传输超时，请重传。", 503) from None
    return await run_in_threadpool(service.storage.append, token, execution_id, kind, offset, bytes(data), checksum)


@agent.put("/executions/{execution_id}/files/{name}", response_model=FileDigest, openapi_extra=BINARY_BODY)
async def put_file(execution_id: UUID4, name: str, request: Request,
                   service: Service, token: Token, checksum: Digest):
    if name not in ARTIFACT_FILES:
        raise not_found()
    size = content_length(request, BUNDLE_BYTES if name != "manifest" else 256 * 1024)
    path = await run_in_threadpool(service.storage.reserve_upload, token, execution_id, size)
    digest = sha256()
    try:
        with fail_after(180):
            async with await open_file(path, "r+b") as destination:
                async for chunk in raw_chunks(request, size):
                    digest.update(chunk)
                    await destination.write(chunk)
                await destination.flush()
                from os import fsync
                await run_in_threadpool(fsync, destination.wrapped.fileno())
        if digest.hexdigest() != checksum:
            raise reject("COMPUTE_CONFLICT", "上传文件摘要不符。", 409)
        return await run_in_threadpool(service.storage.receive_file, token, execution_id, name, path, size, checksum)
    except (OSError, TimeoutError):
        raise reject("STORAGE_UNAVAILABLE", "文件传输未完成，请稍后重传。", 503) from None
    finally:
        Path(path).unlink(missing_ok=True)


@agent.post("/executions/{execution_id}/finish", response_model=FinishReceipt)
def finish(execution_id: UUID4, body: AgentFinish, service: Service, token: Token):
    return service.storage.finish(token, execution_id, body.outcome)
