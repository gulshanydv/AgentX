"""Central tool registry with schema validation and Phase 3 placeholder adapters."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from app.agent.tool_schemas import (
    CreateExcelArgs,
    CreatePowerPointArgs,
    CreateWordDocumentArgs,
    ExecutePythonArgs,
    PlainResponseArgs,
    ReadUploadedFileArgs,
    ToolExecutionResult,
    ToolExecutionStatus,
)

if TYPE_CHECKING:
    from app.tools.code_executor import CodeExecutor
    from app.tools.excel_generator import ExcelGenerator
    from app.tools.file_analyzer import FileAnalyzer
    from app.tools.powerpoint_generator import PowerPointGenerator
    from app.tools.word_generator import WordGenerator

logger = logging.getLogger(__name__)

ToolHandler = Callable[[BaseModel], ToolExecutionResult | Awaitable[ToolExecutionResult]]


@dataclass(slots=True)
class ToolDefinition:
    """Metadata, validation schema, and execution handler for a registered tool."""

    name: str
    description: str
    args_schema: type[BaseModel]
    handler: ToolHandler
    enabled: bool = True

    def to_schema_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable tool specification for LLM routing."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.args_schema.model_json_schema(),
        }


class ToolNotFoundError(KeyError):
    """Raised when attempting to access a tool that is not registered."""


class ToolDisabledError(RuntimeError):
    """Raised when attempting to execute a tool that is currently disabled."""


class ToolRegistry:
    """Registry managing available AgentX tools without coupling to the orchestrator."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition, *, overwrite: bool = False) -> None:
        """Register a new ToolDefinition."""
        if definition.name in self._tools and not overwrite:
            raise ValueError(f"Tool '{definition.name}' is already registered.")
        self._tools[definition.name] = definition

    def register_tool(
        self,
        *,
        name: str,
        description: str,
        args_schema: type[BaseModel],
        handler: ToolHandler,
        enabled: bool = True,
        overwrite: bool = False,
    ) -> None:
        """Convenience method for registering a tool from individual fields."""
        self.register(
            ToolDefinition(
                name=name,
                description=description,
                args_schema=args_schema,
                handler=handler,
                enabled=enabled,
            ),
            overwrite=overwrite,
        )

    def unregister(self, name: str) -> None:
        """Remove a tool from the registry if present."""
        self._tools.pop(name, None)

    def set_enabled(self, name: str, enabled: bool) -> None:
        """Enable or disable an existing registered tool."""
        tool = self.get(name)
        tool.enabled = enabled

    def get(self, name: str) -> ToolDefinition:
        """Retrieve a tool definition by name."""
        if name not in self._tools:
            raise ToolNotFoundError(f"Tool '{name}' is not registered.")
        return self._tools[name]

    def has_tool(self, name: str) -> bool:
        """Return True if a tool name exists in the registry."""
        return name in self._tools

    def list_tools(self, *, enabled_only: bool = True) -> list[ToolDefinition]:
        """Return registered tools, optionally filtering to enabled ones."""
        tools = list(self._tools.values())
        if enabled_only:
            return [tool for tool in tools if tool.enabled]
        return tools

    def get_tool_schemas(self, *, enabled_only: bool = True) -> list[dict[str, Any]]:
        """Return JSON schemas for all (or enabled) registered tools."""
        return [tool.to_schema_dict() for tool in self.list_tools(enabled_only=enabled_only)]

    def validate_arguments(
        self,
        name: str,
        raw_arguments: dict[str, Any],
    ) -> tuple[BaseModel | None, list[str], list[str]]:
        """Validate raw LLM-generated arguments against a tool's Pydantic schema.

        Returns a tuple of `(validated_model, missing_fields, invalid_errors)`.
        """
        tool = self.get(name)
        try:
            validated = tool.args_schema.model_validate(raw_arguments)
            return validated, [], []
        except ValidationError as exc:
            missing_fields: list[str] = []
            invalid_errors: list[str] = []
            for err in exc.errors():
                loc = ".".join(str(part) for part in err.get("loc", ()))
                err_type = err.get("type", "")
                if err_type == "missing":
                    if loc:
                        missing_fields.append(loc)
                elif (
                    err_type in ("string_too_short", "value_error")
                    and loc in tool.args_schema.model_fields
                    and tool.args_schema.model_fields[loc].is_required()
                    and (
                        raw_arguments.get(loc) is None
                        or (isinstance(raw_arguments.get(loc), str) and not raw_arguments[loc].strip())
                    )
                ):
                    missing_fields.append(loc)
                else:
                    msg = err.get("msg", "Invalid value")
                    invalid_errors.append(f"{loc}: {msg}" if loc else msg)
            return None, missing_fields, invalid_errors

    async def execute(self, name: str, arguments: BaseModel) -> ToolExecutionResult:
        """Execute a registered enabled tool with validated arguments."""
        tool = self.get(name)
        if not tool.enabled:
            raise ToolDisabledError(f"Tool '{name}' is currently disabled.")

        try:
            outcome = tool.handler(arguments)
            if inspect.isawaitable(outcome):
                return await outcome
            return outcome
        except Exception as exc:
            logger.exception("Tool execution failed (tool=%s)", name)
            return ToolExecutionResult(
                tool_name=name,
                status=ToolExecutionStatus.ERROR,
                error=f"{type(exc).__name__}: {exc}",
            )


def _make_placeholder_handler(tool_name: str, planned_phase: str) -> ToolHandler:
    """Create an honest placeholder adapter that reports NOT_IMPLEMENTED."""

    def _placeholder(arguments: BaseModel) -> ToolExecutionResult:
        return ToolExecutionResult(
            tool_name=tool_name,
            status=ToolExecutionStatus.NOT_IMPLEMENTED,
            output=None,
            error=(
                f"Tool '{tool_name}' is defined as a Phase 3 interface only and is not yet "
                f"implemented (planned for {planned_phase})."
            ),
            metadata={
                "planned_phase": planned_phase,
                "validated_arguments": arguments.model_dump(),
            },
        )

    return _placeholder


def _plain_response_handler(arguments: BaseModel) -> ToolExecutionResult:
    """Return the validated query payload; conversational generation runs in the orchestrator."""
    return ToolExecutionResult(
        tool_name="plain_response",
        status=ToolExecutionStatus.COMPLETED,
        output={"query": arguments.model_dump().get("query", "")},
    )


def _make_execute_python_handler(code_executor: CodeExecutor) -> ToolHandler:
    """Create an async tool handler backed by the Phase 4 CodeExecutor."""

    async def _execute_python(arguments: BaseModel) -> ToolExecutionResult:
        args = ExecutePythonArgs.model_validate(arguments.model_dump())
        exec_result = await code_executor.execute_task(
            args.task,
            requirements=args.requirements,
        )
        if exec_result.success:
            return ToolExecutionResult(
                tool_name="execute_python",
                status=ToolExecutionStatus.COMPLETED,
                output=exec_result.model_dump(),
            )
        return ToolExecutionResult(
            tool_name="execute_python",
            status=ToolExecutionStatus.ERROR,
            output=exec_result.model_dump(),
            error=exec_result.error or "Python code execution failed.",
        )

    return _execute_python


def _make_powerpoint_handler(generator: PowerPointGenerator) -> ToolHandler:
    """Create an async tool handler backed by PowerPointGenerator."""

    async def _create_powerpoint(arguments: BaseModel) -> ToolExecutionResult:
        args = CreatePowerPointArgs.model_validate(arguments.model_dump())
        try:
            file_result = await generator.generate(
                args.topic,
                args.slide_count,
                instructions=args.instructions,
            )
            return ToolExecutionResult(
                tool_name="create_powerpoint",
                status=ToolExecutionStatus.COMPLETED,
                output=file_result.model_dump(),
            )
        except Exception as exc:
            logger.exception("PowerPoint generation failed")
            return ToolExecutionResult(
                tool_name="create_powerpoint",
                status=ToolExecutionStatus.ERROR,
                error=str(exc),
            )

    return _create_powerpoint


def _make_word_handler(generator: WordGenerator) -> ToolHandler:
    """Create an async tool handler backed by WordGenerator."""

    async def _create_word_document(arguments: BaseModel) -> ToolExecutionResult:
        args = CreateWordDocumentArgs.model_validate(arguments.model_dump())
        try:
            file_result = await generator.generate(
                args.title,
                args.content,
                instructions=args.instructions,
            )
            return ToolExecutionResult(
                tool_name="create_word_document",
                status=ToolExecutionStatus.COMPLETED,
                output=file_result.model_dump(),
            )
        except Exception as exc:
            logger.exception("Word document generation failed")
            return ToolExecutionResult(
                tool_name="create_word_document",
                status=ToolExecutionStatus.ERROR,
                error=str(exc),
            )

    return _create_word_document


def _make_excel_handler(generator: ExcelGenerator) -> ToolHandler:
    """Create an async tool handler backed by ExcelGenerator."""

    async def _create_excel(arguments: BaseModel) -> ToolExecutionResult:
        args = CreateExcelArgs.model_validate(arguments.model_dump())
        try:
            file_result = await generator.generate(
                args.description,
                data=args.data,
                instructions=args.instructions,
            )
            return ToolExecutionResult(
                tool_name="create_excel",
                status=ToolExecutionStatus.COMPLETED,
                output=file_result.model_dump(),
            )
        except Exception as exc:
            logger.exception("Excel generation failed")
            return ToolExecutionResult(
                tool_name="create_excel",
                status=ToolExecutionStatus.ERROR,
                error=str(exc),
            )

    return _create_excel


def _make_file_reader_handler(analyzer: FileAnalyzer) -> ToolHandler:
    """Create an async tool handler backed by FileAnalyzer."""

    async def _read_uploaded_file(arguments: BaseModel) -> ToolExecutionResult:
        args = ReadUploadedFileArgs.model_validate(arguments.model_dump())
        try:
            analysis = await analyzer.analyze(args.file_id, args.query)
            return ToolExecutionResult(
                tool_name="read_uploaded_file",
                status=ToolExecutionStatus.COMPLETED,
                output=analysis.model_dump(),
            )
        except Exception as exc:
            logger.warning("Uploaded file analysis failed (file_id=%s): %s", args.file_id, exc)
            return ToolExecutionResult(
                tool_name="read_uploaded_file",
                status=ToolExecutionStatus.ERROR,
                error=str(exc),
            )

    return _read_uploaded_file


def create_default_registry(
    *,
    code_executor: CodeExecutor | None = None,
    powerpoint_generator: PowerPointGenerator | None = None,
    word_generator: WordGenerator | None = None,
    excel_generator: ExcelGenerator | None = None,
    file_analyzer: FileAnalyzer | None = None,
) -> ToolRegistry:
    """Create and populate the default AgentX tool registry with all six tools.

    Live handlers are attached for any provided Phase 4/5/6 executor, generator, or
    analyzer; omitted ones fall back to honest `not_implemented` placeholder adapters.
    """
    registry = ToolRegistry()

    execute_python_handler = (
        _make_execute_python_handler(code_executor)
        if code_executor is not None
        else _make_placeholder_handler("execute_python", "Phase 4 (Python sandbox)")
    )
    powerpoint_handler = (
        _make_powerpoint_handler(powerpoint_generator)
        if powerpoint_generator is not None
        else _make_placeholder_handler("create_powerpoint", "Phase 5 (PowerPoint generator)")
    )
    word_handler = (
        _make_word_handler(word_generator)
        if word_generator is not None
        else _make_placeholder_handler("create_word_document", "Phase 5 (Word generator)")
    )
    excel_handler = (
        _make_excel_handler(excel_generator)
        if excel_generator is not None
        else _make_placeholder_handler("create_excel", "Phase 5 (Excel generator)")
    )
    file_reader_handler = (
        _make_file_reader_handler(file_analyzer)
        if file_analyzer is not None
        else _make_placeholder_handler("read_uploaded_file", "Phase 6 (File reader)")
    )

    registry.register_tool(
        name="execute_python",
        description="Generate and execute Python code in an isolated Docker sandbox.",
        args_schema=ExecutePythonArgs,
        handler=execute_python_handler,
    )
    registry.register_tool(
        name="create_powerpoint",
        description="Generate a PowerPoint (.pptx) presentation on a topic with a specified content slide count (title slide added separately).",
        args_schema=CreatePowerPointArgs,
        handler=powerpoint_handler,
    )
    registry.register_tool(
        name="create_word_document",
        description="Generate a formatted Word (.docx) document with headings, paragraphs, lists, and tables.",
        args_schema=CreateWordDocumentArgs,
        handler=word_handler,
    )
    registry.register_tool(
        name="create_excel",
        description="Generate a formatted Excel (.xlsx) spreadsheet with headers, data, and working Excel formulas.",
        args_schema=CreateExcelArgs,
        handler=excel_handler,
    )
    registry.register_tool(
        name="read_uploaded_file",
        description="Read and analyze a previously uploaded CSV or TXT file strictly by its file_id and query.",
        args_schema=ReadUploadedFileArgs,
        handler=file_reader_handler,
    )
    registry.register_tool(
        name="plain_response",
        description="Answer general conversational questions without invoking external tools.",
        args_schema=PlainResponseArgs,
        handler=_plain_response_handler,
    )

    return registry
