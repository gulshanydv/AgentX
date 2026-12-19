"""Unit tests for Phase 3 AgentX orchestration and intelligent tool calling."""

from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient
import httpx
from pydantic import BaseModel, Field

from app.agent import (
    AgentOrchestrator,
    AgentStatus,
    ToolExecutionResult,
    ToolExecutionStatus,
    ToolRegistry,
    create_default_registry,
    extract_json_object,
)
from app.api.agent import get_agent_orchestrator
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        HF_TOKEN="hf_unit_test_dummy_token",
        HF_MODEL_ID="Qwen/Qwen2.5-Coder-7B-Instruct",
        HF_API_URL="https://router.huggingface.co/v1",
        MODEL_TEMPERATURE=0.2,
        MODEL_MAX_TOKENS=512,
        MODEL_TIMEOUT=10.0,
        MODEL_MAX_RETRIES=0,
    )


def _chat_completion_response(content: str, status_code: int = 200) -> httpx.Response:
    if status_code != 200:
        return httpx.Response(status_code, json={"error": content})
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-agent-test",
            "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        },
    )


def _make_mock_client(
    responses: list[httpx.Response],
    captured_requests: list[dict[str, object]] | None = None,
) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if captured_requests is not None:
            captured_requests.append(json.loads(request.content.decode("utf-8")))
        if not queue:
            raise AssertionError("Unexpected extra LLM HTTP request.")
        return queue.pop(0)

    return HuggingFaceModelClient(
        settings=_make_settings(),
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0.0,
    )


class TestJsonExtractionAndRegistry(unittest.TestCase):
    """Tests for robust JSON parsing and central tool registry behavior."""

    def test_extract_json_handles_fences_and_prose(self) -> None:
        raw = (
            "Sure, here is the selection:\n"
            "```json\n"
            '{"tool_name": "plain_response", "arguments": {"query": "hi"}, "reason": "chat"}\n'
            "```\n"
            "Done."
        )
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["tool_name"], "plain_response")

    def test_default_registry_contains_all_six_tools(self) -> None:
        registry = create_default_registry()
        names = {tool.name for tool in registry.list_tools(enabled_only=False)}
        self.assertEqual(
            names,
            {
                "execute_python",
                "create_powerpoint",
                "create_word_document",
                "create_excel",
                "read_uploaded_file",
                "plain_response",
            },
        )

    def test_registry_allows_disabling_tools(self) -> None:
        registry = create_default_registry()
        registry.set_enabled("execute_python", False)
        enabled_names = {tool.name for tool in registry.list_tools(enabled_only=True)}
        self.assertNotIn("execute_python", enabled_names)


class TestAgentOrchestrator(unittest.IsolatedAsyncioTestCase):
    """Tests covering all 12 required Phase 3 agent scenarios."""

    async def _assert_placeholder_tool_selection(
        self,
        user_message: str,
        tool_name: str,
        arguments: dict[str, object],
        reason: str,
    ) -> None:
        payload = json.dumps(
            {"tool_name": tool_name, "arguments": arguments, "reason": reason}
        )
        client = _make_mock_client([_chat_completion_response(payload)])
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            result = await orchestrator.handle_message(user_message, conversation_id="s1")

        # Placeholder tools must never pretend they succeeded.
        self.assertFalse(result.success)
        self.assertEqual(result.status, AgentStatus.NOT_IMPLEMENTED)
        self.assertEqual(result.tool_name, tool_name)
        self.assertEqual(result.error, "tool_not_implemented")
        assert result.tool_result is not None
        self.assertEqual(result.tool_result.status, ToolExecutionStatus.NOT_IMPLEMENTED)
        for key, value in arguments.items():
            self.assertEqual(result.arguments[key], value)

    async def test_01_python_execution_tool_selection(self) -> None:
        await self._assert_placeholder_tool_selection(
            "Write a Python program to calculate factorial.",
            "execute_python",
            {"task": "Calculate factorial of a number"},
            "User requested Python code execution.",
        )

    async def test_02_powerpoint_tool_selection(self) -> None:
        await self._assert_placeholder_tool_selection(
            "Create a presentation about Generative AI with 8 slides.",
            "create_powerpoint",
            {"topic": "Generative AI", "slide_count": 8},
            "User requested a PowerPoint presentation.",
        )

    async def test_03_word_document_tool_selection(self) -> None:
        await self._assert_placeholder_tool_selection(
            "Create a Word document explaining machine learning.",
            "create_word_document",
            {"title": "Machine Learning Overview", "content": "Explain machine learning."},
            "User requested a Word document.",
        )

    async def test_04_excel_tool_selection(self) -> None:
        await self._assert_placeholder_tool_selection(
            "Create an Excel spreadsheet containing employee salaries.",
            "create_excel",
            {"description": "Employee salaries spreadsheet"},
            "User requested an Excel spreadsheet.",
        )

    async def test_05_read_uploaded_file_tool_selection(self) -> None:
        await self._assert_placeholder_tool_selection(
            "Summarize report.pdf (id: file_42).",
            "read_uploaded_file",
            {"file_id": "file_42", "query": "Summarize the report."},
            "User asked to analyze an uploaded file.",
        )

    async def test_06_plain_response_conversational_answer(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "plain_response",
                "arguments": {"query": "Explain what an AI agent is."},
                "reason": "General conceptual question.",
            }
        )
        client = _make_mock_client(
            [
                _chat_completion_response(tool_json),
                _chat_completion_response(
                    "An AI agent perceives requests, plans actions, and uses tools."
                ),
            ]
        )
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            result = await orchestrator.handle_message(
                "Explain what an AI agent is.",
                conversation_id="chat_1",
            )

        self.assertTrue(result.success)
        self.assertEqual(result.status, AgentStatus.COMPLETED)
        self.assertEqual(result.tool_name, "plain_response")
        self.assertIn("AI agent", result.message)

    async def test_07_invalid_tool_selection(self) -> None:
        tool_json = json.dumps(
            {"tool_name": "delete_database", "arguments": {}, "reason": "bad tool"}
        )
        client = _make_mock_client([_chat_completion_response(tool_json)])
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            result = await orchestrator.handle_message("Do something risky.")

        self.assertFalse(result.success)
        self.assertEqual(result.status, AgentStatus.ERROR)
        self.assertEqual(result.error, "invalid_tool_name")
        self.assertEqual(result.tool_name, "delete_database")

    async def test_08_invalid_json_retry_and_failure(self) -> None:
        # Case A: recovers on controlled retry.
        valid_json = json.dumps(
            {
                "tool_name": "plain_response",
                "arguments": {"query": "Hello"},
                "reason": "Greeting.",
            }
        )
        client_recover = _make_mock_client(
            [
                _chat_completion_response("not valid json at all"),
                _chat_completion_response(valid_json),
                _chat_completion_response("Hi! How can I help?"),
            ]
        )
        orchestrator_recover = AgentOrchestrator(llm_client=client_recover)
        async with client_recover:
            recovered = await orchestrator_recover.handle_message("Hello")
        self.assertTrue(recovered.success)
        self.assertEqual(recovered.status, AgentStatus.COMPLETED)
        self.assertEqual(recovered.message, "Hi! How can I help?")

        # Case B: fails cleanly after exhausting parse retries.
        client_fail = _make_mock_client(
            [
                _chat_completion_response("totally broken"),
                _chat_completion_response("still not json"),
            ]
        )
        orchestrator_fail = AgentOrchestrator(llm_client=client_fail)
        async with client_fail:
            failed = await orchestrator_fail.handle_message("Hello")
        self.assertFalse(failed.success)
        self.assertEqual(failed.status, AgentStatus.ERROR)
        self.assertEqual(failed.error, "invalid_tool_selection")

    async def test_09_missing_required_arguments_requests_clarification(self) -> None:
        incomplete_json = json.dumps(
            {
                "tool_name": "create_powerpoint",
                "arguments": {"topic": "Artificial Intelligence"},
                "reason": "User asked for a presentation without specifying slide count.",
            }
        )
        client = _make_mock_client([_chat_completion_response(incomplete_json)])
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            result = await orchestrator.handle_message(
                "Create a presentation about artificial intelligence.",
                conversation_id="ppt_session",
            )

        self.assertTrue(result.success)
        self.assertEqual(result.status, AgentStatus.NEEDS_CLARIFICATION)
        self.assertEqual(result.tool_name, "create_powerpoint")
        self.assertIn("slide_count", result.missing_arguments)
        self.assertIn("slide count", result.message.lower())

    async def test_10_multi_turn_conversation_preserves_history(self) -> None:
        captured: list[dict[str, object]] = []
        turn1 = json.dumps(
            {
                "tool_name": "create_powerpoint",
                "arguments": {"topic": "Artificial Intelligence"},
                "reason": "Missing slide count.",
                "needs_clarification": True,
                "clarification_question": "How many slides would you like?",
            }
        )
        turn2 = json.dumps(
            {
                "tool_name": "create_powerpoint",
                "arguments": {"topic": "Artificial Intelligence", "slide_count": 8},
                "reason": "User supplied the missing slide count.",
            }
        )
        client = _make_mock_client(
            [_chat_completion_response(turn1), _chat_completion_response(turn2)],
            captured_requests=captured,
        )
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            r1 = await orchestrator.handle_message(
                "Create a presentation about artificial intelligence.",
                conversation_id="conv_multi",
            )
            r2 = await orchestrator.handle_message(
                "8 slides.",
                conversation_id="conv_multi",
            )

        self.assertEqual(r1.status, AgentStatus.NEEDS_CLARIFICATION)
        self.assertEqual(r1.message, "How many slides would you like?")
        self.assertEqual(r2.status, AgentStatus.NOT_IMPLEMENTED)
        self.assertEqual(r2.arguments["topic"], "Artificial Intelligence")
        self.assertEqual(r2.arguments["slide_count"], 8)

        # Ensure turn 2 received turn 1's user + assistant history.
        second_messages = captured[1]["messages"]
        assert isinstance(second_messages, list)
        roles = [m["role"] for m in second_messages]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertIn("How many slides would you like?", second_messages[2]["content"])

    async def test_11_tool_execution_error_handled(self) -> None:
        class BoomArgs(BaseModel):
            text: str = Field(..., min_length=1)

        def boom_handler(_: BaseModel) -> ToolExecutionResult:
            raise RuntimeError("Simulated tool failure")

        registry = ToolRegistry()
        registry.register_tool(
            name="boom_tool",
            description="Always fails for testing.",
            args_schema=BoomArgs,
            handler=boom_handler,
        )
        tool_json = json.dumps(
            {"tool_name": "boom_tool", "arguments": {"text": "go"}, "reason": "test"}
        )
        client = _make_mock_client([_chat_completion_response(tool_json)])
        orchestrator = AgentOrchestrator(llm_client=client, registry=registry)
        async with client:
            result = await orchestrator.handle_message("Trigger boom.")

        self.assertFalse(result.success)
        self.assertEqual(result.status, AgentStatus.ERROR)
        self.assertEqual(result.error, "tool_execution_error")
        self.assertIn("Simulated tool failure", result.message)

    async def test_12_llm_api_failure_handled(self) -> None:
        client = _make_mock_client(
            [_chat_completion_response("Provider overloaded", status_code=502)]
        )
        orchestrator = AgentOrchestrator(llm_client=client)
        async with client:
            result = await orchestrator.handle_message("Explain recursion.")

        self.assertFalse(result.success)
        self.assertEqual(result.status, AgentStatus.ERROR)
        self.assertEqual(result.error, "provider_error")
        self.assertIn("LLM API error", result.message)

    async def test_custom_completed_tool_synthesizes_final_response(self) -> None:
        class AddArgs(BaseModel):
            a: int
            b: int

        def add_handler(args: BaseModel) -> ToolExecutionResult:
            data = args.model_dump()
            return ToolExecutionResult(
                tool_name="add_numbers",
                status=ToolExecutionStatus.COMPLETED,
                output={"sum": data["a"] + data["b"]},
            )

        registry = create_default_registry()
        registry.register_tool(
            name="add_numbers",
            description="Add two integers.",
            args_schema=AddArgs,
            handler=add_handler,
        )
        tool_json = json.dumps(
            {"tool_name": "add_numbers", "arguments": {"a": 19, "b": 23}, "reason": "addition"}
        )
        client = _make_mock_client(
            [
                _chat_completion_response(tool_json),
                _chat_completion_response("The sum of 19 and 23 is 42."),
            ]
        )
        orchestrator = AgentOrchestrator(llm_client=client, registry=registry)
        async with client:
            result = await orchestrator.handle_message("Add 19 and 23.")

        self.assertTrue(result.success)
        self.assertEqual(result.status, AgentStatus.COMPLETED)
        self.assertEqual(result.tool_name, "add_numbers")
        self.assertEqual(result.message, "The sum of 19 and 23 is 42.")


class TestAgentEndpoint(unittest.TestCase):
    """Tests for the FastAPI `POST /agent/chat` endpoint."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_agent_chat_endpoint_plain_response(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "plain_response",
                "arguments": {"query": "What is AgentX?"},
                "reason": "General question.",
            }
        )
        client = _make_mock_client(
            [
                _chat_completion_response(tool_json),
                _chat_completion_response("AgentX is an AI assistant."),
            ]
        )
        orchestrator = AgentOrchestrator(llm_client=client)
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

        with TestClient(app) as api_client:
            resp = api_client.post(
                "/agent/chat",
                json={"message": "What is AgentX?", "conversation_id": "session_123"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["tool_name"], "plain_response")
        self.assertEqual(body["conversation_id"], "session_123")
        self.assertEqual(body["message"], "AgentX is an AI assistant.")

    def test_agent_chat_endpoint_placeholder_returns_not_implemented(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "create_powerpoint",
                "arguments": {"topic": "Generative AI", "slide_count": 8},
                "reason": "Presentation requested.",
            }
        )
        client = _make_mock_client([_chat_completion_response(tool_json)])
        orchestrator = AgentOrchestrator(llm_client=client)
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

        with TestClient(app) as api_client:
            resp = api_client.post(
                "/agent/chat",
                json={
                    "message": "Create a presentation about Generative AI with 8 slides",
                    "conversation_id": "session_123",
                },
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body["success"])
        self.assertEqual(body["status"], "not_implemented")
        self.assertEqual(body["tool_name"], "create_powerpoint")
        self.assertEqual(body["arguments"]["slide_count"], 8)

    def test_agent_chat_endpoint_validation_error(self) -> None:
        with TestClient(app) as api_client:
            resp = api_client.post("/agent/chat", json={"message": "   "})
        self.assertEqual(resp.status_code, 422)

    def test_agent_chat_endpoint_maps_llm_error_to_502(self) -> None:
        client = _make_mock_client(
            [_chat_completion_response("Upstream failure", status_code=500)]
        )
        orchestrator = AgentOrchestrator(llm_client=client)
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

        with TestClient(app) as api_client:
            resp = api_client.post("/agent/chat", json={"message": "Hello"})
        self.assertEqual(resp.status_code, 502)
        self.assertFalse(resp.json()["success"])


if __name__ == "__main__":
    unittest.main()
