"""Unit and API tests for Phase 8 VS Code FastAPI endpoints (`/vscode/*`)."""

from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient
import httpx

from app.api.llm import get_llm_client
from app.api.vscode_routes import extract_code_block
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app


def _mock_llm(responses: list[str | tuple[int, str]]) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(_: httpx.Request) -> httpx.Response:
        if not queue:
            raise AssertionError("Unexpected extra LLM request.")
        item = queue.pop(0)
        if isinstance(item, tuple):
            status_code, body = item
            return httpx.Response(status_code, json={"error": body})
        return httpx.Response(
            200,
            json={
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": item},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    return HuggingFaceModelClient(
        settings=Settings(_env_file=None, HF_TOKEN="hf_dummy", MODEL_MAX_RETRIES=0),
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0.0,
    )


class TestExtractCodeBlock(unittest.TestCase):
    """Tests for multi-language code-block extraction."""

    def test_extract_python_and_js_fences(self) -> None:
        self.assertEqual(
            extract_code_block("```python\nprint(1)\n```", "python"),
            "print(1)",
        )
        self.assertEqual(
            extract_code_block("```javascript\nconsole.log(1);\n```", "javascript"),
            "console.log(1);",
        )

    def test_reject_empty_and_incomplete_fence(self) -> None:
        with self.assertRaises(ValueError):
            extract_code_block("   ", "python")
        with self.assertRaises(ValueError):
            extract_code_block("```typescript\nconst x = 1;", "typescript")


class TestVSCodeEndpoints(unittest.TestCase):
    """Tests for `POST /vscode/explain`, `/vscode/generate`, and `/vscode/fix`."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_explain_selected_python_code(self) -> None:
        app.dependency_overrides[get_llm_client] = lambda: _mock_llm(
            ["This function computes the sum of two integers and returns it."]
        )
        with TestClient(app) as client:
            resp = client.post(
                "/vscode/explain",
                json={"code": "def add(a, b):\n    return a + b", "language": "python"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["language"], "python")
        self.assertIn("sum of two integers", body["explanation"])

    def test_generate_python_and_javascript_code(self) -> None:
        mock_client = _mock_llm(
            [
                "```python\ndef find_duplicates(items):\n    seen, dupes = set(), set()\n    for x in items:\n        (dupes if x in seen else seen).add(x)\n    return list(dupes)\n```",
                "```javascript\nfunction add(a, b) { return a + b; }\n```",
            ]
        )
        app.dependency_overrides[get_llm_client] = lambda: mock_client
        with TestClient(app) as client:
            r_py = client.post(
                "/vscode/generate",
                json={
                    "prompt": "Write a Python function to find duplicate elements in a list.",
                    "language": "python",
                },
            )
            r_js = client.post(
                "/vscode/generate",
                json={"prompt": "Write an add function.", "language": "javascript"},
            )
        self.assertEqual(r_py.status_code, 200)
        self.assertIn("def find_duplicates", r_py.json()["code"])
        self.assertNotIn("```", r_py.json()["code"])
        self.assertEqual(r_js.status_code, 200)
        self.assertIn("function add", r_js.json()["code"])

    def test_fix_syntax_and_logical_errors(self) -> None:
        syntax_fix = json.dumps(
            {
                "explanation": "Added the missing colon after the function signature.",
                "fixed_code": "def greet(name):\n    return f'Hello, {name}'",
            }
        )
        logic_fix = json.dumps(
            {
                "explanation": "Changed subtraction to addition so the function returns the sum.",
                "fixed_code": "def add(a, b):\n    return a + b",
            }
        )
        mock_client = _mock_llm([syntax_fix, logic_fix])
        app.dependency_overrides[get_llm_client] = lambda: mock_client
        with TestClient(app) as client:
            r1 = client.post(
                "/vscode/fix",
                json={
                    "code": "def greet(name)\n    return f'Hello, {name}'",
                    "language": "python",
                    "error_details": "SyntaxError: expected ':'",
                },
            )
            r2 = client.post(
                "/vscode/fix",
                json={
                    "code": "def add(a, b):\n    return a - b",
                    "language": "python",
                    "error_details": "add(2, 3) returns -1 instead of 5",
                },
            )
        self.assertEqual(r1.status_code, 200)
        self.assertIn("missing colon", r1.json()["explanation"])
        self.assertIn("def greet(name):", r1.json()["fixed_code"])
        self.assertEqual(r2.status_code, 200)
        self.assertIn("return a + b", r2.json()["fixed_code"])

    def test_fix_retries_invalid_json_then_fails_cleanly(self) -> None:
        app.dependency_overrides[get_llm_client] = lambda: _mock_llm(
            ["not json", "still invalid"]
        )
        with TestClient(app) as client:
            resp = client.post(
                "/vscode/fix",
                json={"code": "x = 1", "language": "python"},
            )
        self.assertEqual(resp.status_code, 502)
        self.assertFalse(resp.json()["success"])
        self.assertEqual(resp.json()["error"], "invalid_fix_response")

    def test_empty_code_validation_and_llm_error_handling(self) -> None:
        app.dependency_overrides[get_llm_client] = lambda: _mock_llm(
            [(402, "Purchase pre-paid credits to continue.")]
        )
        with TestClient(app) as client:
            r_empty = client.post(
                "/vscode/explain",
                json={"code": "   ", "language": "python"},
            )
            self.assertEqual(r_empty.status_code, 422)
            self.assertFalse(r_empty.json()["success"])

            r_llm_err = client.post(
                "/vscode/explain",
                json={"code": "print('hi')", "language": "python"},
            )
            self.assertEqual(r_llm_err.status_code, 402)
            self.assertFalse(r_llm_err.json()["success"])
            self.assertEqual(r_llm_err.json()["error"], "insufficient_credits")


if __name__ == "__main__":
    unittest.main()
