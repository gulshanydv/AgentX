"""Unit tests for CodeExecutor, retry/auto-correction, POST /execute, and agent wiring."""

from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient
import httpx

from app.agent import AgentOrchestrator, AgentStatus, create_default_registry
from app.api.agent import get_agent_orchestrator
from app.api.execute import get_code_executor
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app
from app.sandbox import (
    DockerSandboxRunner,
    DockerUnavailableError,
    SandboxExecutionResult,
)
from app.tools import CodeExecutor, CodeGenerator


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        HF_TOKEN="hf_unit_test_dummy_token",
        HF_MODEL_ID="Qwen/Qwen2.5-Coder-7B-Instruct",
        HF_API_URL="https://router.huggingface.co/v1",
        MODEL_MAX_RETRIES=0,
    )


def _mock_llm(responses: list[str]) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(_: httpx.Request) -> httpx.Response:
        if not queue:
            raise AssertionError("Unexpected extra LLM request.")
        return httpx.Response(
            200,
            json={
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": queue.pop(0)},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    return HuggingFaceModelClient(
        settings=_make_settings(),
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0.0,
    )


class _FakeSandboxRunner(DockerSandboxRunner):
    """Test double returning scripted SandboxExecutionResult outcomes."""

    def __init__(self, outcomes: list[SandboxExecutionResult | Exception]) -> None:
        super().__init__()
        self._outcomes = list(outcomes)
        self.executed_codes: list[str] = []

    async def execute(self, code: str) -> SandboxExecutionResult:
        self.executed_codes.append(code)
        if not self._outcomes:
            raise AssertionError("Unexpected extra sandbox execution.")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class TestCodeExecutor(unittest.IsolatedAsyncioTestCase):
    """Tests for CodeExecutor retry, validation, and structured results."""

    async def test_math_calculation_success(self) -> None:
        client = _mock_llm(["```python\nimport math\nprint(math.factorial(5))\n```"])
        sandbox = _FakeSandboxRunner(
            [SandboxExecutionResult(success=True, stdout="120", stderr="", exit_code=0, execution_time=0.25)]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        async with client:
            result = await executor.execute_task("Calculate factorial of 5.")

        self.assertTrue(result.success)
        self.assertEqual(result.stdout, "120")
        self.assertEqual(result.attempts, 1)
        self.assertIsNone(result.error)
        self.assertIn("math.factorial(5)", result.generated_code)

    async def test_loop_program_and_created_files(self) -> None:
        code = (
            "primes = [n for n in range(2, 101) if all(n % d != 0 for d in range(2, int(n**0.5) + 1))]\n"
            "open('primes.txt', 'w').write(','.join(map(str, primes)))\n"
            "print(len(primes))"
        )
        client = _mock_llm([f"```python\n{code}\n```"])
        sandbox = _FakeSandboxRunner(
            [
                SandboxExecutionResult(
                    success=True,
                    stdout="25",
                    exit_code=0,
                    execution_time=0.31,
                    created_files=["primes.txt"],
                )
            ]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        async with client:
            result = await executor.execute_task("Find primes between 1 and 100 and save to primes.txt.")

        self.assertTrue(result.success)
        self.assertEqual(result.stdout, "25")
        self.assertEqual(result.created_files, ["primes.txt"])

    async def test_syntax_error_detected_and_auto_corrected(self) -> None:
        client = _mock_llm(
            [
                "```python\nfor i in range(3)\n    print(i)\n```",  # missing colon
                "```python\nfor i in range(3):\n    print(i)\n```",  # fixed
            ]
        )
        sandbox = _FakeSandboxRunner(
            [SandboxExecutionResult(success=True, stdout="0\n1\n2", exit_code=0, execution_time=0.2)]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        async with client:
            result = await executor.execute_task("Print numbers 0 to 2.")

        self.assertTrue(result.success)
        self.assertEqual(result.attempts, 2)
        # Syntax-invalid code should NOT have launched a container.
        self.assertEqual(len(sandbox.executed_codes), 1)
        self.assertIn("SyntaxError", result.attempt_history[0].error or "")
        self.assertEqual(result.stdout, "0\n1\n2")

    async def test_runtime_error_auto_correction(self) -> None:
        client = _mock_llm(
            [
                "```python\nprint(10 / 0)\n```",
                "```python\nprint(10 / 2)\n```",
            ]
        )
        sandbox = _FakeSandboxRunner(
            [
                SandboxExecutionResult(
                    success=False,
                    stderr="ZeroDivisionError: division by zero",
                    exit_code=1,
                    execution_time=0.18,
                    error="ZeroDivisionError: division by zero",
                ),
                SandboxExecutionResult(
                    success=True,
                    stdout="5.0",
                    stderr="",
                    exit_code=0,
                    execution_time=0.15,
                ),
            ]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        async with client:
            result = await executor.execute_task("Divide 10 by 2.")

        self.assertTrue(result.success)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.stdout, "5.0")
        self.assertEqual(len(result.attempt_history), 2)
        self.assertIn("10 / 0", result.attempt_history[0].code)
        self.assertIn("10 / 2", result.attempt_history[1].code)

    async def test_max_three_attempts_hard_enforced(self) -> None:
        client = _mock_llm(
            [
                "```python\nraise ValueError('fail 1')\n```",
                "```python\nraise ValueError('fail 2')\n```",
                "```python\nraise ValueError('fail 3')\n```",
            ]
        )
        sandbox = _FakeSandboxRunner(
            [
                SandboxExecutionResult(success=False, stderr="ValueError: fail 1", exit_code=1, error="ValueError: fail 1"),
                SandboxExecutionResult(success=False, stderr="ValueError: fail 2", exit_code=1, error="ValueError: fail 2"),
                SandboxExecutionResult(success=False, stderr="ValueError: fail 3", exit_code=1, error="ValueError: fail 3"),
            ]
        )
        # Passing max_attempts=10 must still be capped at 3.
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox, max_attempts=10)
        async with client:
            result = await executor.execute_task("Always failing task.")

        self.assertFalse(result.success)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(len(result.attempt_history), 3)
        self.assertIn("fail 3", result.error or "")

    async def test_docker_unavailable_stops_immediately_without_retries(self) -> None:
        client = _mock_llm(["```python\nprint('hi')\n```"])
        sandbox = _FakeSandboxRunner([DockerUnavailableError("Docker daemon is not running.")])
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        async with client:
            result = await executor.execute_task("Print hi.")

        self.assertFalse(result.success)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.generated_code, "print('hi')")
        self.assertIn("Docker daemon is not running", result.error or "")


class TestExecuteAndAgentEndpoints(unittest.TestCase):
    """Tests for `POST /execute` and `POST /agent/chat` wired to `CodeExecutor`."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_post_execute_endpoint(self) -> None:
        client = _mock_llm(["```python\nimport math\nprint(math.factorial(5))\n```"])
        sandbox = _FakeSandboxRunner(
            [SandboxExecutionResult(success=True, stdout="120", exit_code=0, execution_time=0.4)]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        app.dependency_overrides[get_code_executor] = lambda: executor

        with TestClient(app) as api_client:
            resp = api_client.post(
                "/execute",
                json={"task": "Write a Python program to calculate factorial of 5"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["stdout"], "120")
        self.assertEqual(body["attempts"], 1)
        self.assertIn("generated_code", body)

    def test_post_execute_validation_error(self) -> None:
        with TestClient(app) as api_client:
            resp = api_client.post("/execute", json={"task": "   "})
        self.assertEqual(resp.status_code, 422)

    def test_agent_chat_triggers_execute_python_tool(self) -> None:
        tool_selection = json.dumps(
            {
                "tool_name": "execute_python",
                "arguments": {"task": "Calculate factorial of 5"},
                "reason": "User asked to run a Python program.",
            }
        )
        client = _mock_llm(
            [
                tool_selection,
                "```python\nimport math\nprint(math.factorial(5))\n```",
                "The factorial of 5 is 120.",
            ]
        )
        sandbox = _FakeSandboxRunner(
            [SandboxExecutionResult(success=True, stdout="120", exit_code=0, execution_time=0.22)]
        )
        executor = CodeExecutor(CodeGenerator(client), sandbox_runner=sandbox)
        registry = create_default_registry(code_executor=executor)
        orchestrator = AgentOrchestrator(llm_client=client, registry=registry)
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

        with TestClient(app) as api_client:
            resp = api_client.post(
                "/agent/chat",
                json={"message": "Write a Python program to calculate factorial of 5"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["status"], AgentStatus.COMPLETED.value)
        self.assertEqual(body["tool_name"], "execute_python")
        self.assertEqual(body["message"], "The factorial of 5 is 120.")
        self.assertEqual(body["tool_result"]["output"]["stdout"], "120")


if __name__ == "__main__":
    unittest.main()
