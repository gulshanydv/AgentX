"""Unit tests for Python code generation, extraction, and syntax validation."""

from __future__ import annotations

import json
import unittest

import httpx

from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.tools import (
    CodeGenerationError,
    CodeGenerator,
    check_python_syntax,
    extract_python_code,
)


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        HF_TOKEN="hf_unit_test_dummy_token",
        HF_MODEL_ID="Qwen/Qwen2.5-Coder-7B-Instruct",
        HF_API_URL="https://router.huggingface.co/v1",
        MODEL_MAX_RETRIES=0,
    )


def _mock_llm_client(
    responses: list[str],
    captured: list[dict[str, object]] | None = None,
) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(json.loads(request.content.decode("utf-8")))
        content = queue.pop(0)
        return httpx.Response(
            200,
            json={
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            },
        )

    return HuggingFaceModelClient(
        settings=_make_settings(),
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0.0,
    )


class TestCodeExtractionAndSyntax(unittest.TestCase):
    """Tests for markdown extraction and syntax-validity checking."""

    def test_extract_python_fence(self) -> None:
        raw = "Here is the code:\n```python\nprint('hello')\n```\nDone."
        code, method = extract_python_code(raw)
        self.assertEqual(code, "print('hello')")
        self.assertEqual(method, "python_fence")

    def test_extract_generic_fence(self) -> None:
        raw = "```\nx = 2 + 2\nprint(x)\n```"
        code, method = extract_python_code(raw)
        self.assertEqual(code, "x = 2 + 2\nprint(x)")
        self.assertEqual(method, "generic_fence")

    def test_extract_raw_python_without_fence(self) -> None:
        raw = "import math\nprint(math.factorial(5))"
        code, method = extract_python_code(raw)
        self.assertEqual(code, raw)
        self.assertEqual(method, "raw_text")

    def test_reject_empty_and_unclosed_fence(self) -> None:
        with self.assertRaises(CodeGenerationError):
            extract_python_code("   ")
        with self.assertRaises(CodeGenerationError):
            extract_python_code("```python\n   \n```")
        with self.assertRaises(CodeGenerationError):
            extract_python_code("```python\ndef broken():\n    print(1)")

    def test_syntax_check_valid_and_invalid(self) -> None:
        valid, err = check_python_syntax("for i in range(3):\n    print(i)")
        self.assertTrue(valid)
        self.assertIsNone(err)

        invalid, err2 = check_python_syntax("def broken(:\n    pass")
        self.assertFalse(invalid)
        assert err2 is not None
        self.assertIn("SyntaxError", err2)


class TestCodeGenerator(unittest.IsolatedAsyncioTestCase):
    """Tests for CodeGenerator using a mocked HuggingFaceModelClient."""

    async def test_generate_code_for_simple_program(self) -> None:
        captured: list[dict[str, object]] = []
        client = _mock_llm_client(
            ["```python\nprint('Hello AgentX')\n```"],
            captured=captured,
        )
        generator = CodeGenerator(llm_client=client)
        async with client:
            result = await generator.generate_code(
                "Print Hello AgentX.",
                requirements="Use a single print statement.",
            )

        self.assertTrue(result.syntax_valid)
        self.assertEqual(result.code, "print('Hello AgentX')")
        self.assertEqual(result.extraction_method, "python_fence")
        body = captured[0]
        assert isinstance(body["messages"], list)
        self.assertIn("Additional requirements", body["messages"][-1]["content"])

    async def test_fix_code_includes_stderr_and_exit_code(self) -> None:
        captured: list[dict[str, object]] = []
        client = _mock_llm_client(
            ["```python\nprint(10 / 2)\n```"],
            captured=captured,
        )
        generator = CodeGenerator(llm_client=client)
        async with client:
            fixed = await generator.fix_code(
                "Divide 10 by 2.",
                failed_code="print(10 / 0)",
                error_output="ZeroDivisionError: division by zero",
                exit_code=1,
            )

        self.assertTrue(fixed.syntax_valid)
        self.assertEqual(fixed.code, "print(10 / 2)")
        user_prompt = captured[0]["messages"][-1]["content"]  # type: ignore[index]
        self.assertIn("ZeroDivisionError", user_prompt)
        self.assertIn("Exit code: 1", user_prompt)
        self.assertIn("print(10 / 0)", user_prompt)


if __name__ == "__main__":
    unittest.main()
