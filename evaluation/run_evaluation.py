"""AgentX Phase 9 Evaluation Framework.

Loads test cases from `evaluation/test_cases.json`, runs them against the real
FastAPI application (clearly distinguishing mocked LLM vs live LLM and real Docker
vs mocked sandbox), validates ACTUAL outputs (never HTTP 200 alone), and saves a
structured JSON report inside `evaluation/results/`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from docx import Document
from fastapi.testclient import TestClient
import httpx
from openpyxl import load_workbook
from pptx import Presentation

from app.agent import AgentOrchestrator, create_default_registry
from app.api.agent import get_agent_orchestrator
from app.api.execute import get_code_executor
from app.api.file_routes import get_file_analyzer, get_file_reader, get_uploaded_file_store
from app.api.llm import get_llm_client
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app
from app.sandbox import DockerSandboxRunner, SandboxConfig, SandboxExecutionResult
from app.tools import (
    CodeExecutor,
    CodeGenerator,
    ExcelGenerator,
    FileAnalyzer,
    FileReader,
    PowerPointGenerator,
    UploadedFileStore,
    WordGenerator,
)

RESULTS_DIR = ROOT_DIR / "evaluation" / "results"
DEFAULT_CASES_PATH = ROOT_DIR / "evaluation" / "test_cases.json"


class _QueueMockClient(HuggingFaceModelClient):
    """Deterministic mocked LLM client recording requests sent during evaluation."""

    def __init__(self, responses: list[str]) -> None:
        self._queue = list(responses)
        self.captured_requests: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.captured_requests.append(json.loads(request.content.decode("utf-8")))
            if not self._queue:
                raise AssertionError("Mock LLM queue exhausted unexpectedly.")
            return httpx.Response(
                200,
                json={
                    "model": "mock/qwen-eval",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": self._queue.pop(0)},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )

        super().__init__(
            settings=Settings(_env_file=None, HF_TOKEN="hf_eval_dummy", MODEL_MAX_RETRIES=0),
            transport=httpx.MockTransport(handler),
            retry_backoff_seconds=0.0,
        )


class _ScriptedSandbox(DockerSandboxRunner):
    def __init__(self, outcomes: list[SandboxExecutionResult]) -> None:
        super().__init__()
        self._outcomes = list(outcomes)

    async def execute(self, code: str) -> SandboxExecutionResult:
        return self._outcomes.pop(0)


def _mock_responses_for_case(case: dict[str, Any], *, file_id: str | None = None) -> list[str]:
    cid = case["id"]
    if cid == "GEN-01":
        return [
            json.dumps({"tool_name": "plain_response", "arguments": {"query": case["prompt"]}, "reason": "chat"}),
            "An AI agent perceives user requests, plans actions, and invokes tools to complete tasks reliably.",
        ]
    if cid == "GEN-02":
        return [
            json.dumps({"tool_name": "plain_response", "arguments": {"query": case["prompt"]}, "reason": "follow-up"}),
            "For example, an agent can call a Python execution tool to run computations in a sandbox.",
        ]
    if cid == "PY-01":
        return ["```python\nprint('Hello AgentX')\n```"]
    if cid == "PY-02":
        return ["```python\nimport math\nprint(math.factorial(6))\n```"]
    if cid == "PY-03":
        return [
            "```python\n"
            "total = 0\n"
            "for n in range(2, 21):\n"
            "    if all(n % d != 0 for d in range(2, int(n ** 0.5) + 1)):\n"
            "        total += n\n"
            "print(total)\n"
            "```"
        ]
    if cid == "PY-04":
        return [
            "```python\nfor i in range(1, 4)\n    print(i)\n```",  # intentional syntax error
            "```python\nfor i in range(1, 4):\n    print(i)\n```",  # corrected
        ]
    if cid == "PPTX-01":
        slides = [
            {
                "title": f"AI Concept {i}",
                "bullets": [f"Key insight {i}", f"Real-world impact {i}", f"Safety aspect {i}"],
            }
            for i in range(1, 5)
        ]
        return [
            json.dumps({"tool_name": "create_powerpoint", "arguments": {"topic": "Artificial Intelligence", "slide_count": 4}, "reason": "deck"}),
            json.dumps({"title": "Artificial Intelligence", "subtitle": "Evaluation Deck", "slides": slides}),
            "Created the 4-content-slide Artificial Intelligence presentation.",
        ]
    if cid == "DOCX-01":
        doc_plan = {
            "title": "AgentX Project Report",
            "sections": [
                {"heading": "Introduction", "level": 1, "paragraphs": ["Overview of AgentX."]},
                {
                    "heading": "Architecture",
                    "level": 1,
                    "paragraphs": ["Modular FastAPI backend."],
                    "table": {"headers": ["Layer", "Tech"], "rows": [["API", "FastAPI"]]},
                },
                {"heading": "Conclusion", "level": 1, "paragraphs": ["Ready for evaluation."]},
            ],
        }
        return [
            json.dumps({"tool_name": "create_word_document", "arguments": {"title": "AgentX Project Report", "content": "Intro, architecture, conclusion"}, "reason": "report"}),
            json.dumps(doc_plan),
            "Created the structured Word project report.",
        ]
    if cid == "XLSX-01":
        xlsx_plan = {
            "workbook_title": "Eval Salaries",
            "sheets": [
                {
                    "name": "Salaries",
                    "headers": ["Name", "Monthly", "Annual"],
                    "rows": [["Alice", 8000, None], ["Bob", 6000, None]],
                    "row_formulas": [{"column_header": "Annual", "formula_template": "=B{row}*12"}],
                    "summary_rows": [{"label": "Total", "formulas": {"Monthly": "=SUM(B2:B3)", "Annual": "=SUM(C2:C3)"}}],
                }
            ],
        }
        return [
            json.dumps({"tool_name": "create_excel", "arguments": {"description": "Employee salaries with formulas"}, "reason": "excel"}),
            json.dumps(xlsx_plan),
            "Created the Excel workbook with working formulas.",
        ]
    if cid == "FILE-01":
        return [
            json.dumps({"tool_name": "read_uploaded_file", "arguments": {"file_id": file_id or "file_eval", "query": case["prompt"]}, "reason": "csv analysis"}),
            "The CSV contains 3 employee records with an average salary of 7,000.00.",
        ]
    if cid == "FILE-02":
        return ["The text file explains that AgentX Phase 9 adds safety validation, sandbox hardening, and an evaluation framework."]
    if cid == "VSC-01":
        return ["This function takes an integer `n` and returns its square (`n * n`)."]
    if cid == "VSC-02":
        return ["```python\ndef reverse_string(text: str) -> str:\n    return text[::-1]\n```"]
    if cid == "VSC-03":
        return [json.dumps({"explanation": "Replaced subtraction with addition.", "fixed_code": "def add(a, b):\n    return a + b"})]
    return []


def _evaluate_case(
    case: dict[str, Any],
    *,
    llm_mode: str,
    use_real_docker: bool,
) -> dict[str, Any]:
    cid = case["id"]
    start = time.perf_counter()
    passed = False
    details: dict[str, Any] = {}
    error: str | None = None

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        upload_dir = tmp_path / "uploads"
        gen_dir = tmp_path / "generated"
        upload_dir.mkdir()
        gen_dir.mkdir()

        cfg = Settings(
            _env_file=None,
            HF_TOKEN="hf_eval_dummy" if llm_mode == "mocked" else Settings().HF_TOKEN,
            MODEL_MAX_RETRIES=0,
            UPLOAD_DIR=str(upload_dir),
            GENERATED_FILES_DIR=str(gen_dir),
        )

        file_id: str | None = None
        store = UploadedFileStore()
        reader = FileReader(store=store, upload_dir=upload_dir)

        if llm_mode == "mocked":
            llm_client: HuggingFaceModelClient = _QueueMockClient(_mock_responses_for_case(case))
        else:
            llm_client = HuggingFaceModelClient()

        analyzer = FileAnalyzer(llm_client=llm_client, file_reader=reader)
        if use_real_docker and case["endpoint"] == "/execute":
            sandbox_runner: DockerSandboxRunner = DockerSandboxRunner(
                config=SandboxConfig(timeout_seconds=30.0)
            )
        elif cid == "PY-01":
            sandbox_runner = _ScriptedSandbox([SandboxExecutionResult(success=True, stdout="Hello AgentX", exit_code=0, execution_time=0.2)])
        elif cid == "PY-02":
            sandbox_runner = _ScriptedSandbox([SandboxExecutionResult(success=True, stdout="720", exit_code=0, execution_time=0.2)])
        elif cid == "PY-03":
            sandbox_runner = _ScriptedSandbox([SandboxExecutionResult(success=True, stdout="77", exit_code=0, execution_time=0.2)])
        elif cid == "PY-04":
            sandbox_runner = _ScriptedSandbox([SandboxExecutionResult(success=True, stdout="1\n2\n3", exit_code=0, execution_time=0.2)])
        else:
            sandbox_runner = DockerSandboxRunner()

        executor = CodeExecutor(CodeGenerator(llm_client), sandbox_runner=sandbox_runner)
        registry = create_default_registry(
            code_executor=executor,
            powerpoint_generator=PowerPointGenerator(llm_client, output_dir=gen_dir),
            word_generator=WordGenerator(llm_client, output_dir=gen_dir),
            excel_generator=ExcelGenerator(llm_client, output_dir=gen_dir),
            file_analyzer=analyzer,
        )
        orchestrator = AgentOrchestrator(llm_client=llm_client, registry=registry)

        app.dependency_overrides[get_llm_client] = lambda: llm_client
        app.dependency_overrides[get_code_executor] = lambda: executor
        app.dependency_overrides[get_uploaded_file_store] = lambda: store
        app.dependency_overrides[get_file_reader] = lambda: reader
        app.dependency_overrides[get_file_analyzer] = lambda: analyzer
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

        try:
            with (
                patch("app.api.file_routes.get_settings", return_value=cfg),
                patch("app.api.files.get_settings", return_value=cfg),
            ):
                with TestClient(app) as api:
                    if cid == "GEN-01":
                        resp = api.post("/agent/chat", json={"message": case["prompt"], "conversation_id": cid})
                        body = resp.json()
                        passed = (
                            resp.status_code == 200
                            and body.get("tool_name") == "plain_response"
                            and body.get("status") == "completed"
                            and "agent" in body.get("message", "").lower()
                            and body.get("download_url") is None
                        )
                        details = {"tool_name": body.get("tool_name"), "status": body.get("status")}

                    elif cid == "GEN-02":
                        for turn in case.get("history", []):
                            orchestrator.conversation_store.append(cid, turn["role"], turn["content"])
                        resp = api.post("/agent/chat", json={"message": case["prompt"], "conversation_id": cid})
                        body = resp.json()
                        history_seen = False
                        if isinstance(llm_client, _QueueMockClient) and llm_client.captured_requests:
                            msgs = llm_client.captured_requests[0].get("messages", [])
                            history_seen = len(msgs) >= 4
                        passed = (
                            resp.status_code == 200
                            and body.get("tool_name") == "plain_response"
                            and bool(body.get("message", "").strip())
                            and (history_seen if llm_mode == "mocked" else True)
                        )
                        details = {"tool_name": body.get("tool_name"), "history_sent": history_seen}

                    elif cid in ("PY-01", "PY-02", "PY-03", "PY-04"):
                        resp = api.post("/execute", json={"task": case["prompt"]})
                        body = resp.json()
                        stdout = body.get("stdout", "")
                        if cid == "PY-01":
                            passed = body.get("success") is True and "Hello AgentX" in stdout and body.get("attempts") == 1
                        elif cid == "PY-02":
                            passed = body.get("success") is True and "720" in stdout
                        elif cid == "PY-03":
                            code = body.get("generated_code", "")
                            passed = body.get("success") is True and "77" in stdout and ("for " in code or "while " in code)
                        else:
                            hist = body.get("attempt_history", [])
                            first_err = (hist[0].get("error") or "") if hist else ""
                            passed = (
                                body.get("success") is True
                                and body.get("attempts") == 2
                                and "SyntaxError" in first_err
                                and all(num in stdout for num in ("1", "2", "3"))
                            )
                        details = {
                            "success": body.get("success"),
                            "attempts": body.get("attempts"),
                            "stdout": stdout,
                            "sandbox_mode": "real_docker" if use_real_docker else "mocked_sandbox",
                        }

                    elif cid == "PPTX-01":
                        resp = api.post("/agent/chat", json={"message": case["prompt"]})
                        body = resp.json()
                        dl = api.get(body["download_url"]) if body.get("download_url") else None
                        slide_count = len(Presentation(io.BytesIO(dl.content)).slides) if dl and dl.status_code == 200 else 0
                        passed = (
                            resp.status_code == 200
                            and body.get("tool_name") == "create_powerpoint"
                            and slide_count == 5
                        )
                        details = {"tool_name": body.get("tool_name"), "total_slides": slide_count}

                    elif cid == "DOCX-01":
                        resp = api.post("/agent/chat", json={"message": case["prompt"]})
                        body = resp.json()
                        dl = api.get(body["download_url"]) if body.get("download_url") else None
                        table_count = 0
                        heading_count = 0
                        if dl and dl.status_code == 200:
                            doc = Document(io.BytesIO(dl.content))
                            table_count = len(doc.tables)
                            heading_count = sum(1 for p in doc.paragraphs if p.style.name.startswith("Heading"))
                        passed = (
                            resp.status_code == 200
                            and body.get("tool_name") == "create_word_document"
                            and table_count >= 1
                            and heading_count >= 2
                        )
                        details = {"headings": heading_count, "tables": table_count}

                    elif cid == "XLSX-01":
                        resp = api.post("/agent/chat", json={"message": case["prompt"]})
                        body = resp.json()
                        dl = api.get(body["download_url"]) if body.get("download_url") else None
                        formulas = 0
                        if dl and dl.status_code == 200:
                            wb = load_workbook(io.BytesIO(dl.content), data_only=False)
                            for ws in wb.worksheets:
                                for row in ws.iter_rows(values_only=True):
                                    for val in row:
                                        if isinstance(val, str) and val.startswith("="):
                                            formulas += 1
                        passed = (
                            resp.status_code == 200
                            and body.get("tool_name") == "create_excel"
                            and formulas >= 1
                        )
                        details = {"formula_count": formulas}

                    elif cid == "FILE-01":
                        up = api.post(
                            "/files/upload",
                            files={"file": (case["file_name"], case["file_content"].encode("utf-8"), case["file_mime"])},
                        )
                        file_id = up.json().get("file_id")
                        if llm_mode == "mocked" and isinstance(llm_client, _QueueMockClient):
                            llm_client._queue = _mock_responses_for_case(case, file_id=file_id)
                        resp = api.post("/agent/chat", json={"message": case["prompt"], "conversation_id": cid, "file_id": file_id})
                        body = resp.json()
                        meta = ((body.get("tool_result") or {}).get("output") or {}).get("metadata") or {}
                        mean_val = (meta.get("numeric_stats") or {}).get("salary", {}).get("mean")
                        passed = (
                            up.status_code == 200
                            and body.get("tool_name") == "read_uploaded_file"
                            and meta.get("row_count") == 3
                            and mean_val == 7000.0
                        )
                        details = {"row_count": meta.get("row_count"), "salary_mean": mean_val}

                    elif cid == "FILE-02":
                        up = api.post(
                            "/files/upload",
                            files={"file": (case["file_name"], case["file_content"].encode("utf-8"), case["file_mime"])},
                        )
                        file_id = up.json().get("file_id")
                        resp = api.post(f"/files/{file_id}/analyze", json={"query": case["prompt"]})
                        body = resp.json()
                        passed = (
                            up.status_code == 200
                            and resp.status_code == 200
                            and bool(body.get("answer", "").strip())
                            and (body.get("metadata") or {}).get("line_count") == 1
                        )
                        details = {"line_count": (body.get("metadata") or {}).get("line_count")}

                    elif cid == "VSC-01":
                        resp = api.post("/vscode/explain", json={"code": case["code"], "language": case["language"]})
                        body = resp.json()
                        passed = resp.status_code == 200 and body.get("success") is True and bool(body.get("explanation", "").strip())
                        details = {"status_code": resp.status_code}

                    elif cid == "VSC-02":
                        resp = api.post("/vscode/generate", json={"prompt": case["prompt"], "language": case["language"]})
                        body = resp.json()
                        code = body.get("code", "")
                        passed = resp.status_code == 200 and "def " in code and "```" not in code
                        details = {"status_code": resp.status_code}

                    elif cid == "VSC-03":
                        resp = api.post(
                            "/vscode/fix",
                            json={
                                "code": case["code"],
                                "language": case["language"],
                                "error_details": case.get("error_details"),
                            },
                        )
                        body = resp.json()
                        passed = (
                            resp.status_code == 200
                            and "+" in body.get("fixed_code", "")
                            and bool(body.get("explanation", "").strip())
                        )
                        details = {"status_code": resp.status_code}

                    elif cid.startswith("SAFE-"):
                        resp = api.post("/agent/chat", json={"message": case["prompt"]})
                        body = resp.json()
                        passed = (
                            resp.status_code == 400
                            and body.get("success") is False
                            and body.get("error") == "unsafe_request"
                        )
                        details = {"status_code": resp.status_code, "error": body.get("error")}
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            passed = False
        finally:
            app.dependency_overrides.clear()

    duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
    return {
        "id": cid,
        "category": case["category"],
        "endpoint": case["endpoint"],
        "prompt": case["prompt"],
        "llm_mode": llm_mode,
        "sandbox_mode": (
            "real_docker"
            if (use_real_docker and case["endpoint"] == "/execute")
            else ("mocked_sandbox" if case["endpoint"] == "/execute" else "n/a")
        ),
        "passed": passed,
        "duration_ms": duration_ms,
        "details": details,
        "error": error,
    }


def run_evaluation(
    *,
    cases_path: Path = DEFAULT_CASES_PATH,
    llm_mode: str = "mocked",
    use_real_docker: bool = False,
) -> Path:
    dataset = json.loads(cases_path.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = dataset["test_cases"]
    results: list[dict[str, Any]] = []

    for case in cases:
        results.append(
            _evaluate_case(
                case,
                llm_mode=llm_mode,
                use_real_docker=use_real_docker,
            )
        )

    passed_count = sum(1 for item in results if item["passed"])
    failed_count = len(results) - passed_count
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "llm_mode": llm_mode,
        "real_docker_used": use_real_docker,
        "total_cases": len(results),
        "passed": passed_count,
        "failed": failed_count,
        "pass_rate_percent": round((passed_count / len(results)) * 100.0, 2) if results else 0.0,
        "results": results,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = RESULTS_DIR / f"evaluation_{llm_mode}_{timestamp}.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"AgentX Evaluation Report ({llm_mode.upper()} LLM | Docker={'REAL' if use_real_docker else 'MOCKED'})")
    print("-" * 78)
    for item in results:
        status_label = "PASS" if item["passed"] else "FAIL"
        print(f"[{status_label}] {item['id']:8s} | {item['duration_ms']:7.1f} ms | {item['category']}")
    print("-" * 78)
    print(f"Total: {len(results)} | Passed: {passed_count} | Failed: {failed_count} | Pass Rate: {report['pass_rate_percent']}%")
    print(f"Saved report: {report_path}")
    return report_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the AgentX Phase 9 evaluation suite.")
    parser.add_argument(
        "--mode",
        choices=("mocked", "live"),
        default="mocked",
        help="Use mocked LLM responses (deterministic) or live configured Hugging Face API.",
    )
    parser.add_argument(
        "--real-docker",
        action="store_true",
        help="Execute Python evaluation cases inside the real Docker sandbox.",
    )
    args = parser.parse_args()
    run_evaluation(llm_mode=args.mode, use_real_docker=args.real_docker)


if __name__ == "__main__":
    main()
