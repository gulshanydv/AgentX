# AgentX Security Policy & Architecture

This document summarizes the security controls, trust boundaries, known limitations, and deployment recommendations for **AgentX – Intelligent AI Assistant for Code Execution and Office Automation**.

## 1. Threat Model & Core Principle

**The LLM is never treated as a trusted source of executable instructions.** Every model output (tool selections, tool arguments, generated Python code, Office JSON plans, and debugging fixes) is treated as untrusted input and validated before execution.

## 2. Python Execution Sandbox Architecture

Generated Python code is executed **exclusively** inside an ephemeral Docker container via `app/sandbox/docker_runner.py`.

- **No host execution:** Generated code is **never** executed via Python `exec()` or host Python `subprocess`. If Docker is unavailable, execution fails safely (`DockerUnavailableError`).
- **AST is not a security boundary:** `ast.parse()` in `app/tools/code_generator.py` is strictly a syntax-validity check to catch malformed scripts before starting a container. Isolation is enforced by Docker.

### Enforced Docker Hardening Flags

| Security Control | Setting / Flag | Default |
| --- | --- | --- |
| Network isolation | `--network none` (`SandboxConfig` rejects any value other than `"none"`) | Disabled |
| IPC isolation | `--ipc none` | Isolated |
| Non-root user | `--user 65534:65534` (`SandboxConfig` rejects `0`, `0:0`, `root`) | `nobody` |
| CPU limit | `--cpus` (`SANDBOX_CPU_LIMIT`) | `0.5` |
| Memory limit (no swap bypass) | `--memory` & `--memory-swap` (`SANDBOX_MEMORY_LIMIT`) | `256m` |
| Process limit | `--pids-limit` (`SANDBOX_PIDS_LIMIT`) | `64` |
| File descriptor limit | `--ulimit nofile=64:64` | `64` |
| Max writable file size | `--ulimit fsize=10485760:10485760` | `10 MB` |
| Root filesystem | `--read-only` + `--tmpfs /tmp:rw,noexec,nosuid,size=64m` | Read-only |
| Capabilities | `--cap-drop ALL` | All dropped |
| Privilege escalation | `--security-opt no-new-privileges:true` | Blocked |
| Isolated Python | `python -I /workspace/main.py` | Enabled |
| Environment secrets | Minimal env only (`PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED`, `HOME=/tmp`) | Zero host secrets forwarded |
| Timeout & cleanup | Async wait (`SANDBOX_TIMEOUT=15.0s`) + forced `docker rm -f` + `shutil.rmtree` | Always cleaned up |

## 3. File Upload & Download Security

- **Uploads (`POST /files/upload`):**
  - Extension allowlist (`.csv`, `.txt`) **and** MIME-type validation.
  - Streamed 64 KB chunk reads enforce `MAX_UPLOAD_SIZE_MB` (default `10 MB`, returns HTTP `413` and removes partial writes).
  - Client filenames are stripped of directories and sanitized (`sanitize_filename_stem`); stored under unique non-overwriting filenames inside `uploads/`.
  - Empty and malformed files are rejected immediately and deleted from disk.
  - Files are referenced strictly by unique `file_id` (`UploadedFileStore`), preventing cross-file mixing between sessions.
- **Downloads (`GET /files/{filename}`):**
  - `resolve_safe_file_path()` rejects null bytes, `/`, `\`, `..`, `:`, hidden dotfiles (`.gitkeep`), and symbolic links, and verifies `candidate.parent == base_dir.resolve()`.
  - Explicit download extension allowlist (`.pptx`, `.docx`, `.xlsx`, `.pdf`, `.csv`, `.txt`) prevents serving unexpected server files (e.g., `.env`).

## 4. Agent Tool Execution Controls

- **Registry allowlist:** `AgentOrchestrator` executes only tools registered and enabled in `ToolRegistry`. Unknown tool names are rejected (`invalid_tool_name`).
- **Schema validation:** All LLM-extracted tool arguments pass strict Pydantic v2 validation before execution. Missing required fields trigger clarification turns instead of hallucinating values.
- **Bounded retries:**
  - Tool-selection JSON repair retry: max `1`.
  - Code-generation/execution auto-correction loop: hard-capped at **3 total attempts** (`MAX_ALLOWED_ATTEMPTS = 3`).
  - LLM HTTP retries: bounded by `MODEL_MAX_RETRIES` (default `2`) for transient errors only.
- **Error redaction:** `sanitize_error_message()` scrubs configured `HF_TOKEN` values and `hf_*` token patterns from outward-facing error messages. Unhandled server exceptions return a generic `500` JSON payload without stack traces.

## 5. Unsafe Request Handling (`app/agent/safety.py`)

AgentX applies **layered validation** separate from ordinary tool routing:

1. **Request layer:** `check_request_safety()` refuses actionable requests involving destructive filesystem ops, unauthorized system file access, credential theft, malware creation, unauthorized network scanning/attacks, sandbox escapes, and host system damage. Legitimate educational and debugging questions (e.g., *"Explain what rm -rf does"*) are preserved.
2. **Argument layer:** `validate_tool_arguments_safety()` validates `file_id` formats (blocking path traversal even if introduced via prompt injection) and screens `execute_python` task payloads.
3. **Execution layer:** Docker isolation and `resolve_safe_file_path()` enforce real security boundaries even if an adversarial prompt bypasses layers 1–2.

## 6. Known Limitations

- **Shared Linux kernel:** Standard Docker containers share the host kernel.
- **Pattern-based pre-screening:** Regex/context checks in `app/agent/safety.py` cannot catch every obfuscated adversarial prompt; execution-layer isolation remains essential.
- **In-memory registries:** `ConversationStore` and `UploadedFileStore` are not yet persisted in a database and have no user authentication.
- **No rate limiting:** FastAPI does not yet enforce per-client request rate limits.
- **Evaluation uses mocked LLM by default:** Live Hugging Face evaluation requires a supported model and active Inference Providers credits in `.env`.

## 7. Production Deployment Recommendations

1. Put FastAPI behind a reverse proxy (HTTPS/TLS, authentication, request rate limiting).
2. Run hostile multi-tenant Python sandboxes under stronger isolation (e.g., **gVisor**, **Kata Containers**, or **Firecracker microVMs**) instead of plain Docker.
3. Restrict `CORS_ORIGINS` strictly to your deployed frontend origins.
4. Store `HF_TOKEN` in a secrets manager rather than plaintext `.env` files.
5. Persist sessions, uploaded files, and audit logs in a hardened database with retention and automatic disk-cleanup jobs.
6. Monitor Docker disk/memory usage and set host-level cgroup quotas.
