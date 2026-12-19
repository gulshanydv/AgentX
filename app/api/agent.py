"""FastAPI endpoint for AgentX orchestration and tool calling (Phase 3)."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.agent import AgentOrchestrator, AgentResponse, AgentStatus, create_default_registry
from app.api.execute import get_code_executor
from app.api.file_routes import get_file_analyzer
from app.api.llm import get_llm_client
from app.config import get_settings
from app.tools import ExcelGenerator, PowerPointGenerator, WordGenerator

router = APIRouter(prefix="/agent", tags=["Agent"])

_BAD_REQUEST_ERRORS = frozenset(
    {
        "empty_message",
        "invalid_tool_name",
        "invalid_arguments",
        "invalid_tool_selection",
        "tool_disabled",
        "unsafe_request",
    }
)


class AgentChatRequest(BaseModel):
    """Request payload for `POST /agent/chat`."""

    message: str = Field(..., min_length=1, description="Natural language user request.")
    conversation_id: str | None = Field(
        default=None,
        description="Optional session ID for multi-turn conversation history.",
    )
    file_id: str | None = Field(
        default=None,
        description="Optional uploaded file ID to bind to this conversation session.",
    )

    @field_validator("message")
    @classmethod
    def message_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Message must not be empty or whitespace.")
        return stripped

    @field_validator("conversation_id", "file_id")
    @classmethod
    def normalize_optional_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


def get_agent_orchestrator(request: Request) -> AgentOrchestrator:
    """Return the shared AgentOrchestrator reusing the app's Phase 2 LLM client."""
    orchestrator: AgentOrchestrator | None = getattr(
        request.app.state,
        "agent_orchestrator",
        None,
    )
    if orchestrator is None:
        settings = get_settings()
        llm_client = get_llm_client(request)
        code_executor = get_code_executor(request)
        output_dir = settings.generated_files_path
        registry = create_default_registry(
            code_executor=code_executor,
            powerpoint_generator=PowerPointGenerator(llm_client=llm_client, output_dir=output_dir),
            word_generator=WordGenerator(llm_client=llm_client, output_dir=output_dir),
            excel_generator=ExcelGenerator(llm_client=llm_client, output_dir=output_dir),
            file_analyzer=get_file_analyzer(request),
        )
        orchestrator = AgentOrchestrator(llm_client=llm_client, registry=registry)
        request.app.state.agent_orchestrator = orchestrator
    return orchestrator


@router.post(
    "/chat",
    response_model=AgentResponse,
    responses={
        400: {"model": AgentResponse, "description": "Invalid tool selection or arguments."},
        500: {"model": AgentResponse, "description": "Tool execution failure."},
        502: {"model": AgentResponse, "description": "Upstream LLM API error."},
    },
)
async def agent_chat(
    payload: AgentChatRequest,
    orchestrator: AgentOrchestrator = Depends(get_agent_orchestrator),
) -> AgentResponse | JSONResponse:
    """Route a user message through the AgentX orchestrator."""
    conversation_id = payload.conversation_id or f"session_{uuid4().hex[:12]}"
    update_file_context = "file_id" in payload.model_fields_set
    result = await orchestrator.handle_message(
        payload.message,
        conversation_id=conversation_id,
        file_id=payload.file_id,
        update_file_context=update_file_context,
    )

    if result.status == AgentStatus.ERROR:
        if result.error in _BAD_REQUEST_ERRORS:
            status_code = 400
        elif result.error == "tool_execution_error":
            status_code = 500
        else:
            status_code = 502
        return JSONResponse(status_code=status_code, content=result.model_dump())

    return result


@router.delete("/sessions/{conversation_id}")
async def clear_agent_session(
    conversation_id: str,
    orchestrator: AgentOrchestrator = Depends(get_agent_orchestrator),
) -> dict[str, object]:
    """Clear conversation history and active file binding for a single session."""
    orchestrator.conversation_store.clear(conversation_id)
    return {"success": True, "conversation_id": conversation_id, "cleared": True}
