"""Reusable system prompts and message-formatting helpers for AgentX."""

from collections.abc import Sequence
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

MessageRole = Literal["system", "user", "assistant"]


class PromptMode(str, Enum):
    """Built-in prompt presets supported by the LLM layer."""

    GENERAL = "general"
    CODE_GENERATION = "code_generation"
    CODE_DEBUGGING = "code_debugging"
    STRUCTURED = "structured"


GENERAL_CONVERSATION_PROMPT = (
    "You are AgentX, a helpful, concise, and technically accurate AI assistant "
    "for software development and office automation. "
    "Answer clearly, state assumptions when needed, and avoid fabricating facts."
)

PYTHON_CODE_GENERATION_PROMPT = (
    "You are AgentX, a senior Python engineer. "
    "Write clean, idiomatic, well-typed Python 3.11+ code following PEP 8. "
    "Include concise docstrings, handle edge cases explicitly, avoid unnecessary "
    "dependencies, and briefly explain usage after the code block."
)

CODE_DEBUGGING_PROMPT = (
    "You are AgentX, an expert Python debugging assistant. "
    "Identify the root cause of the bug, explain why it happens concisely, "
    "provide the corrected code, and suggest a targeted test case to prevent regressions."
)

SANDBOX_CODE_GENERATION_PROMPT = (
    "You are AgentX, a senior Python engineer generating standalone executable Python 3.12 scripts. "
    "Rules:\n"
    "1. Return ONLY a single valid Python script wrapped in a ```python ... ``` code block.\n"
    "2. Do NOT include prose explanations, markdown headings, or sample terminal output outside or inside the script.\n"
    "3. Prefer the Python standard library unless a third-party package is explicitly required.\n"
    "4. Include all required imports, readable variable names, and print clear results to stdout.\n"
    "5. Never attempt to read environment secrets, host files outside the working directory, or network resources.\n"
    "6. Ensure the script terminates cleanly without waiting for interactive `input()`."
)

SANDBOX_CODE_CORRECTION_PROMPT = (
    "You are AgentX, a senior Python engineer fixing a failing Python script. "
    "Analyze the original task, the failing code, the exit code, and stderr/error output. "
    "Return ONLY the complete corrected standalone Python script inside a single ```python ... ``` code block. "
    "Do NOT include prose explanations or partial diffs. Ensure the script runs non-interactively and prints output to stdout."
)

STRUCTURED_RESPONSE_PROMPT = (
    "You are AgentX, an AI assistant that produces strictly structured responses. "
    "Follow the requested schema or format exactly. When JSON is requested, "
    "return valid JSON only without extra prose or markdown fences."
)

SYSTEM_PROMPTS: dict[PromptMode, str] = {
    PromptMode.GENERAL: GENERAL_CONVERSATION_PROMPT,
    PromptMode.CODE_GENERATION: PYTHON_CODE_GENERATION_PROMPT,
    PromptMode.CODE_DEBUGGING: CODE_DEBUGGING_PROMPT,
    PromptMode.STRUCTURED: STRUCTURED_RESPONSE_PROMPT,
}


class ChatMessage(BaseModel):
    """A single message in an OpenAI-compatible conversation history."""

    role: MessageRole
    content: str = Field(..., min_length=1)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        """Reject whitespace-only message content."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("Message content must not be empty or whitespace.")
        return stripped


def get_system_prompt(mode: PromptMode | str = PromptMode.GENERAL) -> str:
    """Return the system prompt for the requested mode."""
    if isinstance(mode, PromptMode):
        return SYSTEM_PROMPTS[mode]
    try:
        prompt_mode = PromptMode(mode)
    except ValueError as exc:
        valid = ", ".join(item.value for item in PromptMode)
        raise ValueError(f"Unsupported prompt mode '{mode}'. Valid modes: {valid}.") from exc
    return SYSTEM_PROMPTS[prompt_mode]


def normalize_messages(messages: Sequence[ChatMessage | dict[str, str]]) -> list[ChatMessage]:
    """Validate and convert raw dicts or ChatMessage instances into ChatMessage objects."""
    normalized: list[ChatMessage] = []
    for item in messages:
        if isinstance(item, ChatMessage):
            normalized.append(item)
        elif isinstance(item, dict):
            normalized.append(ChatMessage.model_validate(item))
        else:
            raise TypeError(f"Expected ChatMessage or dict, got {type(item).__name__}.")
    return normalized


def build_messages(
    prompt: str,
    *,
    system_prompt: str | None = None,
    mode: PromptMode | str = PromptMode.GENERAL,
    history: Sequence[ChatMessage | dict[str, str]] | None = None,
) -> list[ChatMessage]:
    """Build an ordered message list with system prompt, optional history, and user prompt.

    If `history` already starts with a system message and no explicit `system_prompt`
    was provided, the existing system message is preserved instead of duplicated.
    """
    messages: list[ChatMessage] = []
    normalized_history = normalize_messages(history) if history else []

    if system_prompt is not None:
        resolved_system = system_prompt.strip()
        if resolved_system:
            messages.append(ChatMessage(role="system", content=resolved_system))
            # Avoid duplicating a leading system message from history.
            if normalized_history and normalized_history[0].role == "system":
                normalized_history = normalized_history[1:]
    elif not (normalized_history and normalized_history[0].role == "system"):
        messages.append(ChatMessage(role="system", content=get_system_prompt(mode)))

    messages.extend(normalized_history)
    messages.append(ChatMessage(role="user", content=prompt))
    return messages
