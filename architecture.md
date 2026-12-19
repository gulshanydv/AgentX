# AgentX Architecture

This document presents the finalized system architecture of **AgentX – Intelligent AI Assistant for Code Execution and Office Automation**, matching the actual implementation across Phases 1–10.

## 1. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["Client Layer"]
        UI["Streamlit Frontend (frontend/streamlit_app.py)"]
        VSC["VS Code Extension (vscode-extension/, TypeScript)"]
    end

    subgraph Backend["FastAPI Backend & Agent Layer"]
        API["FastAPI Entry Point (app/main.py: CORS, X-Request-ID, Error Handlers)"]
        ROUTES["API Routers (llm, agent, execute, file_routes, files, vscode_routes)"]
        SAFETY["Safety Layer (app/agent/safety.py)"]
        ORCH["Agent Orchestrator & ConversationStore (app/agent/orchestrator.py)"]
        ROUTER["Tool Router & JSON Repair (app/agent/tool_router.py)"]
        REG["Tool Registry & Pydantic Schemas (app/agent/tool_registry.py)"]
        LLM["Shared HuggingFaceModelClient (app/llm/model_client.py)"]
    end

    subgraph Tools["Execution & Office Automation Tools"]
        CODEGEN["CodeGenerator (app/tools/code_generator.py)"]
        CODEEXEC["CodeExecutor Retry Loop (app/tools/code_executor.py)"]
        SANDBOX["Hardened Docker Sandbox (app/sandbox/docker_runner.py)"]
        PPTX["PowerPoint Generator (python-pptx)"]
        DOCX["Word Generator (python-docx)"]
        XLSX["Excel Generator (openpyxl)"]
        READER["FileReader & FileAnalyzer (Pandas + LLM)"]
    end

    subgraph Storage["Isolated Local Storage"]
        UPLOADS[("uploads/")]
        OUTPUTS[("generated_files/")]
    end

    subgraph Quality["Evaluation Framework"]
        EVAL["evaluation/run_evaluation.py + test_cases.json"]
        REPORTS[("evaluation/results/")]
    end

    UI -->|HTTP / REST| API
    VSC -->|HTTP / REST| API
    API --> ROUTES
    ROUTES --> SAFETY
    ROUTES --> ORCH
    ROUTES --> CODEEXEC
    ROUTES --> LLM
    ORCH --> SAFETY
    ORCH --> ROUTER
    ROUTER <-->|Tool Selection JSON| LLM
    ORCH --> REG

    REG --> CODEEXEC
    REG --> PPTX
    REG --> DOCX
    REG --> XLSX
    REG --> READER

    CODEEXEC --> CODEGEN
    CODEGEN <-->|Generate / Fix Code| LLM
    CODEEXEC --> SANDBOX
    PPTX <--> LLM
    DOCX <--> LLM
    XLSX <--> LLM
    READER <--> LLM

    READER --> UPLOADS
    PPTX --> OUTPUTS
    DOCX --> OUTPUTS
    XLSX --> OUTPUTS

    EVAL --> API
    EVAL --> REPORTS
```

## 2. End-to-End Request Sequence Diagram

`User → Streamlit → FastAPI → Agent → LLM → Tool Registry → Tool Execution → Response`

```mermaid
sequenceDiagram
    actor User
    participant UI as Streamlit Frontend
    participant API as FastAPI Backend
    participant Safe as Safety Layer
    participant Agent as AgentOrchestrator
    participant LLM as HuggingFaceModelClient
    participant Reg as ToolRegistry
    participant Tool as Tool Execution

    User->>UI: Enter prompt (and optional uploaded file)
    UI->>API: POST /agent/chat (message, conversation_id, file_id)
    API->>Agent: handle_message(...)
    Agent->>Safe: check_request_safety(message)
    alt Unsafe request
        Safe-->>Agent: blocked (unsafe_request)
        Agent-->>API: AgentResponse (success=false, HTTP 400)
        API-->>UI: Refusal explanation
        UI-->>User: Display refusal error
    else Allowed request
        Agent->>LLM: ToolRouter.select_tool(message, schemas, history)
        LLM-->>Agent: Structured JSON (tool_name, arguments, reason)
        Agent->>Reg: validate_arguments(tool_name, arguments)
        alt Missing required arguments
            Reg-->>Agent: missing_fields
            Agent-->>API: status="needs_clarification"
            API-->>UI: Clarification question
            UI-->>User: Ask user for missing info
        else Validated arguments
            Agent->>Safe: validate_tool_arguments_safety(tool_name, args)
            Agent->>Reg: execute(tool_name, validated_args)
            Reg->>Tool: Run handler (Docker / Office / FileAnalyzer / Chat)
            Tool-->>Reg: ToolExecutionResult
            Reg-->>Agent: ToolExecutionResult
            opt Synthesize external tool result
                Agent->>LLM: Summarize tool output
                LLM-->>Agent: Final natural-language response
            end
            Agent-->>API: AgentResponse (message, tool_result, download_url?)
            API-->>UI: JSON response + X-Request-ID
            UI-->>User: Render response, code, stats, or download button
        end
    end
```

## 3. Python Sandbox Execution Flow

```mermaid
flowchart TD
    REQ["Task Request (POST /execute or execute_python tool)"] --> GEN["CodeGenerator: Prompt shared LLM"]
    GEN --> EXT["Extract Python code block"]
    EXT --> SYN{"Syntax check (ast.parse)\n[validity only, NOT security]"}
    SYN -->|Invalid syntax & attempts < 3| FIX["Send code + error to CodeGenerator.fix_code()"]
    SYN -->|Valid| DCHK{"Docker daemon available?"}
    DCHK -->|No| FAIL_D["Return honest error (DockerUnavailableError)\nNEVER run on host"]
    DCHK -->|Yes| RUN["Launch ephemeral container:\n--network none, --ipc none, --user 65534:65534\n--cpus 0.5, --memory 256m, --memory-swap 256m\n--pids-limit 64, --ulimit nofile=64 / fsize=10MB\n--read-only, --cap-drop ALL, no-new-privileges\nsingle temp /workspace mount, python -I"]
    RUN --> RES{"exit_code == 0 and not timed_out?"}
    RES -->|Yes| CLEAN_OK["docker rm -f + remove temp dir"] --> OK["Return CodeExecutionResult (success=True, stdout, attempts)"]
    RES -->|No & attempts < 3| CLEAN_RETRY["docker rm -f + remove temp dir"] --> FIX
    FIX --> EXT
    RES -->|No & attempts == 3| CLEAN_FAIL["docker rm -f + remove temp dir"] --> FAIL["Return CodeExecutionResult (success=False, last stderr, attempt_history)"]
```

## 4. Component Responsibilities

| Component | Path | Responsibility |
| --- | --- | --- |
| **Streamlit Frontend** | `frontend/streamlit_app.py` | Chat UI, session switcher, CSV/TXT upload, code/output blocks, Office download buttons, health & error display |
| **FastAPI Backend** | `app/main.py`, `app/api/` | REST routes, CORS, `X-Request-ID` structured logging, centralized JSON error handlers, Pydantic validation |
| **Hugging Face LLM Client** | `app/llm/model_client.py` | Single shared async OpenAI-compatible client with retries, backoff, timeout, typed exceptions, secret hiding |
| **Safety Layer** | `app/agent/safety.py` | Layered unsafe-request screening, tool-argument validation, and secret redaction |
| **Agent Orchestrator** | `app/agent/orchestrator.py` | End-to-end orchestration, in-memory `ConversationStore`, clarification turns, response synthesis |
| **Tool Router & Registry** | `app/agent/tool_router.py`, `tool_registry.py` | Dynamic JSON-schema routing, repair retry, central registration & validation of all 6 tools |
| **Python Execution Sandbox** | `app/sandbox/` | Ephemeral hardened Docker execution with Windows path auto-detection and strict cleanup |
| **PowerPoint Generator** | `app/tools/powerpoint_generator.py` | Styled 16:9 `.pptx` decks (`slide_count` = content slides + 1 title slide) |
| **Word Generator** | `app/tools/word_generator.py` | Styled `.docx` reports with headings, paragraphs, lists, tables, margins, and footer |
| **Excel Generator** | `app/tools/excel_generator.py` | Styled `.xlsx` workbooks with multiple sheets, freeze panes, filters, and real `=` formulas |
| **File Reader & Analyzer** | `app/tools/file_reader.py`, `file_analyzer.py` | Chunked Pandas CSV reading, bounded TXT streaming, isolated `file_id` lookup, grounded LLM Q&A |
| **VS Code Integration** | `vscode-extension/`, `app/api/vscode_routes.py` | Explain, Generate (new untitled tab), and Fix (review + Diff View + explicit confirmation) |
| **Evaluation Framework** | `evaluation/` | 18-case JSON dataset and runner producing timestamped JSON + Markdown reports |
