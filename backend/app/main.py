from contextlib import asynccontextmanager

from anyio import create_task_group, sleep
from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import sessionmaker
from starlette.exceptions import HTTPException
from starlette.concurrency import run_in_threadpool

from backend.app.api.dataset_openapi import add_dataset_schemas
from backend.app.api.auth import require_user, router as auth_router
from backend.app.api.datasets import router as dataset_router
from backend.app.api.compute import agent as agent_router, browser as compute_router
from backend.app.services.remote_compute import RemoteCompute
from backend.app.services.remote_artifacts import RemoteArtifacts
from backend.app.api.inference import add_inference_schema, router as inference_router
from backend.app.api.tasks import router as task_router
from backend.app.api.task_observability import router as observability_router
from backend.app.api.task_download import router as download_router
from backend.app.api.task_openapi import add_task_schemas
from backend.app.api.errors import http_error_handler, request_validation_handler, service_error_handler
from backend.app.api.middleware import APIErrorMiddleware, RequestIDMiddleware
from backend.app.api.router import router
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import create_database_engine, init_db
from backend.app.core.task_protocols import TaskStoreError
from backend.app.services.datasets import DatasetService
from backend.app.services.auth import AuthService
from backend.app.services.errors import DatasetServiceError
from backend.app.services.inference_repository import InferenceRepository
from backend.app.services.task_dispatch import CeleryPublisher
from backend.app.services.task_repository import SqlTaskRepository
from backend.app.services.tasks import TaskService
from backend.app.services.task_observability import TaskObservabilityService
from backend.app.services.task_download import TaskDownloadService


def create_app(settings: Settings | None = None, *, task_publisher=None, inference_publisher=None) -> FastAPI:
    settings = settings or get_settings()
    engine = create_database_engine(settings.resolved_database_url)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    inference_repository = InferenceRepository(sessions)
    remote = RemoteCompute(settings, sessions) if settings.compute_enabled else None
    if remote is not None:
        remote.storage = RemoteArtifacts(remote)

    async def maintain_remote():
        while True:
            try:
                await run_in_threadpool(remote.storage.maintenance)
            except (DatasetServiceError, OSError):
                pass  # Retry persisted intents and transient storage failures.
            await sleep(5)

    async def prune_inference():
        while True:
            try:
                await run_in_threadpool(inference_repository.prune_inference)
            except TaskStoreError:
                # The repository logs the failure. Retry on the next pass.
                pass
            await sleep(30)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            settings.ensure_directories()
            init_db(engine, require_auth=settings.auth_enabled, require_compute=settings.compute_enabled)
            if remote is not None:
                # Archive and heartbeat writes must be able to commit during read-only polling.
                with engine.connect() as connection:
                    connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one()
                remote.storage.prepare()
            async with create_task_group() as maintenance:
                maintenance.start_soon(prune_inference)
                if remote is not None:
                    maintenance.start_soon(maintain_remote)
                try:
                    yield
                finally:
                    maintenance.cancel_scope.cancel()
        finally:
            engine.dispose()

    app = FastAPI(
        title=settings.app_name, version="0.1.0",
        description="云端异步大语言模型参数高效微调平台；数据集、任务与训练指标/日志 API。",
        lifespan=lifespan,
        exception_handlers={
            DatasetServiceError: service_error_handler,
            RequestValidationError: request_validation_handler,
            HTTPException: http_error_handler,
        },
    )
    app.state.settings = settings
    app.state.remote_compute = remote
    app.state.auth_service = AuthService(sessions, settings)
    app.state.dataset_service = DatasetService(settings, sessions)
    app.state.task_repository = SqlTaskRepository(sessions)
    app.state.task_service = TaskService(settings, app.state.task_repository,
        task_publisher if task_publisher is not None else CeleryPublisher(settings), remote)
    app.state.task_observability_service = TaskObservabilityService(settings, app.state.task_repository,
        remote.storage if remote else None)
    app.state.task_download_service = TaskDownloadService(settings, app.state.task_repository)
    app.state.inference_repository = inference_repository
    app.state.inference_publisher = inference_publisher if inference_publisher is not None else CeleryPublisher(settings)
    # add_middleware prepends: request context -> CORS -> safe errors -> routes.
    app.add_middleware(APIErrorMiddleware, upload_path=f"{settings.api_prefix}/datasets",
        task_path=f"{settings.api_prefix}/tasks", inference_path=f"{settings.api_prefix}/inference",
        auth_path=f"{settings.api_prefix}/auth", auth_enabled=settings.auth_enabled,
        compute_prefix=settings.api_prefix if remote is not None else None)
    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=settings.auth_enabled,
        allow_methods=["GET", "POST", "PATCH"], allow_headers=["Content-Type", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Location", "Content-Disposition", "Retry-After"],
    )
    app.add_middleware(RequestIDMiddleware)
    app.include_router(router, prefix=settings.api_prefix)
    app.include_router(auth_router, prefix=settings.api_prefix)
    if remote is not None:
        app.include_router(compute_router, prefix=settings.api_prefix)
        app.include_router(agent_router, prefix=settings.api_prefix)
    for protected in (dataset_router, task_router, observability_router, download_router, inference_router):
        app.include_router(protected, prefix=settings.api_prefix, dependencies=[Depends(require_user)])

    original_openapi = app.openapi

    def openapi():
        if app.openapi_schema is None:
            app.openapi_schema = add_inference_schema(add_task_schemas(add_dataset_schemas(original_openapi())))
            if settings.auth_enabled:
                app.openapi_schema["components"].setdefault("securitySchemes", {})["SessionCookie"] = {
                    "type": "apiKey", "in": "cookie", "name": "llmcloud_session"}
                for path, methods in app.openapi_schema["paths"].items():
                    if (path.startswith(tuple(f"{settings.api_prefix}/{name}" for name in ("datasets", "tasks", "inference", "compute")))
                            or path == f"{settings.api_prefix}/auth/me"):
                        for operation in methods.values():
                            if isinstance(operation, dict):
                                operation["security"] = [{"SessionCookie": []}]
                                operation.setdefault("responses", {}).update({str(status): {
                                    "description": "Account authentication or origin check failed",
                                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}}
                                    for status in (401, 403)})
        return app.openapi_schema

    app.openapi = openapi
    return app


app = create_app()
