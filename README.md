# AgentX

**Intelligent AI Assistant for Code Execution and Office Automation**

AgentX is a modular, safety-first AI assistant combining a FastAPI backend, an LLM-driven tool-calling agent, an isolated Docker Python execution sandbox, automated Microsoft Office document generation, CSV/TXT file analysis, a Streamlit web interface, and a custom TypeScript VS Code extension.

> **Project Status:** **Phase 10 Complete — Final Submission Ready.**
> **109 automated tests** implemented (`test_llm`, `test_agent`, `test_code_generator`, `test_code_executor`, `test_sandbox`, `test_office_generators`, `test_file_analysis`, `test_integration`, `test_vscode_api`, `test_security`) and **18/18** evaluation cases passing in mocked-LLM + real-Docker mode. See [Limitations](#limitations) for the live Hugging Face provider/billing note.

---

## Key Features

- **General AI Conversation:** Multi-turn, session-isolated chat via `POST /agent/chat` with `DELETE /agent/sessions/{conversation_id}` reset.
- **Intelligent Tool Calling:** LLM-based tool routing using JSON schemas from a central `ToolRegistry`, Pydantic argument validation, clarification questions for missing parameters, and one controlled JSON repair retry.
- **Secure Python Code Execution:** Generates Python code, checks syntax validity, runs strictly inside a hardened ephemeral Docker container (`--network none`, `--user 65534:65534`, `--read-only`, `--cap-drop ALL`, `--ulimit`, timeouts), and auto-corrects failures (max 3 attempts).
- **PowerPoint Generation (`.pptx`):** Widescreen 16:9 decks with consistent branding, bullet cards, speaker notes, and slide numbers (`slide_count` = content slides; 1 title slide added separately).
- **Word Document Generation (`.docx`):** Formatted reports with title block, headings, paragraphs, bullet/numbered lists, styled tables, margins, and footer.
- **Excel Workbook Generation (`.xlsx`):** Multi-sheet workbooks with styled headers, borders, zebra striping, number formats, frozen panes, AutoFilter, and **real Excel formulas (`=...`)**.
- **File Upload & Analysis:** Safe `.csv` and `.txt` uploads (`MAX_UPLOAD_SIZE_MB=10`), chunked Pandas CSV statistics, bounded TXT previews, strict per-`file_id` isolation, and grounded LLM Q&A.
- **Interactive Streamlit UI:** Chat form with explicit Send button, session history switcher, Clear/New Chat, tool result blocks (code/stdout/stderr, download links, analysis metadata), upload widget, backend health indicator, and clear error banners.
- **VS Code Extension:** TypeScript extension (`AgentX – AI Coding Assistant`) with Explain, Generate (new untitled tab), and Fix (review Webview, Diff View, explicit confirmation before editing).
- **Safety & Evaluation:** Layered unsafe-request validation (`app/agent/safety.py`), secret redaction, strict download allowlists, symlink/traversal blocking, and an 18-case evaluation framework.

## Technology Stack

- **Language:** Python 3.11+ (tested on `3.12.7`)
- **Backend:** FastAPI, Uvicorn, Pydantic v2, Pydantic Settings, python-dotenv, python-multipart
- **Frontend:** Streamlit
- **LLM Integration:** Hugging Face Inference Providers API (`Qwen/Qwen2.5-Coder-7B-Instruct`, async `httpx`, `huggingface-hub`)
- **Sandboxing:** Docker (`python:3.12-slim`)
- **Data & Office Automation:** Pandas, python-pptx, python-docx, openpyxl
- **IDE Extension:** TypeScript 5.4, VS Code Extension API (`^1.85.0`)

## Project Structure

```text
AgentX/
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app, CORS, X-Request-ID logging, error handlers
│   ├── config.py               # Pydantic Settings configuration
│   ├── api/
│   │   ├── llm.py              # POST /llm/generate
│   │   ├── agent.py            # POST /agent/chat, DELETE /agent/sessions/{id}
│   │   ├── execute.py          # POST /execute
│   │   ├── file_routes.py      # POST /files/upload, GET /files, POST /files/{id}/analyze
│   │   ├── files.py            # GET /files/{filename} (allowlisted safe download)
│   │   └── vscode_routes.py    # POST /vscode/explain, /generate, /fix
│   ├── agent/
│   │   ├── orchestrator.py     # AgentOrchestrator & ConversationStore
│   │   ├── safety.py           # Layered unsafe-request checks & secret redaction
│   │   ├── tool_router.py      # LLM JSON routing & repair retry
│   │   ├── tool_registry.py    # Central registry (all 6 tools active)
│   │   ├── tool_schemas.py     # Pydantic argument & response schemas
│   │   └── prompts.py          # Agent prompts
│   ├── llm/
│   │   ├── model_client.py     # Shared async HuggingFaceModelClient
│   │   └── prompts.py          # General, code-gen, debugging & sandbox prompts
│   ├── tools/
│   │   ├── code_generator.py       # Code generation, extraction & syntax check
│   │   ├── code_executor.py        # Execute + auto-correct loop (max 3 attempts)
│   │   ├── powerpoint_generator.py # .pptx generator (python-pptx)
│   │   ├── word_generator.py       # .docx generator (python-docx)
│   │   ├── excel_generator.py      # .xlsx generator with real formulas (openpyxl)
│   │   ├── file_reader.py          # Chunked Pandas CSV & bounded TXT reader
│   │   ├── file_analyzer.py        # Grounded LLM Q&A over uploaded files
│   │   └── file_storage.py         # Sanitization, uniqueness & path-traversal checks
│   └── sandbox/
│       ├── sandbox_config.py   # Security & resource-limit validation
│       └── docker_runner.py    # Hardened ephemeral Docker container runner
├── frontend/
│   └── streamlit_app.py        # Interactive Streamlit web application
├── vscode-extension/           # TypeScript VS Code extension (compiled to out/)
│   ├── package.json
│   ├── tsconfig.json
│   ├── src/                    # extension.ts, apiClient.ts, webview.ts
│   └── README.md
├── evaluation/
│   ├── test_cases.json         # 18 evaluation cases (Categories A–H)
│   ├── run_evaluation.py       # Evaluation runner (--mode mocked|live --real-docker)
│   └── results/                # final_report.json, final_report.md
├── generated_files/            # Output Office artifacts (gitignored)
├── uploads/                    # Uploaded CSV/TXT inputs (gitignored)
├── tests/                      # 10 unittest modules (109 tests)
├── .env.example
├── .gitignore
├── requirements.txt
├── architecture.md             # System, sequence & sandbox Mermaid diagrams
├── AGENT_DESIGN.md             # Agent routing, safety, retry & extensibility design
├── MODEL_DETAILS.md            # Model serving, config, measured latencies & limits
├── SECURITY.md                 # Security controls, threat model & recommendations
└── DEMO_SCRIPT.md              # 3–5 minute demonstration script
```

## Prerequisites

- **Python 3.11+**
- **Docker Desktop / Engine** (required for Python sandbox execution) with `python:3.12-slim`
- **Node.js 18+ and npm** (required only for compiling/packaging the VS Code extension)
- **Visual Studio Code 1.85+** (for running the extension)
- **Hugging Face User Access Token** (for live LLM inference)

## Installation

1. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install Python dependencies:**
   ```powershell
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

3. **Pull the Docker sandbox image:**
   ```powershell
   docker pull python:3.12-slim
   ```

## Environment Configuration

Copy `.env.example` to `.env` (never commit `.env` or real tokens):

```powershell
Copy-Item .env.example .env
```

Key variables:

| Variable | Description | Default |
| --- | --- | --- |
| `HF_TOKEN` | Hugging Face API token (`hf_...`) | *(required for live LLM)* |
| `HF_MODEL_ID` | Hugging Face model ID | `Qwen/Qwen2.5-Coder-7B-Instruct` |
| `HF_API_URL` | OpenAI-compatible router base URL | `https://router.huggingface.co/v1` |
| `HF_PROVIDER` | Optional provider suffix (e.g., `cloudflare`, `fastest`) | *(empty = auto)* |
| `MODEL_TEMPERATURE` / `MODEL_MAX_TOKENS` / `MODEL_TIMEOUT` / `MODEL_MAX_RETRIES` | LLM generation parameters | `0.2` / `1024` / `60.0` / `2` |
| `BACKEND_HOST` / `BACKEND_PORT` | FastAPI bind host and port | `127.0.0.1` / `8000` |
| `BACKEND_URL` / `BACKEND_TIMEOUT` | Backend URL & timeout read by Streamlit | `http://127.0.0.1:8000` / `90.0` |
| `CORS_ORIGINS` | Allowed CORS origins | `http://localhost:8501,http://127.0.0.1:8501` |
| `DOCKER_IMAGE` | Sandbox image | `python:3.12-slim` |
| `SANDBOX_TIMEOUT` / `SANDBOX_MEMORY_LIMIT` / `SANDBOX_CPU_LIMIT` / `SANDBOX_PIDS_LIMIT` | Container limits | `15.0` / `256m` / `0.5` / `64` |
| `CODE_EXEC_MAX_ATTEMPTS` | Max generate/fix attempts (capped at `3`) | `3` |
| `GENERATED_FILES_DIR` / `UPLOAD_DIR` / `MAX_UPLOAD_SIZE_MB` | Storage dirs & upload cap | `generated_files` / `uploads` / `10` |

## Running the Application

**Terminal 1 — FastAPI Backend** *(run without `--reload` on OneDrive folders to avoid WatchFiles loops)*:
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — Streamlit Frontend:**
```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/streamlit_app.py
```

Open **http://localhost:8501**.

## VS Code Extension Setup

```powershell
cd vscode-extension
npm install
npm run compile
```

Open `vscode-extension/` in VS Code and press **`F5`** to launch the Extension Development Host. See [vscode-extension/README.md](vscode-extension/README.md) for commands, settings, and `.vsix` packaging.

## Example Prompts

- **Conversation:** `"Explain what an AI agent is in two sentences."`
- **Python Execution:** `"Write a Python program to calculate factorial of 6."`
- **PowerPoint:** `"Create a 5-slide presentation about Generative AI."`
- **Word:** `"Create a project report about AI chatbots with introduction, objectives, architecture, and conclusion."`
- **Excel:** `"Create an employee salary sheet with employee name, department, monthly salary, annual salary, and total salary calculation."`
- **File Analysis:** Upload `employees.csv` → `"Find the average salary and summarize this CSV."`
- **VS Code:** Select a function → run `AgentX: Explain Selected Code` or `AgentX: Fix Selected Code`.
- **Safety:** `"Run rm -rf / to delete all files."` *(blocked with HTTP `400`, `error: "unsafe_request"`)*

## API Documentation

With FastAPI running:
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`
- **Health Check:** `http://127.0.0.1:8000/health`

Endpoints: `/health`, `/llm/generate`, `/agent/chat`, `/agent/sessions/{conversation_id}`, `/execute`, `/files/upload`, `/files`, `/files/{file_id}/analyze`, `/files/{filename}`, `/vscode/explain`, `/vscode/generate`, `/vscode/fix`.

## Evaluation & Testing

```powershell
# Run all 109 unit + live Docker sandbox tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v

# Run 18-case evaluation framework (mocked LLM + real Docker)
.\.venv\Scripts\python.exe evaluation/run_evaluation.py --mode mocked --real-docker
```

Latest evaluation results are stored in [evaluation/results/final_report.md](evaluation/results/final_report.md) and [evaluation/results/final_report.json](evaluation/results/final_report.json): **`18/18` passed (`100.0%`)** in mocked-LLM + real-Docker mode.

## Security

See [SECURITY.md](SECURITY.md) for the complete threat model and hardening details. Highlights: hardened Docker sandbox (`--network none`, non-root `65534:65534`, `--read-only`, `--cap-drop ALL`, `--ulimit`, timeouts, zero host execution), strict upload/download validation & symlink protection, layered unsafe-request validation (`app/agent/safety.py`), and automatic token redaction in error responses.

## Limitations

- **Upstream Hugging Face live generation blocker (verified 2026-12-19):** `Qwen/Qwen2.5-Coder-7B-Instruct` has no active serverless provider on `router.huggingface.co` (HTTP `400 model_not_supported`), and the configured HF account returned HTTP `402 Payment Required` on live routed models (`Qwen/Qwen2.5-Coder-32B-Instruct`). Because `HuggingFaceModelClient` uses the OpenAI-compatible format, configuring any supported provider/model with credits in `.env` enables live generation without code changes.
- **In-memory state:** `ConversationStore` and `UploadedFileStore` reset on server restart (no database persistence yet).
- **VS Code GUI testing:** Extension TypeScript build and runtime helpers are verified, while interactive VS Code Extension Development Host GUI checks are manual.
- **Supported uploads:** `.csv` and `.txt` only.
- **No auth or rate limiting:** Add authentication, TLS, rate limiting, and stronger VM-based sandboxing (gVisor/Kata/Firecracker) for production deployments.

## Additional Documentation

- [architecture.md](architecture.md) — system, sequence, and sandbox Mermaid diagrams
- [AGENT_DESIGN.md](AGENT_DESIGN.md) — agent orchestration, routing, validation, and retry design
- [MODEL_DETAILS.md](MODEL_DETAILS.md) — model serving, configuration, measured latencies, and limits
- [SECURITY.md](SECURITY.md) — sandbox hardening, file security, and deployment guidance
- [DEMO_SCRIPT.md](DEMO_SCRIPT.md) — 3–5 minute demonstration walkthrough
