"""FastAPI endpoints powering the AgentX VS Code extension (Phase 8)."""

from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.safety import check_request_safety, sanitize_error_message
from app.agent.tool_router import extract_json_object
from app.api.llm import get_llm_client
from app.llm import HuggingFaceModelClient, LLMError
from app.tools.code_generator import CodeGenerationError, extract_python_code

router = APIRouter(prefix="/vscode", tags=["VS Code"])
logger = logging.getLogger(__name__)

_ANY_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+#.-]*\s*\r?\n(.*?)```", re.DOTALL)

_EXPLAIN_SYSTEM_PROMPT = """You are AgentX, a senior software engineer explaining code inside VS Code.
Provide a clear, structured explanation covering:
1. Overall purpose of the code.
2. Step-by-step logic and key operations.
3. Inputs, parameters, and return/output values.
4. Notable edge cases or potential pitfalls (briefly).
Keep the explanation concise, accurate, and easy to scan."""

_GENERATE_SYSTEM_PROMPT = """You are AgentX, a senior software engineer generating clean, idiomatic code for VS Code.
Rules:
1. Return ONLY a single code block wrapped in ```<language> ... ``` containing the requested code.
2. Write clean, readable, well-structured code following standard conventions for the requested language.
3. Do NOT include prose commentary outside the code block."""

_FIX_SYSTEM_PROMPT = """You are AgentX, an expert software debugging assistant inside VS Code.
Analyze the provided code, language, and optional error details.
Return ONLY a single valid JSON object with NO markdown fences and NO extra prose:
{
  "explanation": "<concise explanation of the root cause and what was changed>",
  "fixed_code": "<complete corrected replacement code for the selected snippet>"
}"""

_FIX_REPAIR_PROMPT = """Your previous debugging JSON response could not be parsed.
Error: {error}

Previous output:
{raw_output}

Return ONLY a valid JSON object with keys: explanation, fixed_code."""


def _require_non_blank(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be empty or whitespace.")
    return stripped


def extract_code_block(raw_text: str, language: str = "python") -> str:
    """Extract clean code for any programming language from an LLM response."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Model returned empty code output.")

    if language.strip().lower() in ("python", "py"):
        try:
            code, _ = extract_python_code(text)
            return code
        except CodeGenerationError as exc:
            raise ValueError(str(exc)) from exc

    match = _ANY_FENCE_RE.search(text)
    if match:
        code = match.group(1).strip()
        if not code:
            raise ValueError("Model returned an empty fenced code block.")
        return code

    if "```" in text:
        raise ValueError("Model output contains an incomplete markdown code fence.")

    return text


class VSCodeExplainRequest(BaseModel):
    """Request payload for `POST /vscode/explain`."""

    code: str = Field(..., min_length=1, description="Selected source code to explain.")
    language: str = Field(default="python", min_length=1, description="Programming language ID.")
    context: str | None = Field(default=None, description="Optional surrounding context or notes.")

    @field_validator("code", "language")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class VSCodeExplainResponse(BaseModel):
    """Response payload for `POST /vscode/explain`."""

    success: bool = True
    language: str
    explanation: str
    model: str


class VSCodeGenerateRequest(BaseModel):
    """Request payload for `POST /vscode/generate`."""

    prompt: str = Field(..., min_length=1, description="Description of the code to generate.")
    language: str = Field(default="python", min_length=1, description="Target programming language ID.")
    context: str | None = Field(default=None, description="Optional additional constraints or context.")

    @field_validator("prompt", "language")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class VSCodeGenerateResponse(BaseModel):
    """Response payload for `POST /vscode/generate`."""

    success: bool = True
    language: str
    code: str
    model: str


class VSCodeFixRequest(BaseModel):
    """Request payload for `POST /vscode/fix`."""

    code: str = Field(..., min_length=1, description="Selected source code containing an issue.")
    language: str = Field(default="python", min_length=1, description="Programming language ID.")
    error_details: str | None = Field(default=None, description="Optional error message or traceback.")
    instructions: str | None = Field(default=None, description="Optional extra debugging hints.")

    @field_validator("code", "language")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class VSCodeFixPayload(BaseModel):
    """Structured JSON schema expected from the LLM when fixing code."""

    explanation: str = Field(..., min_length=1)
    fixed_code: str = Field(..., min_length=1)

    @field_validator("explanation", "fixed_code")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        return _require_non_blank(value)


class VSCodeFixResponse(BaseModel):
    """Response payload for `POST /vscode/fix`."""

    success: bool = True
    language: str
    original_code: str
    fixed_code: str
    explanation: str
    model: str


def _llm_error_response(exc: LLMError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code or 502,
        content={
            "success": False,
            "error": exc.error_code,
            "detail": sanitize_error_message(exc.message),
        },
    )


@router.post("/explain", response_model=VSCodeExplainResponse)
async def explain_code(
    payload: VSCodeExplainRequest,
    client: HuggingFaceModelClient = Depends(get_llm_client),
) -> VSCodeExplainResponse | JSONResponse:
    """Explain selected code from VS Code using the shared LLM client."""
    prompt_parts = [
        f"Language: {payload.language}",
        f"Selected code:\n```{payload.language}\n{payload.code}\n```",
    ]
    if payload.context and payload.context.strip():
        prompt_parts.append(f"Additional context: {payload.context.strip()}")
    prompt_parts.append("Explain this code clearly.")

    try:
        response = await client.generate(
            "\n\n".join(prompt_parts),
            system_prompt=_EXPLAIN_SYSTEM_PROMPT,
            temperature=0.2,
            max_tokens=1024,
        )
    except LLMError as exc:
        return _llm_error_response(exc)

    return VSCodeExplainResponse(
        success=True,
        language=payload.language,
        explanation=response.content,
        model=response.model,
    )


@router.post("/generate", response_model=VSCodeGenerateResponse)
async def generate_code(
    payload: VSCodeGenerateRequest,
    client: HuggingFaceModelClient = Depends(get_llm_client),
) -> VSCodeGenerateResponse | JSONResponse:
    """Generate formatted code for a new VS Code editor tab using the shared LLM client."""
    safety = check_request_safety(payload.prompt)
    if not safety.allowed:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "unsafe_request",
                "detail": safety.reason or "Code generation request refused for safety reasons.",
            },
        )
    prompt_parts = [
        f"Target language: {payload.language}",
        f"Task: {payload.prompt}",
    ]
    if payload.context and payload.context.strip():
        prompt_parts.append(f"Additional context: {payload.context.strip()}")
    prompt_parts.append(f"Return the code wrapped in a ```{payload.language} code block.")

    try:
        response = await client.generate(
            "\n\n".join(prompt_parts),
            system_prompt=_GENERATE_SYSTEM_PROMPT,
            temperature=0.1,
            max_tokens=1536,
        )
    except LLMError as exc:
        return _llm_error_response(exc)

    try:
        extracted_code = extract_code_block(response.content, payload.language)
    except ValueError as exc:
        return JSONResponse(
            status_code=502,
            content={
                "success": False,
                "error": "invalid_code_response",
                "detail": str(exc),
            },
        )

    return VSCodeGenerateResponse(
        success=True,
        language=payload.language,
        code=extracted_code,
        model=response.model,
    )


@router.post("/fix", response_model=VSCodeFixResponse)
async def fix_code(
    payload: VSCodeFixRequest,
    client: HuggingFaceModelClient = Depends(get_llm_client),
) -> VSCodeFixResponse | JSONResponse:
    """Analyze buggy selected code and return an explanation plus corrected replacement code."""
    safety = check_request_safety(f"{payload.code}\n{payload.instructions or ''}")
    if not safety.allowed:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "unsafe_request",
                "detail": safety.reason or "Code fix request refused for safety reasons.",
            },
        )
    prompt_parts = [
        f"Language: {payload.language}",
        f"Selected code:\n```{payload.language}\n{payload.code}\n```",
    ]
    if payload.error_details and payload.error_details.strip():
        prompt_parts.append(f"Error / traceback:\n{payload.error_details.strip()}")
    if payload.instructions and payload.instructions.strip():
        prompt_parts.append(f"Additional instructions: {payload.instructions.strip()}")
    prompt_parts.append("Identify the issue and return the JSON object with `explanation` and `fixed_code`.")
    base_prompt = "\n\n".join(prompt_parts)

    last_error = ""
    last_raw = ""
    model_name = client.resolved_model

    for attempt in range(2):
        prompt = (
            base_prompt
            if attempt == 0
            else _FIX_REPAIR_PROMPT.format(error=last_error, raw_output=last_raw)
        )
        try:
            response = await client.generate(
                prompt,
                system_prompt=_FIX_SYSTEM_PROMPT,
                temperature=0.1,
                max_tokens=1536,
            )
        except LLMError as exc:
            return _llm_error_response(exc)

        model_name = response.model
        last_raw = response.content

        try:
            data = extract_json_object(last_raw)
            parsed = VSCodeFixPayload.model_validate(data)
            return VSCodeFixResponse(
                success=True,
                language=payload.language,
                original_code=payload.code,
                fixed_code=parsed.fixed_code,
                explanation=parsed.explanation,
                model=model_name,
            )
        except (ValueError, ValidationError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            logger.warning("Invalid VS Code fix JSON response (attempt=%d/2): %s", attempt + 1, last_error)

    return JSONResponse(
        status_code=502,
        content={
            "success": False,
            "error": "invalid_fix_response",
            "detail": f"Model failed to return valid fix JSON after 2 attempts: {last_error}",
        },
    )
