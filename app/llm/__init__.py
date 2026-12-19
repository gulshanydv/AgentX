"""Hugging Face Inference API integration layer for AgentX."""

from app.llm.model_client import (
    HuggingFaceModelClient,
    LLMAuthError,
    LLMBillingError,
    LLMEmptyResponseError,
    LLMError,
    LLMModelUnavailableError,
    LLMNetworkError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
)
from app.llm.prompts import (
    CODE_DEBUGGING_PROMPT,
    GENERAL_CONVERSATION_PROMPT,
    PYTHON_CODE_GENERATION_PROMPT,
    STRUCTURED_RESPONSE_PROMPT,
    ChatMessage,
    PromptMode,
    SYSTEM_PROMPTS,
    build_messages,
    get_system_prompt,
)

__all__ = [
    "CODE_DEBUGGING_PROMPT",
    "GENERAL_CONVERSATION_PROMPT",
    "PYTHON_CODE_GENERATION_PROMPT",
    "STRUCTURED_RESPONSE_PROMPT",
    "SYSTEM_PROMPTS",
    "ChatMessage",
    "HuggingFaceModelClient",
    "LLMAuthError",
    "LLMBillingError",
    "LLMEmptyResponseError",
    "LLMError",
    "LLMModelUnavailableError",
    "LLMNetworkError",
    "LLMProviderError",
    "LLMRateLimitError",
    "LLMResponse",
    "LLMTimeoutError",
    "PromptMode",
    "build_messages",
    "get_system_prompt",
]
