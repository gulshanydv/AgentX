"""Unit tests for Phase 2 Hugging Face LLM integration.

Uses mocked HTTP transports so tests are deterministic and require no network access.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError

from app.api.llm import get_llm_client
from app.config import Settings
from app.llm import (
    ChatMessage,
    HuggingFaceModelClient,
    LLMAuthError,
    LLMBillingError,
    LLMEmptyResponseError,
    LLMModelUnavailableError,
    LLMNetworkError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    PromptMode,
    build_messages,
    get_system_prompt,
)
from app.main import app


def _make_success_payload(
    content: str = "def factorial(n: int) -> int:\n    return 1 if n <= 1 else n * factorial(n - 1)",
    model: str = "Qwen/Qwen2.5-Coder-7B-Instruct",
) -> dict[str, object]:
    return {
        "id": "chatcmpl-test",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 24, "total_tokens": 36},
    }


def _make_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "HF_TOKEN": "hf_unit_test_dummy_token",
        "HF_MODEL_ID": "Qwen/Qwen2.5-Coder-7B-Instruct",
        "HF_API_URL": "https://router.huggingface.co/v1",
        "HF_PROVIDER": "",
        "MODEL_TEMPERATURE": 0.2,
        "MODEL_MAX_TOKENS": 512,
        "MODEL_TIMEOUT": 10.0,
        "MODEL_MAX_RETRIES": 2,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)  # type: ignore[arg-type]


class TestConfiguration(unittest.TestCase):
    """Tests for Phase 2 Pydantic Settings loading and validation."""

    def test_load_all_llm_settings_from_env(self) -> None:
        env = {
            "HF_TOKEN": "hf_secret_example",
            "HF_MODEL_ID": "Qwen/Qwen2.5-Coder-32B-Instruct",
            "HF_API_URL": "https://router.huggingface.co/v1",
            "HF_PROVIDER": "cloudflare",
            "MODEL_TEMPERATURE": "0.5",
            "MODEL_MAX_TOKENS": "2048",
            "MODEL_TIMEOUT": "45.5",
            "MODEL_MAX_RETRIES": "3",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = Settings(_env_file=None)
        self.assertEqual(cfg.HF_TOKEN, "hf_secret_example")
        self.assertEqual(cfg.HF_MODEL_ID, "Qwen/Qwen2.5-Coder-32B-Instruct")
        self.assertEqual(cfg.HF_PROVIDER, "cloudflare")
        self.assertAlmostEqual(cfg.MODEL_TEMPERATURE, 0.5)
        self.assertEqual(cfg.MODEL_MAX_TOKENS, 2048)
        self.assertAlmostEqual(cfg.MODEL_TIMEOUT, 45.5)
        self.assertEqual(cfg.MODEL_MAX_RETRIES, 3)
        self.assertNotIn("hf_secret_example", repr(cfg))

    def test_invalid_temperature_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            _make_settings(MODEL_TEMPERATURE=3.0)


class TestPrompts(unittest.TestCase):
    """Tests for reusable prompts and conversation formatting."""

    def test_all_prompt_modes_available(self) -> None:
        for mode in PromptMode:
            prompt = get_system_prompt(mode)
            self.assertTrue(len(prompt) > 20)

    def test_invalid_prompt_mode_raises(self) -> None:
        with self.assertRaises(ValueError):
            get_system_prompt("unknown_mode")

    def test_build_messages_with_conversation_history(self) -> None:
        history = [
            {"role": "user", "content": "What is recursion?"},
            {"role": "assistant", "content": "A function calling itself."},
        ]
        messages = build_messages(
            "Show a Python example.",
            mode=PromptMode.CODE_GENERATION,
            history=history,
        )
        self.assertEqual([m.role for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[0].content, get_system_prompt(PromptMode.CODE_GENERATION))
        self.assertEqual(messages[-1].content, "Show a Python example.")

    def test_build_messages_avoids_duplicate_system_message(self) -> None:
        history = [
            ChatMessage(role="system", content="Existing system prompt."),
            ChatMessage(role="user", content="Hi"),
        ]
        messages = build_messages("Follow-up", history=history)
        self.assertEqual([m.role for m in messages], ["system", "user", "user"])
        self.assertEqual(messages[0].content, "Existing system prompt.")

        overridden = build_messages("Follow-up", system_prompt="Override system.", history=history)
        self.assertEqual([m.role for m in overridden], ["system", "user", "user"])
        self.assertEqual(overridden[0].content, "Override system.")

    def test_chat_message_rejects_invalid_role_or_blank_content(self) -> None:
        with self.assertRaises(ValidationError):
            ChatMessage(role="tool", content="invalid")  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            ChatMessage(role="user", content="   ")


class TestModelClient(unittest.IsolatedAsyncioTestCase):
    """Tests for HuggingFaceModelClient initialization, generation, and error handling."""

    def test_client_initialization_and_provider_resolution(self) -> None:
        cfg = _make_settings(HF_PROVIDER="cloudflare")
        client = HuggingFaceModelClient(settings=cfg)
        self.assertEqual(client.resolved_model, "Qwen/Qwen2.5-Coder-7B-Instruct:cloudflare")
        self.assertEqual(
            client.endpoint_url,
            "https://router.huggingface.co/v1/chat/completions",
        )
        self.assertTrue(client.has_token)
        self.assertNotIn("hf_unit_test_dummy_token", repr(client))

        direct_url_client = HuggingFaceModelClient(
            settings=_make_settings(
                HF_API_URL="https://router.huggingface.co/v1/chat/completions/"
            )
        )
        self.assertEqual(
            direct_url_client.endpoint_url,
            "https://router.huggingface.co/v1/chat/completions",
        )

    def test_parse_response_valid_and_invalid(self) -> None:
        client = HuggingFaceModelClient(settings=_make_settings())
        parsed = client.parse_response(_make_success_payload("  hello world  "))
        self.assertEqual(parsed.content, "hello world")
        self.assertEqual(parsed.model, "Qwen/Qwen2.5-Coder-7B-Instruct")
        self.assertEqual(parsed.finish_reason, "stop")

        with self.assertRaises(LLMEmptyResponseError):
            client.parse_response({"choices": []})
        with self.assertRaises(LLMEmptyResponseError):
            client.parse_response({"choices": [{"message": {"content": "   "}}]})
        with self.assertRaises(LLMProviderError):
            client.parse_response(["not-a-dict"])

    async def test_successful_generation_and_history_payload(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json=_make_success_payload("42"))

        async with HuggingFaceModelClient(
            settings=_make_settings(),
            transport=httpx.MockTransport(handler),
            retry_backoff_seconds=0.0,
        ) as client:
            result = await client.generate(
                "Multiply by 2.",
                mode=PromptMode.STRUCTURED,
                history=[
                    {"role": "user", "content": "Start with 21."},
                    {"role": "assistant", "content": "Noted: 21."},
                ],
                temperature=0.0,
                max_tokens=64,
            )

        self.assertEqual(result.content, "42")
        self.assertEqual(captured["url"], "https://router.huggingface.co/v1/chat/completions")
        self.assertEqual(captured["auth"], "Bearer hf_unit_test_dummy_token")
        body = captured["body"]
        assert isinstance(body, dict)
        self.assertEqual(body["model"], "Qwen/Qwen2.5-Coder-7B-Instruct")
        self.assertEqual(body["temperature"], 0.0)
        self.assertEqual(body["max_tokens"], 64)
        self.assertEqual(
            [m["role"] for m in body["messages"]],
            ["system", "user", "assistant", "user"],
        )

    async def test_missing_or_placeholder_token_raises_without_http_call(self) -> None:
        called = False

        def handler(_: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json=_make_success_payload())

        for bad_token in ("", "your_huggingface_token_here"):
            async with HuggingFaceModelClient(
                settings=_make_settings(HF_TOKEN=bad_token),
                transport=httpx.MockTransport(handler),
            ) as client:
                with self.assertRaises(LLMAuthError):
                    await client.generate("Hello")
        self.assertFalse(called)

    async def test_invalid_token_http_401_does_not_retry(self) -> None:
        attempts = 0

        def handler(_: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(401, json={"error": "Invalid username or password."})

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=2),
            transport=httpx.MockTransport(handler),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMAuthError) as ctx:
                await client.generate("Hello")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(attempts, 1)

    async def test_timeout_retries_then_raises(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("timed out", request=request)

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=2),
            transport=httpx.MockTransport(handler),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMTimeoutError):
                await client.generate("Hello")
        self.assertEqual(attempts, 3)

    async def test_network_error_raises_after_retries(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ConnectError("connection refused", request=request)

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=1),
            transport=httpx.MockTransport(handler),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMNetworkError):
                await client.generate("Hello")
        self.assertEqual(attempts, 2)

    async def test_api_error_mappings_and_retry_recovery(self) -> None:
        # 1. HTTP 400 model_not_supported -> LLMModelUnavailableError (no retry)
        def model_not_supported(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "The requested model is not supported by any provider.",
                        "code": "model_not_supported",
                    }
                },
            )

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=2),
            transport=httpx.MockTransport(model_not_supported),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMModelUnavailableError):
                await client.generate("Hello")

        # 2. HTTP 402 -> LLMBillingError (no retry)
        def billing_error(_: httpx.Request) -> httpx.Response:
            return httpx.Response(402, json={"error": "Purchase pre-paid credits to continue."})

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=2),
            transport=httpx.MockTransport(billing_error),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMBillingError):
                await client.generate("Hello")

        # 3. HTTP 429 retries then succeeds
        attempts = 0

        def rate_limit_then_ok(_: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, json={"error": "Too many requests."})
            return httpx.Response(200, json=_make_success_payload("recovered"))

        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=1),
            transport=httpx.MockTransport(rate_limit_then_ok),
            retry_backoff_seconds=0.0,
        ) as client:
            res = await client.generate("Hello")
        self.assertEqual(res.content, "recovered")
        self.assertEqual(attempts, 2)

        # 4. Persistent HTTP 429 -> LLMRateLimitError
        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=0),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(429, json={"error": "Rate limited."})
            ),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMRateLimitError):
                await client.generate("Hello")

        # 5. Malformed JSON -> LLMProviderError
        async with HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=0),
            transport=httpx.MockTransport(lambda _: httpx.Response(200, text="not-json")),
            retry_backoff_seconds=0.0,
        ) as client:
            with self.assertRaises(LLMProviderError):
                await client.generate("Hello")


class TestLLMEndpoint(unittest.TestCase):
    """Tests for the FastAPI `POST /llm/generate` endpoint."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_generate_endpoint_success(self) -> None:
        mock_client = HuggingFaceModelClient(
            settings=_make_settings(),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=_make_success_payload("def f(): pass"))
            ),
            retry_backoff_seconds=0.0,
        )
        app.dependency_overrides[get_llm_client] = lambda: mock_client
        with TestClient(app) as client:
            resp = client.post(
                "/llm/generate",
                json={"prompt": "Write a Python function to calculate factorial."},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "success": True,
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "response": "def f(): pass",
            },
        )

    def test_generate_endpoint_validation_error(self) -> None:
        with TestClient(app) as client:
            resp = client.post("/llm/generate", json={"prompt": "   "})
        self.assertEqual(resp.status_code, 422)

    def test_generate_endpoint_error_mapping(self) -> None:
        mock_client = HuggingFaceModelClient(
            settings=_make_settings(MODEL_MAX_RETRIES=0),
            transport=httpx.MockTransport(
                lambda _: httpx.Response(401, json={"error": "Bad token"})
            ),
            retry_backoff_seconds=0.0,
        )
        app.dependency_overrides[get_llm_client] = lambda: mock_client
        with TestClient(app) as client:
            resp = client.post("/llm/generate", json={"prompt": "Hello"})
        self.assertEqual(resp.status_code, 401)
        body = resp.json()
        self.assertFalse(body["success"])
        self.assertEqual(body["error"], "authentication_error")


if __name__ == "__main__":
    unittest.main()
