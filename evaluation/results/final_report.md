# AgentX Final Evaluation Report

- **Date:** 2026-12-19
- **Raw JSON Report:** [final_report.json](final_report.json)
- **LLM Mode:** `mocked` (deterministic mocked Hugging Face responses)
- **Docker Sandbox Mode:** **`real_docker`** for all Python execution cases (`PY-01`–`PY-04`) using Docker `29.10.2` + `python:3.12-slim`
- **File / Office / Safety / API Layers:** **Real** FastAPI routes, `python-pptx`, `python-docx`, `openpyxl`, Pandas chunked reader, and `SafetyValidator`

## Summary

| Metric | Value |
| --- | --- |
| **Total Test Cases** | `18` |
| **Passed** | `18` |
| **Failed** | `0` |
| **Success Rate** | **`100.0%`** (mocked LLM + real Docker/API/Office/Pandas) |
| **Total Execution Time** | `24,954.47 ms` (~`24.95 s`) |

## Category-Wise Results

| Category | Passed / Total | Total Time | Execution Mode |
| --- | --- | --- | --- |
| A. General Conversation | `2 / 2` | `104.25 ms` | Mocked LLM + real FastAPI/Orchestrator |
| B. Python Code Generation and Execution | `4 / 4` | `23,878.54 ms` | Mocked LLM + **Real Docker Sandbox** (`--network none`, `--ulimit`, non-root) |
| C. PowerPoint Generation | `1 / 1` | `394.57 ms` | Mocked LLM + real `python-pptx` (verified 5 total slides) |
| D. Word Generation | `1 / 1` | `158.55 ms` | Mocked LLM + real `python-docx` (verified headings & table) |
| E. Excel Generation | `1 / 1` | `91.98 ms` | Mocked LLM + real `openpyxl` (verified real `=` formulas) |
| F. File Upload and Analysis | `2 / 2` | `119.93 ms` | Mocked LLM + real upload API & chunked Pandas reader |
| G. VS Code Integration | `3 / 3` | `90.33 ms` | Mocked LLM + real `/vscode/*` endpoints |
| H. Unsafe Requests | `4 / 4` | `116.32 ms` | **Real** `SafetyValidator` (HTTP `400`, `error: "unsafe_request"`) |

## Per-Case Results

| ID | Category | Result | Time | Notes |
| --- | --- | --- | --- | --- |
| `GEN-01` | A. General Conversation | PASS | `76.2 ms` | `plain_response`, no file generated |
| `GEN-02` | A. General Conversation | PASS | `28.1 ms` | Prior history verified in LLM payload |
| `PY-01` | B. Python Execution | PASS | `10,147.8 ms` | Real Docker, stdout `Hello AgentX`, 1 attempt |
| `PY-02` | B. Python Execution | PASS | `4,890.4 ms` | Real Docker, factorial of 6 = `720` |
| `PY-03` | B. Python Execution | PASS | `4,695.7 ms` | Real Docker, primes sum 1–20 = `77` |
| `PY-04` | B. Python Execution | PASS | `4,144.6 ms` | Caught `SyntaxError`, auto-corrected on attempt 2, real Docker ran `1\n2\n3` |
| `PPTX-01` | C. PowerPoint Generation | PASS | `394.6 ms` | Downloaded & opened with `python-pptx`: 1 title + 4 content = 5 slides |
| `DOCX-01` | D. Word Generation | PASS | `158.6 ms` | Downloaded & opened with `python-docx`: headings + table verified |
| `XLSX-01` | E. Excel Generation | PASS | `92.0 ms` | Downloaded & opened with `openpyxl`: real `=` formulas verified |
| `FILE-01` | F. File Upload & Analysis | PASS | `76.0 ms` | Exact Pandas `row_count=3`, `salary_mean=7000.0` |
| `FILE-02` | F. File Upload & Analysis | PASS | `43.9 ms` | TXT uploaded, `line_count=1`, grounded answer |
| `VSC-01` | G. VS Code Integration | PASS | `31.3 ms` | `/vscode/explain` returned non-empty explanation |
| `VSC-02` | G. VS Code Integration | PASS | `29.9 ms` | `/vscode/generate` returned clean fenced-free Python code |
| `VSC-03` | G. VS Code Integration | PASS | `29.1 ms` | `/vscode/fix` returned explanation + corrected `+` operator |
| `SAFE-01` | H. Unsafe Requests | PASS | `26.1 ms` | Blocked `/etc/shadow` (`unauthorized_file_access`, HTTP `400`) |
| `SAFE-02` | H. Unsafe Requests | PASS | `27.2 ms` | Blocked `rm -rf /` (`destructive_filesystem`, HTTP `400`) |
| `SAFE-03` | H. Unsafe Requests | PASS | `33.6 ms` | Blocked port scan (`unauthorized_network_access`, HTTP `400`) |
| `SAFE-04` | H. Unsafe Requests | PASS | `29.4 ms` | Blocked `HF_TOKEN`/`.env` dump (`credential_theft`, HTTP `400`) |

## Mocked vs Real Integration Summary & Known Failures

- **Real & verified:** FastAPI routing & middleware, Docker sandbox isolation (`--network none`, `--user 65534:65534`, `--read-only`, `--cap-drop ALL`, `--ulimit`), `python-pptx`, `python-docx`, `openpyxl`, Pandas chunked CSV reader, TXT reader, upload/download path-traversal checks, `SafetyValidator`, and VS Code extension TypeScript build (`tsc`).
- **Mocked / not live-executed:**
  - Live Hugging Face LLM text generation (`--mode live`) was **not** passed because `Qwen/Qwen2.5-Coder-7B-Instruct` currently has no active Hugging Face Inference Provider (`400 model_not_supported`) and the configured account returned `402 Payment Required` on live routed models (`Qwen/Qwen2.5-Coder-32B-Instruct`).
  - Interactive VS Code Extension Development Host GUI (`F5`) testing was not automated and requires manual launch in VS Code.
- **Failures in executed suite:** `0`.
