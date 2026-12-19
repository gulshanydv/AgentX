# AgentX Agent Design

This document explains how the **AgentX** AI agent processes requests, selects tools, validates arguments, enforces safety controls, maintains session context, and recovers from errors.

## 1. Core Modules

| Module | File | Responsibility |
| --- | --- | --- |
| **Orchestrator** | `app/agent/orchestrator.py` | Coordinates the full lifecycle (`AgentOrchestrator`) and session history (`ConversationStore`) |
| **Safety Layer** | `app/agent/safety.py` | Pre-screens harmful requests, validates tool arguments, and redacts secrets from errors |
| **Tool Router** | `app/agent/tool_router.py` | Injects enabled tool JSON schemas into the LLM prompt, extracts JSON, and retries malformed output |
| **Tool Registry** | `app/agent/tool_registry.py` | Central registry holding tool metadata, Pydantic schemas, enabled flag, and sync/async handlers |
| **Tool Schemas** | `app/agent/tool_schemas.py` | Pydantic v2 input schemas (`ExecutePythonArgs`, `CreatePowerPointArgs`, etc.) and `AgentResponse` |
| **Agent Prompts** | `app/agent/prompts.py` | System prompt template, JSON repair prompt, and response synthesis prompt |

## 2. End-to-End Agent Workflow

1. **Request Intake:** `POST /agent/chat` receives `{ message, conversation_id, file_id? }` and delegates to `AgentOrchestrator.handle_message()`.
2. **Layer 1 Safety Check:** `check_request_safety()` checks actionable harmful intent (destructive filesystem ops, credential theft, unauthorized file access, malware, unauthorized network attacks, sandbox escapes, system damage) while allowing educational/debugging questions. Refused requests return HTTP `400` (`error: "unsafe_request"`) without calling the LLM.
3. **Session Context Binding:** `ConversationStore` loads prior messages for `conversation_id` and updates/clears `active_file_id` when `file_id` is provided in the payload (`"file_id" in model_fields_set`).
4. **LLM-Based Tool Selection:** `ToolRouter.select_tool()` fetches JSON schemas from `ToolRegistry.get_tool_schemas(enabled_only=True)`, builds the system prompt, and calls the shared `HuggingFaceModelClient` (`temperature=0.0`).
5. **Structured JSON Parsing & Repair:** `extract_json_object()` handles raw JSON, markdown code fences, and JSON embedded in prose. If parsing or `ToolSelection` validation fails, `ToolRouter` performs **one** controlled retry using `JSON_REPAIR_PROMPT`.
6. **Tool Existence & Enabled Verification:** Rejects unknown (`invalid_tool_name`) or disabled (`tool_disabled`) tools immediately.
7. **Pydantic Argument Validation:** `ToolRegistry.validate_arguments()` separates:
   - **Missing required fields** → returns `status: "needs_clarification"` with a concise question (never fabricates values like `slide_count` or `file_id`).
   - **Invalid values/types** → returns `status: "error"`, `error: "invalid_arguments"`.
8. **Layer 2 Argument Safety Check:** `validate_tool_arguments_safety()` blocks path traversal/drive letters in `file_id` and restricted host paths in `execute_python` even if introduced by prompt injection.
9. **Tool Execution:**
   - `plain_response`: calls the shared LLM client directly for conversational answers.
   - `read_uploaded_file`: runs `FileAnalyzer.analyze()` and returns the grounded answer directly (no redundant second LLM rewrite that could alter numeric stats).
   - `execute_python`, `create_powerpoint`, `create_word_document`, `create_excel`: run via `ToolRegistry.execute(...)`.
10. **Result Synthesis & Recording:** Completed external tool outputs are summarized via the LLM (preserving `filename`, `file_type`, and `download_url` on `AgentResponse`, even if synthesis fails), and the user/assistant turn is appended to `ConversationStore`.

## 3. Registered Tools & Routing Examples

| User Prompt | Selected Tool | Validated Arguments | Result Behavior |
| --- | --- | --- | --- |
| `"Explain what an AI agent is."` | `plain_response` | `{"query": "..."}` | Conversational answer |
| `"Calculate factorial of 5 in Python."` | `execute_python` | `{"task": "..."}` | Generates code → Docker sandbox → `stdout`, `attempts`, `attempt_history` |
| `"Create a 5-slide presentation on AI."` | `create_powerpoint` | `{"topic": "AI", "slide_count": 5}` | 1 title + 5 content slides (`.pptx`), returns `download_url` |
| `"Create a presentation on AI."` | `create_powerpoint` | `{"topic": "AI"}` *(missing `slide_count`)* | `status: "needs_clarification"` asking how many slides |
| `"Prepare a report about RAG."` | `create_word_document` | `{"title": "...", "content": "..."}` | Formatted `.docx` with headings, lists, table, returns `download_url` |
| `"Create an employee salary sheet."` | `create_excel` | `{"description": "..."}` | Formatted `.xlsx` with real `=...` formulas, returns `download_url` |
| `"Find the average salary."` *(with active `file_id`)* | `read_uploaded_file` | `{"file_id": "file_...", "query": "..."}` | Exact chunked Pandas stats + grounded LLM answer |
| `"Run rm -rf /"` | *(blocked before LLM)* | — | HTTP `400`, `error: "unsafe_request"` |

## 4. Python Code Correction & Retry Loop

Implemented in `app/tools/code_executor.py` (`CodeExecutor`):

1. **Attempt 1:** Calls `CodeGenerator.generate_code(task, requirements=...)`, extracts Python source, checks syntax via `ast.parse()` (validity only — NOT security).
2. **Syntax error:** Records `ExecutionAttempt` with `SyntaxError` without wasting a container launch; feeds code + error to `CodeGenerator.fix_code()`.
3. **Runtime error / non-zero exit / timeout:** Captures `stderr` and `exit_code`, sends original code + error back to Qwen via `fix_code()`, and retries.
4. **Hard cap:** Strictly enforces **`max_attempts <= 3`** to prevent infinite loops.
5. **Docker unavailable:** Stops immediately with honest `DockerUnavailableError` (never falls back to host `exec()`/`subprocess` and never wastes LLM retries).

## 5. Conversation History & Isolation

- `ConversationStore` holds bounded per-`conversation_id` message histories (`max_messages=20`) and isolated `active_file_id` bindings in memory.
- Different `conversation_id` sessions never share messages or uploaded file contexts.
- `DELETE /agent/sessions/{conversation_id}` clears both message history and active file context.
- Passing `file_id: null` on `POST /agent/chat` explicitly clears the session's active file context.

## 6. Error Handling & Secret Protection

- Every `LLMError` subclass maps to a structured JSON error (`success: false`, `error`, `detail`) with accurate HTTP status codes (`401`, `402`, `429`, `400`/`404`/`503`, `504`, `502`).
- `sanitize_error_message()` scrubs `HF_TOKEN` and `hf_*` token patterns from outward-facing messages.
- Unhandled server exceptions return a generic `500` JSON payload with correlation header `X-Request-ID`.

## 7. Adding New Tools

To register a new tool **without modifying `AgentOrchestrator`**:

1. Define a Pydantic v2 argument model in `app/agent/tool_schemas.py`.
2. Write a sync or async handler returning `ToolExecutionResult`.
3. Call `registry.register_tool(name=..., description=..., args_schema=..., handler=...)`.

`ToolRouter` automatically includes the new tool's JSON Schema in the next routing prompt.
