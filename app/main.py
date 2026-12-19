"""FastAPI entry point for AgentX."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from app import __version__
from app.agent import AgentOrchestrator, create_default_registry
from app.api import (
    agent_router,
    execute_router,
    file_routes_router,
    files_router,
    llm_router,
    vscode_router,
)
from app.config import get_settings
from app.llm import HuggingFaceModelClient, LLMError
from app.sandbox import DockerSandboxRunner, SandboxConfig
from app.tools import (
    CodeExecutor,
    CodeGenerator,
    ExcelGenerator,
    FileAnalyzer,
    FileReader,
    PowerPointGenerator,
    UploadedFileStore,
    WordGenerator,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

settings = get_settings()


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
    """Run startup and shutdown hooks for the FastAPI application."""
    settings.ensure_directories()
    llm_client = HuggingFaceModelClient(settings=settings)
    code_generator = CodeGenerator(llm_client=llm_client)
    sandbox_runner = DockerSandboxRunner(config=SandboxConfig.from_settings(settings))
    code_executor = CodeExecutor(
        code_generator=code_generator,
        sandbox_runner=sandbox_runner,
        max_attempts=settings.CODE_EXEC_MAX_ATTEMPTS,
    )
    output_dir = settings.generated_files_path
    powerpoint_generator = PowerPointGenerator(llm_client=llm_client, output_dir=output_dir)
    word_generator = WordGenerator(llm_client=llm_client, output_dir=output_dir)
    excel_generator = ExcelGenerator(llm_client=llm_client, output_dir=output_dir)
    uploaded_file_store = UploadedFileStore()
    file_reader = FileReader(store=uploaded_file_store, upload_dir=settings.upload_path)
    file_analyzer = FileAnalyzer(llm_client=llm_client, file_reader=file_reader)
    tool_registry = create_default_registry(
        code_executor=code_executor,
        powerpoint_generator=powerpoint_generator,
        word_generator=word_generator,
        excel_generator=excel_generator,
        file_analyzer=file_analyzer,
    )
    agent_orchestrator = AgentOrchestrator(
        llm_client=llm_client,
        registry=tool_registry,
    )
    application.state.llm_client = llm_client
    application.state.code_executor = code_executor
    application.state.powerpoint_generator = powerpoint_generator
    application.state.word_generator = word_generator
    application.state.excel_generator = excel_generator
    application.state.uploaded_file_store = uploaded_file_store
    application.state.file_reader = file_reader
    application.state.file_analyzer = file_analyzer
    application.state.agent_orchestrator = agent_orchestrator
    logger.info(
        "Starting %s v%s (host=%s, port=%s, model=%s, token_configured=%s, cors_origins=%s)",
        settings.APP_NAME,
        __version__,
        settings.BACKEND_HOST,
        settings.BACKEND_PORT,
        llm_client.resolved_model,
        llm_client.has_token,
        settings.cors_origins_list,
    )
    try:
        yield
    finally:
        await llm_client.aclose()
        logger.info("Shutting down %s", settings.APP_NAME)


app = FastAPI(
    title=f"{settings.APP_NAME} API",
    description=(
        "Intelligent AI Assistant for Code Execution and Office Automation. "
        "Phase 7: Integrated FastAPI backend and Streamlit frontend."
    ),
    version=__version__,
    lifespan=lifespan,
)

# CORS configuration for the Streamlit frontend.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    """Log structured request metadata with correlation ID (never logs bodies or secrets)."""
    request_id = request.headers.get("X-Request-ID") or uuid4().hex[:12]
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request_id=%s method=%s path=%s status=%d duration_ms=%.2f",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Return consistent JSON validation error details (HTTP 422)."""
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "error": "validation_error",
            "detail": jsonable_encoder(exc.errors()),
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Return consistent JSON structure for FastAPI and Starlette HTTPExceptions."""
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": "http_error",
            "detail": exc.detail,
        },
    )


@app.exception_handler(LLMError)
async def llm_exception_handler(_: Request, exc: LLMError) -> JSONResponse:
    """Handle any uncaught LLMError cleanly without leaking secrets."""
    return JSONResponse(
        status_code=exc.status_code or 502,
        content={
            "success": False,
            "error": exc.error_code,
            "detail": exc.message,
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log unexpected server errors and return a safe generic 500 JSON payload."""
    logger.exception(
        "Unhandled server error on %s %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={
            "success": False,
            "error": "internal_server_error",
            "detail": "An unexpected internal server error occurred.",
        },
    )


app.include_router(llm_router)
app.include_router(agent_router)
app.include_router(execute_router)
app.include_router(vscode_router)
# Register upload/analyze routes before `GET /files/{filename}` so `/files/upload` is matched first.
app.include_router(file_routes_router)
app.include_router(files_router)


@app.get("/health", tags=["System"])
async def health_check(request: Request) -> dict[str, object]:
    """Return service health, version, phase, and registered tool status."""
    orchestrator: AgentOrchestrator | None = getattr(
        request.app.state,
        "agent_orchestrator",
        None,
    )
    llm_client: HuggingFaceModelClient | None = getattr(
        request.app.state,
        "llm_client",
        None,
    )
    tools = (
        [tool.name for tool in orchestrator.registry.list_tools(enabled_only=True)]
        if orchestrator is not None
        else []
    )
    return {
        "status": "ok",
        "app_name": settings.APP_NAME,
        "version": __version__,
        "phase": "phase-10-final-release",
        "model_id": settings.HF_MODEL_ID,
        "token_configured": bool(llm_client.has_token) if llm_client is not None else False,
        "tools_registered": tools,
    }


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.BACKEND_HOST,
        port=settings.BACKEND_PORT,
        reload=True,
        reload_dirs=["app"],
    )
