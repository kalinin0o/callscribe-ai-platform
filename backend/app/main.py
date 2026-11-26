import logging
from contextlib import asynccontextmanager, AsyncExitStack

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from app.config import Settings
from app.modules.auth.repository import AuthRepository
from app.modules.auth.router import router as auth_router

from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.router import router as workspace_router

from app.modules.files.repository import FileRepository
from app.modules.files.router import router as file_router
from app.infrastructure.upload_limit import UploadLimitMiddleware

from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.router import router as analysis_router
from app.modules.analyses.llm_router import router as llm_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.index_repository import IndexRepository

from app.modules.transcription.repository import TranscriptionRepository
from app.modules.transcription.router import router as transcription_router

logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: str
    database: str


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = AsyncMongoClient(
            config.mongodb_uri.get_secret_value(), tz_aware=True,
            serverSelectionTimeoutMS=config.mongodb_timeout_ms,
            connectTimeoutMS=config.mongodb_timeout_ms, timeoutMS=config.mongodb_timeout_ms,
        )
        try:
            database = client[config.mongodb_database]
            await database.command("ping")
            await AuthRepository(database).ensure_indexes()
            await WorkspaceRepository(database).ensure_indexes()
            await FileRepository(database).ensure_indexes()
            await AnalysisRepository(database).ensure_indexes()
            await KnowledgeRepository(database).ensure_indexes()
            await IndexRepository(database).ensure_indexes()
            await TranscriptionRepository(database).ensure_indexes()
            app.state.database = database
            async with AsyncExitStack() as resources:
                if config.mcp_enabled:
                    gateway=app.state.mcp_gateway
                    await resources.enter_async_context(gateway.http.router.lifespan_context(gateway.http))
                yield
        finally:
            await client.close()

    app = FastAPI(title="CallScribe 2.0", version="0.2.0", lifespan=lifespan)
    app.state.settings = config
    if config.mcp_enabled:
        from app.modules.knowledge.mcp.server import ClosedMCP
        from app.modules.auth.service import AuthService
        from app.modules.knowledge.router import get_service
        async def authenticate_mcp(token):
            return await AuthService(AuthRepository(app.state.database),config).authenticate(token)
        gateway=ClosedMCP(config,authenticate_mcp,lambda:get_service(Request({"type":"http","app":app})))
        app.state.mcp_gateway=gateway
        app.mount("/internal",gateway)
    app.add_middleware(UploadLimitMiddleware, max_bytes=config.max_upload_bytes + 65536, audio_max_bytes=config.max_audio_upload_bytes + 65536)

    @app.middleware("http")
    async def protect_requests(request: Request, call_next):
        # MCP uses only short-lived internal Bearer capabilities, never ambient cookies.
        is_mcp = config.mcp_enabled and request.url.path.rstrip("/") == "/internal/mcp"
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not is_mcp:
            if (request.headers.get("origin") not in config.csrf_allowed_origins
                    or request.headers.get("x-csrf-protection") != "1"
                    or request.headers.get("sec-fetch-site") == "cross-site"):
                return JSONResponse(
                    status_code=403, content={"detail": "CSRF-проверка не пройдена"},
                    headers={"Cache-Control": "no-store"},
                )
        response = await call_next(request)
        if request.url.path.startswith(("/auth/", "/workspaces", "/llm/")):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Vary"] = "Cookie"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default validation response echoes input, potentially including passwords.
        return JSONResponse(status_code=422, content={"detail": [
            {"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
            for error in exc.errors()
        ]})

    app.include_router(auth_router)
    app.include_router(workspace_router)
    app.include_router(file_router)
    app.include_router(analysis_router)
    app.include_router(llm_router)
    app.include_router(knowledge_router)
    app.include_router(transcription_router)

    @app.get("/health", response_model=HealthResponse)
    async def health(request: Request):
        try:
            await request.app.state.database.command("ping")
        except PyMongoError:
            logger.warning("MongoDB health check failed")
            return JSONResponse(status_code=503, content={"status": "error", "database": "unavailable"})
        return HealthResponse(status="ok", database="ok")

    return app


app = create_app()
