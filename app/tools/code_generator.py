"""LLM-powered Python code generation, extraction, and syntax validation."""

from __future__ import annotations

import ast
import re

from pydantic import BaseModel

from app.llm import HuggingFaceModelClient
from app.llm.prompts import SANDBOX_CODE_CORRECTION_PROMPT, SANDBOX_CODE_GENERATION_PROMPT

_PYTHON_FENCE_RE = re.compile(
    r"```(?:python|py)\s*\r?\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_GENERIC_FENCE_RE = re.compile(
    r"```\s*\r?\n(.*?)```",
    re.DOTALL,
)
_UNCLOSED_FENCE_RE = re.compile(r"```(?:python|py)?\s*\r?\n(.*)$", re.DOTALL | re.IGNORECASE)


class CodeGenerationError(Exception):
    """Raised when the LLM returns empty, incomplete, or unusable code output."""


class GeneratedCode(BaseModel):
    """Extracted Python code and syntax-validity metadata."""

    code: str
    extraction_method: str
    syntax_valid: bool
    syntax_error: str | None = None
    model: str = ""
    raw_response: str = ""


def extract_python_code(raw_response: str) -> tuple[str, str]:
    """Extract executable Python source from an LLM response.

    Returns `(code, extraction_method)`. Raises `CodeGenerationError` on empty or
    obviously truncated fenced output.
    """
    text = raw_response.strip()
    if not text:
        raise CodeGenerationError("Model returned an empty response with no Python code.")

    python_match = _PYTHON_FENCE_RE.search(text)
    if python_match:
        code = python_match.group(1).strip()
        if not code:
            raise CodeGenerationError("Markdown Python code block was empty.")
        return code, "python_fence"

    generic_match = _GENERIC_FENCE_RE.search(text)
    if generic_match:
        code = generic_match.group(1).strip()
        if not code:
            raise CodeGenerationError("Markdown code block was empty.")
        return code, "generic_fence"

    # Reject unclosed code fences as incomplete output so the retry loop can fix them.
    if _UNCLOSED_FENCE_RE.search(text):
        raise CodeGenerationError("Model output appears incomplete (unclosed markdown code fence).")

    # Allow raw Python scripts when the model omits markdown fences.
    return text, "raw_text"


def check_python_syntax(code: str) -> tuple[bool, str | None]:
    """Check Python syntax using `ast.parse`.

    IMPORTANT: This is strictly a code-validity/syntax check to catch malformed or
    incomplete scripts before launching a container. It is NOT a security boundary;
    security isolation is enforced exclusively by Docker.
    """
    if not code or not code.strip():
        return False, "Generated code is empty."
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as exc:
        line_info = f"line {exc.lineno}" if exc.lineno is not None else "unknown line"
        detail = exc.msg or "invalid syntax"
        return False, f"SyntaxError ({line_info}): {detail}"


class CodeGenerator:
    """Reusable Python code generator backed by the shared Phase 2 LLM client."""

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> None:
        self.llm_client = llm_client
        self.temperature = temperature
        self.max_tokens = max_tokens

    async def generate_code(
        self,
        task: str,
        *,
        requirements: str | None = None,
    ) -> GeneratedCode:
        """Generate a standalone Python script for `task` using the configured LLM."""
        prompt_parts = [f"Task: {task.strip()}"]
        if requirements and requirements.strip():
            prompt_parts.append(f"Additional requirements: {requirements.strip()}")
        prompt_parts.append("Generate the complete Python script now.")
        prompt = "\n".join(prompt_parts)

        response = await self.llm_client.generate(
            prompt,
            system_prompt=SANDBOX_CODE_GENERATION_PROMPT,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        return self._build_result(response.content, model=response.model)

    async def fix_code(
        self,
        task: str,
        failed_code: str,
        error_output: str,
        *,
        exit_code: int | None = None,
        requirements: str | None = None,
    ) -> GeneratedCode:
        """Ask the LLM to diagnose and return corrected Python code after a failure."""
        prompt_parts = [f"Original task: {task.strip()}"]
        if requirements and requirements.strip():
            prompt_parts.append(f"Additional requirements: {requirements.strip()}")
        prompt_parts.append(f"Exit code: {exit_code if exit_code is not None else 'N/A'}")
        prompt_parts.append(f"Error / stderr:\n{error_output.strip() or 'Unknown error'}")
        prompt_parts.append(f"Failing Python code:\n```python\n{failed_code}\n```")
        prompt_parts.append("Provide the complete corrected Python script now.")
        prompt = "\n\n".join(prompt_parts)

        response = await self.llm_client.generate(
            prompt,
            system_prompt=SANDBOX_CODE_CORRECTION_PROMPT,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        return self._build_result(response.content, model=response.model)

    @staticmethod
    def _build_result(raw_response: str, *, model: str) -> GeneratedCode:
        code, method = extract_python_code(raw_response)
        syntax_valid, syntax_error = check_python_syntax(code)
        return GeneratedCode(
            code=code,
            extraction_method=method,
            syntax_valid=syntax_valid,
            syntax_error=syntax_error,
            model=model,
            raw_response=raw_response,
        )
