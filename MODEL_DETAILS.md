# AgentX Model & Performance Details

This document records the exact LLM integration, serving architecture, configuration, measured API latencies, and known limitations of **AgentX**.

## 1. Selected Model & Serving Approach

| Attribute | Value |
| --- | --- |
| **Model ID** | `Qwen/Qwen2.5-Coder-7B-Instruct` |
| **Provider** | Hugging Face Inference Providers |
| **Integration Method** | OpenAI-compatible REST API via async `httpx` (`app/llm/model_client.py`) |
| **Endpoint** | `https://router.huggingface.co/v1/chat/completions` |
| **Serving Approach** | **Hosted serverless inference API** (no local model download, no local GPU, **not** vLLM/Ollama/local serving) |
| **Authentication** | `Authorization: Bearer <HF_TOKEN>` loaded from environment / `.env` |
| **Optional Routing Suffix** | `HF_PROVIDER` appended as `<HF_MODEL_ID>:<HF_PROVIDER>` (e.g., `cloudflare`, `fastest`) |

## 2. Why This Model Was Selected

- `Qwen/Qwen2.5-Coder-7B-Instruct` is an instruction-tuned coding model suited for:
  - Structured JSON tool selection and argument extraction (`ToolRouter`).
  - Standalone Python code generation and error correction (`CodeGenerator`).
  - Explaining, generating, and debugging snippets for the VS Code extension (`/vscode/*`).
  - Structured JSON content planning for PowerPoint, Word, Excel, and grounded file Q&A.
- Hosted API routing removes local GPU memory requirements and keeps the application portable on standard laptops.

## 3. Hardware & Infrastructure Requirements

- **Local Machine:** Standard CPU workstation (no GPU required for LLM inference).
- **Python:** 3.11+ (tested on Python `3.12.7` on Windows 11).
- **Docker:** Docker Desktop / Engine (tested on Docker `29.10.2`, Linux engine) with `python:3.12-slim` image for isolated Python execution.
- **Node.js (for VS Code extension build only):** Node.js 18+ and npm (tested on Node `v26.15.1` / npm `12.2.3`).
- **RAM / Disk:** ~512 MB+ free RAM for FastAPI + Streamlit + Docker container (`256m` cap per sandbox container).

## 4. Configuration Parameters (`app/config.py`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `HF_TOKEN` | *(empty; required)* | Hugging Face User Access Token (`repr=False`, never logged) |
| `HF_MODEL_ID` | `Qwen/Qwen2.5-Coder-7B-Instruct` | Model identifier sent to the router |
| `HF_API_URL` | `https://router.huggingface.co/v1` | OpenAI-compatible base URL |
| `HF_PROVIDER` | *(empty = auto)* | Optional Inference Provider suffix |
| `MODEL_TEMPERATURE` | `0.2` | Default sampling temperature (overridden to `0.0` for routing, `0.1` for code gen) |
| `MODEL_MAX_TOKENS` | `1024` | Default max output tokens |
| `MODEL_TIMEOUT` | `60.0` | HTTP request timeout in seconds |
| `MODEL_MAX_RETRIES` | `2` | Retries on transient `429`/`502`/`503`/`504`, timeout, and network errors |

## 5. Actual Measured Latency & Performance

> All values below were measured directly on **2026-12-19** from the development machine. No synthetic token-generation speeds are invented.

| Measurement | Endpoint / Operation | HTTP / Outcome | Measured Latency |
| --- | --- | --- | --- |
| HF router catalog check | `GET https://router.huggingface.co/v1/models` | `200 OK` | **1,204.2 ms** |
| HF chat completion probe (`7B`) | `POST https://router.huggingface.co/v1/chat/completions` (`Qwen/Qwen2.5-Coder-7B-Instruct`) | `400 model_not_supported` | **999.8 ms** |
| Tokens per second (TPS) | Live token generation stream | **Unavailable** | **Not measurable** (no live token generation succeeded due to upstream `400` / `402` blockers) |
| Average end-to-end LLM completion time | Full model response | **Unavailable** | **Not measurable** until a live provider with credits is configured |
| Real Docker sandbox execution (cold/warm) | `POST /execute` inside `python:3.12-slim` | `200 OK` (mocked LLM + real Docker) | **4.9 s – 7.1 s** per container execution (includes container startup & cleanup) |

## 6. Known Model & Provider Limitations (Verified Live)

1. **Legacy endpoint retired:** `https://api-inference.huggingface.co` no longer resolves in DNS.
2. **Model routing availability:** `Qwen/Qwen2.5-Coder-7B-Instruct` currently returns `inferenceProviderMapping: {}` on Hugging Face Hub and HTTP `400 model_not_supported` on `router.huggingface.co/v1/chat/completions`.
   - Live coder models verified on `router.huggingface.co/v1/models` on 2026-12-19 include `Qwen/Qwen2.5-Coder-32B-Instruct` (provider: `cloudflare`), `Qwen/Qwen3-Coder-30B-A3B-Instruct`, `Qwen/Qwen3-Coder-Next`, and `Qwen/Qwen3-Coder-480B-A35B-Instruct`.
3. **Billing / Credits required:** Probing `Qwen/Qwen2.5-Coder-32B-Instruct` with the configured valid token (`whoami-v2` HTTP `200`) returned HTTP **`402 Payment Required`** (pre-paid Inference Providers credits or PRO subscription required).
4. **Swapping providers cleanly:** Because `HuggingFaceModelClient` targets the standard OpenAI-compatible Chat Completions format, switching to another compatible provider or live model requires **only** updating `HF_API_URL`, `HF_MODEL_ID`, `HF_PROVIDER`, and `HF_TOKEN` in `.env` — zero code changes required.
