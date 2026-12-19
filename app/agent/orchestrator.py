"""AgentX orchestrator managing routing, validation, execution, and session history."""

from __future__ import annotations

import json
import logging

from app.agent.prompts import FINAL_RESPONSE_SYSTEM_PROMPT
from app.agent.safety import (
    check_request_safety,
    sanitize_error_message,
    validate_tool_arguments_safety,
)
from app.agent.tool_registry import ToolRegistry, create_default_registry
from app.agent.tool_router import InvalidToolSelectionError, ToolRouter
from app.agent.tool_schemas import (
    AgentResponse,
    AgentStatus,
    ToolExecutionResult,
    ToolExecutionStatus,
)
from app.llm import ChatMessage, HuggingFaceModelClient, LLMError, PromptMode

logger = logging.getLogger(__name__)


class ConversationStore:
    """In-memory per-session conversation history (no database persistence in Phase 3)."""

    def __init__(self, *, max_messages: int = 20) -> None:
        self.max_messages = max(2, max_messages)
        self._sessions: dict[str, list[ChatMessage]] = {}
        self._active_files: dict[str, str] = {}

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        """Return a shallow copy of prior messages for `conversation_id`."""
        return list(self._sessions.get(conversation_id, []))

    def set_active_file(self, conversation_id: str, file_id: str | None) -> None:
        """Associate (or clear) the active uploaded `file_id` for a single session."""
        if file_id and file_id.strip():
            self._active_files[conversation_id] = file_id.strip()
        else:
            self._active_files.pop(conversation_id, None)

    def get_active_file(self, conversation_id: str) -> str | None:
        """Return the active uploaded `file_id` bound to `conversation_id`, if any."""
        return self._active_files.get(conversation_id)

    def append(self, conversation_id: str, role: str, content: str) -> None:
        """Append a validated message and trim history to `max_messages`."""
        stripped = content.strip()
        if not stripped:
            return
        history = self._sessions.setdefault(conversation_id, [])
        history.append(ChatMessage(role=role, content=stripped))  # type: ignore[arg-type]
        if len(history) > self.max_messages:
            self._sessions[conversation_id] = history[-self.max_messages :]

    def clear(self, conversation_id: str) -> None:
        """Clear stored messages and active file context for a single conversation session."""
        self._sessions.pop(conversation_id, None)
        self._active_files.pop(conversation_id, None)


def _format_missing_question(tool_name: str, missing_fields: list[str]) -> str:
    readable = ", ".join(field.replace("_", " ") for field in missing_fields)
    return (
        f"To proceed with '{tool_name}', I still need the following required "
        f"information: {readable}. Could you please provide it?"
    )


class AgentOrchestrator:
    """Coordinates the full AgentX workflow using the shared Phase 2 LLM client."""

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        *,
        registry: ToolRegistry | None = None,
        router: ToolRouter | None = None,
        conversation_store: ConversationStore | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.registry = registry or create_default_registry()
        self.router = router or ToolRouter(llm_client=llm_client, registry=self.registry)
        self.conversation_store = conversation_store or ConversationStore()

    async def handle_message(
        self,
        user_message: str,
        *,
        conversation_id: str = "default",
        file_id: str | None = None,
        update_file_context: bool = False,
    ) -> AgentResponse:
        """Process a user request end-to-end and return a structured AgentResponse."""
        cleaned_message = user_message.strip()
        if not cleaned_message:
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                message="Message must not be empty.",
                error="empty_message",
            )

        # Layer 1 safety check (kept separate from tool routing).
        safety = check_request_safety(cleaned_message)
        if not safety.allowed:
            logger.warning("Blocked unsafe request (category=%s)", safety.category)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                message=safety.reason or "This request was refused for safety reasons.",
                error="unsafe_request",
            )

        if update_file_context:
            self.conversation_store.set_active_file(conversation_id, file_id)
        elif file_id is not None and file_id.strip():
            self.conversation_store.set_active_file(conversation_id, file_id.strip())
        active_file_id = self.conversation_store.get_active_file(conversation_id)

        history = self.conversation_store.get_history(conversation_id)
        routing_message = cleaned_message
        if active_file_id:
            routing_message = (
                f"{cleaned_message}\n\n"
                f"[Session context: Active uploaded file_id is '{active_file_id}'. "
                f"If the user is asking about their uploaded file, select 'read_uploaded_file' "
                f"with file_id='{active_file_id}'.]"
            )

        # Step 1: LLM-based tool selection and JSON parsing.
        try:
            selection = await self.router.select_tool(routing_message, history=history)
        except LLMError as exc:
            safe_err = sanitize_error_message(exc.message)
            logger.warning("LLM failure during tool selection: %s", safe_err)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                message=f"Unable to process request due to an LLM API error: {safe_err}",
                error=exc.error_code,
            )
        except InvalidToolSelectionError as exc:
            logger.warning("Invalid tool-selection output: %s", exc.message)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                message=(
                    "I could not determine the right action because the model returned "
                    "an invalid structured response. Please try rephrasing your request."
                ),
                error="invalid_tool_selection",
            )

        tool_name = selection.tool_name

        # Step 2: Verify selected tool exists and is enabled.
        if not self.registry.has_tool(tool_name):
            logger.warning("Model selected unknown tool '%s'", tool_name)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=selection.arguments,
                reason=selection.reason,
                message=(
                    f"The selected tool '{tool_name}' is not supported or registered. "
                    "Please clarify what you would like AgentX to do."
                ),
                error="invalid_tool_name",
            )

        tool_def = self.registry.get(tool_name)
        if not tool_def.enabled:
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=selection.arguments,
                reason=selection.reason,
                message=f"The tool '{tool_name}' is currently disabled.",
                error="tool_disabled",
            )

        # Step 3: Validate LLM-generated arguments against the tool schema.
        validated_args, missing_fields, invalid_errors = self.registry.validate_arguments(
            tool_name,
            selection.arguments,
        )

        # Ask for clarification instead of inventing missing required arguments.
        if missing_fields or selection.needs_clarification:
            question = (
                selection.clarification_question.strip()
                if selection.clarification_question and selection.clarification_question.strip()
                else _format_missing_question(tool_name, missing_fields or ["details"])
            )
            self._record_turn(conversation_id, cleaned_message, question)
            return AgentResponse(
                success=True,
                status=AgentStatus.NEEDS_CLARIFICATION,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=selection.arguments,
                reason=selection.reason,
                missing_arguments=missing_fields,
                message=question,
            )

        if invalid_errors or validated_args is None:
            detail = "; ".join(invalid_errors) if invalid_errors else "Invalid arguments."
            msg = (
                f"I selected '{tool_name}', but some arguments were invalid ({detail}). "
                "Please check your input and try again."
            )
            self._record_turn(conversation_id, cleaned_message, msg)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=selection.arguments,
                reason=selection.reason,
                message=msg,
                error="invalid_arguments",
            )

        validated_dict = validated_args.model_dump()

        # Layer 2 safety check on structured tool arguments prior to execution.
        arg_safety = validate_tool_arguments_safety(tool_name, validated_dict)
        if not arg_safety.allowed:
            logger.warning(
                "Blocked unsafe tool arguments (tool=%s, category=%s)",
                tool_name,
                arg_safety.category,
            )
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=validated_dict,
                reason=selection.reason,
                message=arg_safety.reason or "Tool arguments were refused for safety reasons.",
                error="unsafe_request",
            )

        # Step 4a: Direct conversational response (no external tool execution).
        if tool_name == "plain_response":
            query = str(validated_dict.get("query") or cleaned_message)
            try:
                llm_reply = await self.llm_client.generate(
                    query,
                    mode=PromptMode.GENERAL,
                    history=history,
                )
            except LLMError as exc:
                return AgentResponse(
                    success=False,
                    status=AgentStatus.ERROR,
                    conversation_id=conversation_id,
                    tool_name=tool_name,
                    arguments=validated_dict,
                    reason=selection.reason,
                    message=f"Unable to generate a response due to an LLM API error: {exc.message}",
                    error=exc.error_code,
                )

            result = ToolExecutionResult(
                tool_name="plain_response",
                status=ToolExecutionStatus.COMPLETED,
                output={"response": llm_reply.content},
            )
            self._record_turn(conversation_id, cleaned_message, llm_reply.content)
            return AgentResponse(
                success=True,
                status=AgentStatus.COMPLETED,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=validated_dict,
                reason=selection.reason,
                message=llm_reply.content,
                tool_result=result,
            )

        # Step 4b: Execute tool through the central registry.
        tool_result = await self.registry.execute(tool_name, validated_args)

        if tool_result.status == ToolExecutionStatus.NOT_IMPLEMENTED:
            msg = (
                f"I understood your request and selected '{tool_name}' with validated "
                f"arguments, but this tool is not yet implemented in Phase 3. "
                f"{tool_result.error or ''}"
            ).strip()
            self._record_turn(conversation_id, cleaned_message, msg)
            return AgentResponse(
                success=False,
                status=AgentStatus.NOT_IMPLEMENTED,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=validated_dict,
                reason=selection.reason,
                message=msg,
                tool_result=tool_result,
                error="tool_not_implemented",
            )

        if tool_result.status == ToolExecutionStatus.ERROR:
            safe_err = sanitize_error_message(tool_result.error or "Unknown error.")
            msg = (
                f"Selected tool '{tool_name}' failed during execution: {safe_err}"
            )
            self._record_turn(conversation_id, cleaned_message, msg)
            return AgentResponse(
                success=False,
                status=AgentStatus.ERROR,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=validated_dict,
                reason=selection.reason,
                message=msg,
                tool_result=tool_result,
                error="tool_execution_error",
            )

        # Step 5: For `read_uploaded_file`, return the grounded analysis directly
        # so numbers/facts are not altered by a redundant second LLM rewrite.
        if (
            tool_name == "read_uploaded_file"
            and isinstance(tool_result.output, dict)
            and isinstance(tool_result.output.get("answer"), str)
        ):
            answer_text = tool_result.output["answer"]
            file_label = tool_result.output.get("file_id", "")
            history_note = f"[file_id={file_label}] {answer_text}" if file_label else answer_text
            self._record_turn(conversation_id, cleaned_message, history_note)
            return AgentResponse(
                success=True,
                status=AgentStatus.COMPLETED,
                conversation_id=conversation_id,
                tool_name=tool_name,
                arguments=validated_dict,
                reason=selection.reason,
                message=answer_text,
                tool_result=tool_result,
            )

        # Step 6: Synthesize final response from completed tool output via the LLM.
        file_meta = tool_result.output if isinstance(tool_result.output, dict) else {}
        filename = file_meta.get("filename") if isinstance(file_meta.get("filename"), str) else None
        file_type = file_meta.get("file_type") if isinstance(file_meta.get("file_type"), str) else None
        download_url = file_meta.get("download_url") if isinstance(file_meta.get("download_url"), str) else None

        final_message = await self._synthesize_final_response(
            cleaned_message,
            tool_name=tool_name,
            tool_result=tool_result,
            history=history,
        )
        self._record_turn(conversation_id, cleaned_message, final_message)
        return AgentResponse(
            success=True,
            status=AgentStatus.COMPLETED,
            conversation_id=conversation_id,
            tool_name=tool_name,
            arguments=validated_dict,
            reason=selection.reason,
            message=final_message,
            tool_result=tool_result,
            filename=filename,
            file_type=file_type,
            download_url=download_url,
        )

    async def _synthesize_final_response(
        self,
        user_message: str,
        *,
        tool_name: str,
        tool_result: ToolExecutionResult,
        history: list[ChatMessage],
    ) -> str:
        summary_prompt = (
            f"User request: {user_message}\n"
            f"Executed tool: {tool_name}\n"
            f"Tool status: {tool_result.status.value}\n"
            f"Tool output: {json.dumps(tool_result.output, ensure_ascii=False, default=str)}\n\n"
            "Write a clear, helpful response summarizing the result. "
            "If a download_url is present, include the filename and download URL."
        )
        try:
            reply = await self.llm_client.generate(
                summary_prompt,
                system_prompt=FINAL_RESPONSE_SYSTEM_PROMPT,
                history=history,
            )
            return reply.content
        except LLMError as exc:
            logger.warning(
                "Final LLM synthesis failed (tool=%s, error=%s); returning raw output summary.",
                tool_name,
                exc.message,
            )
            if isinstance(tool_result.output, dict) and tool_result.output.get("download_url"):
                summary = tool_result.output.get("summary") or f"Generated {tool_result.output.get('filename')}"
                return f"{summary} Download URL: {tool_result.output['download_url']}"
            return f"Tool '{tool_name}' completed with output: {tool_result.output}"

    def _record_turn(self, conversation_id: str, user_message: str, assistant_message: str) -> None:
        self.conversation_store.append(conversation_id, "user", user_message)
        self.conversation_store.append(conversation_id, "assistant", assistant_message)
