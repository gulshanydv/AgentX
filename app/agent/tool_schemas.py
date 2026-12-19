"""Pydantic schemas for AgentX tools, routing decisions, and orchestration responses."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


def _require_non_blank(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be empty or whitespace.")
    return stripped


class ExecutePythonArgs(BaseModel):
    """Arguments for the `execute_python` tool."""

    task: str = Field(..., min_length=1, description="Coding or computation task to solve in Python.")
    requirements: str | None = Field(
        default=None,
        description="Optional constraints, libraries, or output requirements.",
    )

    @field_validator("task")
    @classmethod
    def validate_task(cls, value: str) -> str:
        return _require_non_blank(value)


class CreatePowerPointArgs(BaseModel):
    """Arguments for the `create_powerpoint` tool."""

    topic: str = Field(..., min_length=1, description="Main topic of the presentation.")
    slide_count: int = Field(
        ...,
        ge=1,
        le=50,
        description="Number of content slides to generate (1 title slide is added separately).",
    )
    instructions: str | None = Field(
        default=None,
        description="Optional style, audience, or structure instructions.",
    )

    @field_validator("topic")
    @classmethod
    def validate_topic(cls, value: str) -> str:
        return _require_non_blank(value)


class CreateWordDocumentArgs(BaseModel):
    """Arguments for the `create_word_document` tool."""

    title: str = Field(..., min_length=1, description="Title of the Word document.")
    content: str = Field(..., min_length=1, description="Core content, outline, or topic details.")
    instructions: str | None = Field(
        default=None,
        description="Optional formatting, tone, or length instructions.",
    )

    @field_validator("title", "content")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        return _require_non_blank(value)


class CreateExcelArgs(BaseModel):
    """Arguments for the `create_excel` tool."""

    description: str = Field(..., min_length=1, description="Description of the spreadsheet to create.")
    data: list[Any] | None = Field(
        default=None,
        description="Optional rows or structured records to populate the workbook.",
    )
    instructions: str | None = Field(
        default=None,
        description="Optional sheet layout, formatting, or formula instructions.",
    )

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        return _require_non_blank(value)


class ReadUploadedFileArgs(BaseModel):
    """Arguments for the `read_uploaded_file` tool."""

    file_id: str = Field(..., min_length=1, description="Identifier or filename of the uploaded file.")
    query: str = Field(..., min_length=1, description="Question or analysis request for the file.")

    @field_validator("file_id", "query")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        return _require_non_blank(value)


class PlainResponseArgs(BaseModel):
    """Arguments for the `plain_response` conversational fallback tool."""

    query: str = Field(..., min_length=1, description="User question to answer directly.")

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        return _require_non_blank(value)


class ToolExecutionStatus(str, Enum):
    """Execution outcome returned by a registered tool."""

    COMPLETED = "completed"
    NOT_IMPLEMENTED = "not_implemented"
    ERROR = "error"


class ToolExecutionResult(BaseModel):
    """Standardized result produced by executing a registered tool."""

    tool_name: str
    status: ToolExecutionStatus
    output: Any = None
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolSelection(BaseModel):
    """Structured tool-selection decision returned by the LLM router."""

    tool_name: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="")
    needs_clarification: bool = Field(default=False)
    clarification_question: str | None = Field(default=None)

    @field_validator("tool_name")
    @classmethod
    def validate_tool_name(cls, value: str) -> str:
        return _require_non_blank(value)


class AgentStatus(str, Enum):
    """High-level orchestration state returned by AgentOrchestrator."""

    COMPLETED = "completed"
    NEEDS_CLARIFICATION = "needs_clarification"
    NOT_IMPLEMENTED = "not_implemented"
    ERROR = "error"


class AgentResponse(BaseModel):
    """Final response returned by the agent orchestrator and `POST /agent/chat`."""

    success: bool
    status: AgentStatus
    conversation_id: str
    tool_name: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    message: str
    missing_arguments: list[str] = Field(default_factory=list)
    tool_result: ToolExecutionResult | None = None
    filename: str | None = None
    file_type: str | None = None
    download_url: str | None = None
    error: str | None = None
