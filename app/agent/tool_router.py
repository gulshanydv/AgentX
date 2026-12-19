"""LLM-based intelligent tool selection and structured JSON parsing."""

from __future__ import annotations

from collections.abc import Sequence
import json
import logging
import re

from pydantic import ValidationError

from app.agent.prompts import JSON_REPAIR_PROMPT, build_tool_selection_prompt
from app.agent.tool_registry import ToolRegistry
from app.agent.tool_schemas import ToolSelection
from app.llm import ChatMessage, HuggingFaceModelClient

logger = logging.getLogger(__name__)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class InvalidToolSelectionError(Exception):
    """Raised when the LLM fails to return valid structured tool-selection JSON."""

    def __init__(self, message: str, *, raw_output: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.raw_output = raw_output


def extract_json_object(raw_text: str) -> dict[str, object]:
    """Extract a single JSON object from raw LLM output.

    Supports plain JSON, markdown-fenced ```json blocks, and JSON embedded in prose.
    """
    text = raw_text.strip()
    if not text:
        raise ValueError("Model returned empty tool-selection output.")

    # 1. Direct JSON parse.
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 2. Markdown code-fence extraction.
    fenced = _FENCED_JSON_RE.search(text)
    if fenced:
        candidate = fenced.group(1)
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    # 3. First balanced `{ ... }` object scan using JSONDecoder.
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            parsed, _ = decoder.raw_decode(text[start:])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        start = text.find("{", start + 1)

    raise ValueError("No valid JSON object found in model output.")


class ToolRouter:
    """Selects the appropriate registered tool using the shared HuggingFaceModelClient."""

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        registry: ToolRegistry,
        *,
        max_parse_retries: int = 1,
        temperature: float = 0.0,
        max_tokens: int = 2048,
    ) -> None:
        self.llm_client = llm_client
        self.registry = registry
        self.max_parse_retries = max(0, max_parse_retries)
        self.temperature = temperature
        self.max_tokens = max_tokens

    def parse_selection(self, raw_text: str) -> ToolSelection:
        """Parse and schema-validate a raw LLM tool-selection string."""
        data = extract_json_object(raw_text)
        return ToolSelection.model_validate(data)

    async def select_tool(
        self,
        user_message: str,
        *,
        history: Sequence[ChatMessage] | None = None,
    ) -> ToolSelection:
        """Use the LLM to select a tool and extract arguments from user input + history.

        Retries up to `max_parse_retries` times if the model returns invalid JSON or
        a structure failing `ToolSelection` validation.
        """
        schemas = self.registry.get_tool_schemas(enabled_only=True)
        system_prompt = build_tool_selection_prompt(schemas)

        last_error = ""
        last_raw = ""

        for attempt in range(self.max_parse_retries + 1):
            if attempt == 0:
                prompt = user_message
                call_history = list(history) if history else None
            else:
                logger.warning(
                    "Retrying tool-selection JSON parse (attempt=%d/%d, error=%s)",
                    attempt + 1,
                    self.max_parse_retries + 1,
                    last_error,
                )
                prompt = JSON_REPAIR_PROMPT.format(error=last_error, raw_output=last_raw)
                call_history = [
                    *(history or []),
                    ChatMessage(role="user", content=user_message),
                ]

            llm_response = await self.llm_client.generate(
                prompt,
                system_prompt=system_prompt,
                history=call_history,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
            last_raw = llm_response.content
            if llm_response.finish_reason == "length":
                logger.warning(
                    "Tool-selection output truncated (finish_reason=length, max_tokens=%d, attempt=%d/%d)",
                    self.max_tokens,
                    attempt + 1,
                    self.max_parse_retries + 1,
                )

            try:
                return self.parse_selection(last_raw)
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_error = str(exc)

        raise InvalidToolSelectionError(
            f"Model failed to produce valid tool-selection JSON after "
            f"{self.max_parse_retries + 1} attempt(s): {last_error}",
            raw_output=last_raw,
        )
