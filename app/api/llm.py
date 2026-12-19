"""FastAPI endpoints for direct LLM generation (Phase 2)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.llm import (
    ChatMessage,
    HuggingFaceModelClient,
    LLMError,
    PromptMode,
)

router = APIRouter(prefix="/llm", tags=["LLM"])


class GenerateRequest(BaseModel):
    """Request payload for `POST /llm/generate`."""

    prompt: str = Field(..., min_length=1, description="User prompt to send to the model.")
    mode: PromptMode = Field(
        default=PromptMode.GENERAL,
        description="Built-in system prompt preset.",
    )
    system_prompt: str | None = Field(
        default=None,
        description="Optional custom system prompt overriding `mode`.",
    )
    history: list[ChatMessage] | None = Field(
        default=None,
        description="Optional prior conversation messages (`system`, `user`, `assistant`).",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Optional override for sampling temperature.",
    )
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        le=32768,
        description="Optional override for maximum generated tokens.",
    )

    @field_validator("prompt")
    @classmethod
    def prompt_must_not_be_blank(cls, value: str) -> str:
        """Reject whitespace-only prompts."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("Prompt must not be empty or whitespace.")
        return stripped


class GenerateResponse(BaseModel):
    """Successful response payload for `POST /llm/generate`."""

    success: bool = True
    model: str
    response: str


class GenerateErrorResponse(BaseModel):
    """Error response payload for `POST /llm/generate`."""

    success: bool = False
    error: str
    detail: str


def get_llm_client(request: Request) -> HuggingFaceModelClient:
    """Return the shared HuggingFaceModelClient stored on application state."""
    client: HuggingFaceModelClient | None = getattr(request.app.state, "llm_client", None)
    if client is None:
        client = HuggingFaceModelClient()
        request.app.state.llm_client = client
    return client


@router.post(
    "/generate",
    response_model=GenerateResponse,
    responses={
        400: {"model": GenerateErrorResponse, "description": "Model not supported by provider."},
        401: {"model": GenerateErrorResponse, "description": "Missing or invalid HF token."},
        402: {"model": GenerateErrorResponse, "description": "Insufficient HF inference credits."},
        403: {"model": GenerateErrorResponse, "description": "Token lacks inference permissions."},
        404: {"model": GenerateErrorResponse, "description": "Model unavailable."},
        429: {"model": GenerateErrorResponse, "description": "Rate limit exceeded."},
        502: {"model": GenerateErrorResponse, "description": "Provider, network, or empty response error."},
        503: {"model": GenerateErrorResponse, "description": "Model temporarily unavailable."},
        504: {"model": GenerateErrorResponse, "description": "Request timed out."},
    },
)
async def generate_text(
    payload: GenerateRequest,
    client: HuggingFaceModelClient = Depends(get_llm_client),
) -> GenerateResponse | JSONResponse:
    """Generate a response from the configured Hugging Face model."""
    try:
        result = await client.generate(
            payload.prompt,
            mode=payload.mode,
            system_prompt=payload.system_prompt,
            history=payload.history,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
        )
    except LLMError as exc:
        status_code = exc.status_code or 502
        return JSONResponse(
            status_code=status_code,
            content=GenerateErrorResponse(
                success=False,
                error=exc.error_code,
                detail=exc.message,
            ).model_dump(),
        )

    return GenerateResponse(
        success=True,
        model=result.model,
        response=result.content,
    )
