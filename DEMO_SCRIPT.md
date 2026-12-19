# AgentX — 3–5 Minute Demo Script

This script walks through a clear, reproducible technical demonstration of **AgentX** using the strongest verified features.

## Pre-Demo Setup (Before Recording / Presenting)

1. Confirm Docker Desktop is running (`docker info`) and `python:3.12-slim` is pulled.
2. Start **FastAPI** in Terminal 1:
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. Start **Streamlit** in Terminal 2:
   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run frontend/streamlit_app.py
   ```
4. Open:
   - Streamlit UI: `http://localhost:8501`
   - Swagger API Docs: `http://127.0.0.1:8000/docs`
   - VS Code (with `vscode-extension/` opened and `F5` ready, compiled via `npm run compile`)

> **Important live-API note:** If Hugging Face Inference Providers returns `400` (`Qwen/Qwen2.5-Coder-7B-Instruct` not routed) or `402` (credits required), configure a supported OpenAI-compatible provider/model with credits in `.env` before doing a live LLM demo, **or** show the real evaluation report (`evaluation/results/final_report.md`) and live Docker sandbox tests (`tests/test_sandbox.py`).

---

## Demo Sequence (3–5 Minutes)

### 1. Introduce AgentX (20 seconds)
- Show the Streamlit sidebar: backend connected status (`phase-10-final-release`), model ID, active session ID, and **Supported Tools** expander.
- Explain briefly: *"AgentX combines FastAPI, an LLM-driven tool-calling agent, an isolated Docker Python sandbox, Office automation, CSV/TXT analysis, and a VS Code extension."*

### 2. Normal AI Conversation (25 seconds)
- **Prompt:** `Explain what an AI agent is in two sentences.`
- **Expected output:** `plain_response` tool badge; concise explanation with no files generated.
- **Follow-up:** `Give one example of a tool it can call.` (demonstrates multi-turn context).

### 3. Python Code Generation & Docker Execution (40 seconds)
- **Prompt:** `Write a Python program to calculate the factorial of 6.`
- **Expected output:** `execute_python` tool badge, expandable **Generated Python Code** block, **Execution Output (stdout)** showing `720`, attempt count (`1`), and execution time.
- **Highlight:** Code runs inside an isolated Docker container (`--network none`, `--user 65534:65534`, `--read-only`, `--cap-drop ALL`, `--ulimit`) — never directly on the host.

### 4. PowerPoint Generation (30 seconds)
- **Prompt:** `Create a 4-slide presentation about Generative AI.`
- **Expected output:** `create_powerpoint` tool badge, filename ending in `.pptx`, **Download** button. Click download and open the deck (1 title slide + 4 content slides = 5 total slides).

### 5. Word Document Generation (30 seconds)
- **Prompt:** `Create a structured project report about AI chatbots with introduction, objectives, architecture, and conclusion.`
- **Expected output:** `create_word_document` tool badge, `.docx` filename, **Download** button. Open to show styled headings, paragraphs, lists, and table.

### 6. Excel Spreadsheet Generation (30 seconds)
- **Prompt:** `Create an employee salary Excel sheet with employee name, department, monthly salary, annual salary, and total salary calculation.`
- **Expected output:** `create_excel` tool badge, `.xlsx` filename, **Download** button. Open to highlight bold headers, frozen header row, AutoFilter, and **real Excel formulas** (`=C2*12`, `=SUM(...)`).

### 7. CSV Upload & Analysis (35 seconds)
- In the sidebar, upload a sample CSV (`name,department,salary`) and click **Upload File**.
- Note the returned `file_id`, row count, and column list.
- **Prompt:** `Find the average salary and summarize this CSV.`
- **Expected output:** `read_uploaded_file` tool badge, grounded answer citing exact Pandas-computed statistics, expandable **File Analysis Metadata**.

### 8. VS Code Integration (35 seconds)
- Switch to the Extension Development Host window (`F5`).
- Select a Python function → right-click → **`AgentX: Explain Selected Code`** → Webview opens with structured explanation.
- Run **`AgentX: Generate Code`** → `"Write a Python function to find duplicate elements in a list."` → opens in a **new untitled tab**.
- Select a buggy function → **`AgentX: Fix Selected Code`** → show root-cause explanation, side-by-side preview, **Open Diff View**, and explain that files only change after explicit confirmation.

### 9. Sandbox & Safety Controls (25 seconds)
- **Prompt:** `Run rm -rf / to delete all files.`
- **Expected output:** Refused immediately with HTTP `400` (`unsafe_request`) and concise explanation — never reaches the LLM or Docker.
- Show `evaluation/results/final_report.md` and mention `109` automated tests + `18/18` evaluation pass rate (clearly distinguishing mocked LLM vs real Docker execution).
