"""Reusable asynchronous client for Hugging Face Inference Providers."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.llm.prompts import ChatMessage, PromptMode, build_messages, normalize_messages

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
_PLACEHOLDER_TOKENS = frozenset(
    {
        "your_huggingface_token_here",
        "hf_your_token_here",
        "your_groq_api_key_here",
        "your_openrouter_api_key_here",
    }
)


class LLMError(Exception):
    """Base exception for LLM client failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str = "llm_error",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code


class LLMAuthError(LLMError):
    """Raised when the Hugging Face API token is missing, invalid, or unauthorized."""

    def __init__(self, message: str, *, status_code: int = 401) -> None:
        super().__init__(message, status_code=status_code, error_code="authentication_error")


class LLMBillingError(LLMError):
    """Raised when the Hugging Face account has insufficient inference credits."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=402, error_code="insufficient_credits")


class LLMRateLimitError(LLMError):
    """Raised when the Hugging Face provider returns HTTP 429."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=429, error_code="rate_limit_exceeded")


class LLMModelUnavailableError(LLMError):
    """Raised when the requested model is unsupported, missing, or unavailable."""

    def __init__(self, message: str, *, status_code: int = 503) -> None:
        super().__init__(message, status_code=status_code, error_code="model_unavailable")


class LLMTimeoutError(LLMError):
    """Raised when a request to the Hugging Face API times out."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=504, error_code="request_timeout")


class LLMNetworkError(LLMError):
    """Raised when a network or transport error prevents reaching the provider."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=502, error_code="network_error")


class LLMProviderError(LLMError):
    """Raised when the provider returns an unexpected or malformed response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        error_code: str = "provider_error",
    ) -> None:
        super().__init__(message, status_code=status_code, error_code=error_code)


class LLMEmptyResponseError(LLMError):
    """Raised when the provider succeeds but returns no usable text content."""

    def __init__(self, message: str = "The model returned an empty response.") -> None:
        super().__init__(message, status_code=502, error_code="empty_response")


class LLMResponse(BaseModel):
    """Structured response parsed from a chat-completions API call."""

    model: str
    content: str
    finish_reason: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)


def _extract_error_details(response: httpx.Response) -> tuple[str, str | None]:
    """Extract a readable message and optional error code from an HTTP error response."""
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return (text or f"HTTP {response.status_code} error from provider."), None

    if isinstance(payload, dict):
        error_field = payload.get("error")
        if isinstance(error_field, dict):
            message = str(error_field.get("message") or "").strip()
            code = error_field.get("code")
            return (
                message or f"HTTP {response.status_code} error from provider.",
                str(code) if code is not None else None,
            )
        if isinstance(error_field, str) and error_field.strip():
            return error_field.strip(), None
        detail = payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail.strip(), None

    return f"HTTP {response.status_code} error from provider.", None


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse a numeric Retry-After header in seconds, capped at 10 seconds."""
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, 10.0)


class HuggingFaceModelClient:
    """Asynchronous client for the Hugging Face OpenAI-compatible Chat Completions API.

    Uses `https://router.huggingface.co/v1/chat/completions` by default without
    downloading models locally or requiring GPU resources.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        api_key: str | None = None,
        model_id: str | None = None,
        api_url: str | None = None,
        provider: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        retry_backoff_seconds: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        cfg = settings or get_settings()

        self._api_key = (api_key if api_key is not None else cfg.HF_TOKEN).strip()
        self.model_id = (model_id if model_id is not None else cfg.HF_MODEL_ID).strip()
        self.api_url = (api_url if api_url is not None else cfg.HF_API_URL).strip().rstrip("/")
        self.provider = (provider if provider is not None else cfg.HF_PROVIDER).strip()

        self.temperature = temperature if temperature is not None else cfg.MODEL_TEMPERATURE
        self.max_tokens = max_tokens if max_tokens is not None else cfg.MODEL_MAX_TOKENS
        self.timeout = timeout if timeout is not None else cfg.MODEL_TIMEOUT
        self.max_retries = max_retries if max_retries is not None else cfg.MODEL_MAX_RETRIES
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def __repr__(self) -> str:
        return (
            f"HuggingFaceModelClient(model={self.resolved_model!r}, "
            f"endpoint={self.endpoint_url!r}, timeout={self.timeout}, "
            f"max_retries={self.max_retries})"
        )

    @property
    def endpoint_url(self) -> str:
        """Return the full chat-completions endpoint URL."""
        if self.api_url.endswith("/chat/completions"):
            return self.api_url
        return f"{self.api_url}/chat/completions"

    @property
    def resolved_model(self) -> str:
        """Return the model identifier, appending `:provider` when configured."""
        if self.provider and ":" not in self.model_id:
            return f"{self.model_id}:{self.provider}"
        return self.model_id

    @property
    def has_token(self) -> bool:
        """Return True if a non-placeholder token is configured."""
        return bool(self._api_key) and self._api_key.lower() not in _PLACEHOLDER_TOKENS

    async def __aenter__(self) -> HuggingFaceModelClient:
        await self._get_client()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the underlying HTTP client if open."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _build_headers(self) -> dict[str, str]:
        if not self.has_token:
            raise LLMAuthError(
                "Hugging Face API token (HF_TOKEN) is missing or still set to a placeholder.",
                status_code=401,
            )
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def _map_http_error(self, response: httpx.Response) -> LLMError:
        status = response.status_code
        message, code = _extract_error_details(response)

        if status in (401, 403):
            return LLMAuthError(
                f"Hugging Face authentication failed (HTTP {status}): {message}",
                status_code=status,
            )
        if status == 402:
            return LLMBillingError(
                f"Hugging Face Inference Providers billing/credits error (HTTP 402): {message}"
            )
        if status == 429:
            return LLMRateLimitError(f"Hugging Face rate limit exceeded (HTTP 429): {message}")
        if status == 404:
            return LLMModelUnavailableError(
                f"Model '{self.resolved_model}' was not found or is unavailable (HTTP 404): {message}",
                status_code=404,
            )
        if status == 503:
            return LLMModelUnavailableError(
                f"Model '{self.resolved_model}' is temporarily unavailable (HTTP 503): {message}",
                status_code=503,
            )
        if status == 400 and (
            code == "model_not_supported" or "not supported" in message.lower()
        ):
            return LLMModelUnavailableError(
                f"Model '{self.resolved_model}' is not supported by the configured "
                f"Hugging Face Inference Provider (HTTP 400): {message}",
                status_code=400,
            )
        return LLMProviderError(
            f"Hugging Face provider error (HTTP {status}): {message}",
            status_code=status if status >= 500 else 502,
            error_code=code or "provider_error",
        )

    def parse_response(self, payload: Any) -> LLMResponse:
        """Parse and validate an OpenAI-compatible chat-completions JSON response."""
        if not isinstance(payload, dict):
            raise LLMProviderError("Provider returned an unexpected non-object JSON response.")

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMEmptyResponseError("Provider response contained no choices.")

        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            raise LLMProviderError("Provider returned a malformed choice entry.")

        message = first_choice.get("message")
        content: Any = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMEmptyResponseError("The model returned an empty response.")

        usage = payload.get("usage")
        return LLMResponse(
            model=str(payload.get("model") or self.resolved_model),
            content=content.strip(),
            finish_reason=(
                str(first_choice["finish_reason"])
                if first_choice.get("finish_reason") is not None
                else None
            ),
            usage=usage if isinstance(usage, dict) else {},
        )

    async def generate_chat(
        self,
        messages: Sequence[ChatMessage | dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Submit a full conversation message list (`system`, `user`, `assistant`)."""
        normalized = normalize_messages(messages)
        if not normalized:
            raise ValueError("At least one message is required.")

        headers = self._build_headers()
        resolved_temp = self.temperature if temperature is None else temperature
        resolved_max_tokens = self.max_tokens if max_tokens is None else max_tokens

        payload: dict[str, Any] = {
            "model": self.resolved_model,
            "messages": [msg.model_dump() for msg in normalized],
            "temperature": resolved_temp,
            "max_tokens": resolved_max_tokens,
        }

        client = await self._get_client()
        last_error: LLMError | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = await client.post(
                    self.endpoint_url,
                    headers=headers,
                    json=payload,
                )
            except httpx.TimeoutException as exc:
                last_error = LLMTimeoutError(
                    f"Request to Hugging Face timed out after {self.timeout}s."
                )
                logger.warning(
                    "LLM request timeout (model=%s, attempt=%d/%d)",
                    self.resolved_model,
                    attempt + 1,
                    self.max_retries + 1,
                )
                if attempt < self.max_retries:
                    await self._sleep_backoff(attempt)
                    continue
                raise last_error from exc
            except httpx.RequestError as exc:
                last_error = LLMNetworkError(
                    f"Network error while contacting Hugging Face API: {type(exc).__name__}."
                )
                logger.warning(
                    "LLM network error (model=%s, attempt=%d/%d, error=%s)",
                    self.resolved_model,
                    attempt + 1,
                    self.max_retries + 1,
                    type(exc).__name__,
                )
                if attempt < self.max_retries:
                    await self._sleep_backoff(attempt)
                    continue
                raise last_error from exc

            if response.is_success:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise LLMProviderError("Provider returned invalid JSON.") from exc
                return self.parse_response(data)

            error = self._map_http_error(response)
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                logger.warning(
                    "Retryable LLM error (model=%s, status=%d, attempt=%d/%d)",
                    self.resolved_model,
                    response.status_code,
                    attempt + 1,
                    self.max_retries + 1,
                )
                await self._sleep_backoff(attempt, override_seconds=retry_after)
                last_error = error
                continue
            raise error

        raise last_error or LLMProviderError("Failed to generate a response from Hugging Face.")

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        mode: PromptMode | str = PromptMode.GENERAL,
        history: Sequence[ChatMessage | dict[str, str]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Format prompt, optional system prompt, and conversation history, then generate."""
        messages = build_messages(
            prompt,
            system_prompt=system_prompt,
            mode=mode,
            history=history,
        )
        return await self.generate_chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    async def _sleep_backoff(
        self,
        attempt: int,
        *,
        override_seconds: float | None = None,
    ) -> None:
        delay = (
            override_seconds
            if override_seconds is not None
            else self.retry_backoff_seconds * (2**attempt)
        )
        if delay > 0:
            await asyncio.sleep(delay)
