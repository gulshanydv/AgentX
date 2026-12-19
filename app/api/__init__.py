"""FastAPI route definitions and request/response schemas."""

from app.api.agent import router as agent_router
from app.api.execute import router as execute_router
from app.api.file_routes import router as file_routes_router
from app.api.files import router as files_router
from app.api.llm import router as llm_router
from app.api.vscode_routes import router as vscode_router

__all__ = [
    "agent_router",
    "execute_router",
    "file_routes_router",
    "files_router",
    "llm_router",
    "vscode_router",
]
