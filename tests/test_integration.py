"""End-to-end integration tests for Phase 7 FastAPI backend + Streamlit frontend."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
from streamlit.testing.v1 import AppTest

from app.agent import AgentOrchestrator, AgentStatus, create_default_registry
from app.api.agent import get_agent_orchestrator
from app.api.file_routes import get_file_analyzer, get_file_reader, get_uploaded_file_store
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app
from app.sandbox import DockerSandboxRunner, SandboxExecutionResult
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
import frontend.streamlit_app as ui_module


def _mock_llm(responses: list[str]) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(_: httpx.Request) -> httpx.Response:
        if not queue:
            raise AssertionError("Unexpected extra LLM call.")
        return httpx.Response(
            200,
            json={
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": queue.pop(0)},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    return HuggingFaceModelClient(
        settings=Settings(_env_file=None, HF_TOKEN="hf_dummy", MODEL_MAX_RETRIES=0),
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0.0,
    )


class _ScriptedSandbox(DockerSandboxRunner):
    def __init__(self, result: SandboxExecutionResult) -> None:
        super().__init__()
        self._result = result

    async def execute(self, code: str) -> SandboxExecutionResult:
        return self._result


class TestBackendMiddlewareAndHandlers(unittest.TestCase):
    """Verify CORS, X-Request-ID logging, centralized errors, and enriched /health."""

    def test_health_and_request_id_and_cors(self) -> None:
        with TestClient(app) as client:
            resp = client.get(
                "/health",
                headers={"Origin": "http://localhost:8501"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("X-Request-ID", resp.headers)
        self.assertEqual(
            resp.headers.get("access-control-allow-origin"),
            "http://localhost:8501",
        )
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["phase"].startswith("phase-"))
        self.assertEqual(len(body["tools_registered"]), 6)
        self.assertIn("token_configured", body)
        self.assertNotIn("HF_TOKEN", body)

    def test_centralized_validation_and_404_error_shape(self) -> None:
        with TestClient(app) as client:
            r422 = client.post("/agent/chat", json={"message": "   "})
            self.assertEqual(r422.status_code, 422)
            self.assertFalse(r422.json()["success"])
            self.assertEqual(r422.json()["error"], "validation_error")

            r404 = client.get("/nonexistent-route")
            self.assertEqual(r404.status_code, 404)
            self.assertFalse(r404.json()["success"])
            self.assertEqual(r404.json()["error"], "http_error")

    def test_delete_session_clears_history_and_file_context(self) -> None:
        with TestClient(app) as client:
            orch = app.state.agent_orchestrator
            orch.conversation_store.append("sess_del", "user", "hi")
            orch.conversation_store.set_active_file("sess_del", "file_123")
            resp = client.delete("/agent/sessions/sess_del")
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["cleared"])
            self.assertEqual(orch.conversation_store.get_history("sess_del"), [])
            self.assertIsNone(orch.conversation_store.get_active_file("sess_del"))


class TestFullWorkflowIntegration(unittest.TestCase):
    """Test complete end-to-end backend workflow across all Phase 1–7 capabilities."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_all_capabilities_end_to_end_and_file_context_clearing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upload_dir = tmp_path / "uploads"
            gen_dir = tmp_path / "generated"
            upload_dir.mkdir()
            gen_dir.mkdir()
            cfg = Settings(
                _env_file=None,
                HF_TOKEN="hf_dummy",
                MODEL_MAX_RETRIES=0,
                UPLOAD_DIR=str(upload_dir),
                GENERATED_FILES_DIR=str(gen_dir),
            )

            pptx_json = json.dumps(
                {
                    "title": "ML Basics",
                    "subtitle": "Core Ideas",
                    "slides": [{"title": "Intro", "bullets": ["Supervised learning"]}],
                }
            )
            docx_json = json.dumps(
                {
                    "title": "RAG Report",
                    "sections": [
                        {
                            "heading": "Overview",
                            "paragraphs": ["Retrieval-augmented generation overview."],
                            "table": {"headers": ["Part", "Role"], "rows": [["Retriever", "Find docs"]]},
                        }
                    ],
                }
            )
            xlsx_json = json.dumps(
                {
                    "workbook_title": "Salary Tracker",
                    "sheets": [
                        {
                            "name": "Salaries",
                            "headers": ["Name", "Monthly", "Annual"],
                            "rows": [["Alice", 5000, None]],
                            "row_formulas": [{"column_header": "Annual", "formula_template": "=B{row}*12"}],
                            "summary_rows": [{"label": "Total", "formulas": {"Monthly": "=SUM(B2:B2)"}}],
                        }
                    ],
                }
            )

            # Queue exact responses for: chat -> python -> pptx -> docx -> xlsx -> csv -> txt
            llm_queue = [
                # 1. General chat
                json.dumps({"tool_name": "plain_response", "arguments": {"query": "Hi"}, "reason": "chat"}),
                "Hello from AgentX!",
                # 2. Python execution
                json.dumps({"tool_name": "execute_python", "arguments": {"task": "Compute 5!"}, "reason": "code"}),
                "```python\nimport math\nprint(math.factorial(5))\n```",
                "Factorial of 5 is 120.",
                # 3. PowerPoint
                json.dumps({"tool_name": "create_powerpoint", "arguments": {"topic": "ML", "slide_count": 1}, "reason": "pptx"}),
                pptx_json,
                "Your PowerPoint deck is ready.",
                # 4. Word
                json.dumps({"tool_name": "create_word_document", "arguments": {"title": "RAG Report", "content": "Overview"}, "reason": "docx"}),
                docx_json,
                "Your Word report is ready.",
                # 5. Excel
                json.dumps({"tool_name": "create_excel", "arguments": {"description": "Salary tracker"}, "reason": "xlsx"}),
                xlsx_json,
                "Your Excel workbook is ready.",
            ]
            client = _mock_llm(llm_queue)
            store = UploadedFileStore()
            reader = FileReader(store=store, upload_dir=upload_dir)
            analyzer = FileAnalyzer(llm_client=client, file_reader=reader)
            executor = CodeExecutor(
                CodeGenerator(client),
                sandbox_runner=_ScriptedSandbox(
                    SandboxExecutionResult(success=True, stdout="120", exit_code=0, execution_time=0.2)
                ),
            )
            registry = create_default_registry(
                code_executor=executor,
                powerpoint_generator=PowerPointGenerator(client, output_dir=gen_dir),
                word_generator=WordGenerator(client, output_dir=gen_dir),
                excel_generator=ExcelGenerator(client, output_dir=gen_dir),
                file_analyzer=analyzer,
            )
            orchestrator = AgentOrchestrator(llm_client=client, registry=registry)

            app.dependency_overrides[get_uploaded_file_store] = lambda: store
            app.dependency_overrides[get_file_reader] = lambda: reader
            app.dependency_overrides[get_file_analyzer] = lambda: analyzer
            app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

            with (
                patch("app.api.file_routes.get_settings", return_value=cfg),
                patch("app.api.files.get_settings", return_value=cfg),
            ):
                with TestClient(app) as api:
                    # 1. Normal chat
                    r_chat = api.post("/agent/chat", json={"message": "Hi", "conversation_id": "c1"})
                    self.assertEqual(r_chat.status_code, 200)
                    self.assertEqual(r_chat.json()["message"], "Hello from AgentX!")

                    # 2. Python execution
                    r_py = api.post("/agent/chat", json={"message": "Compute 5!", "conversation_id": "c1"})
                    self.assertEqual(r_py.status_code, 200)
                    self.assertEqual(r_py.json()["tool_result"]["output"]["stdout"], "120")

                    # 3–5. PowerPoint, Word, Excel generation + real downloads
                    for prompt, expected_ext in (
                        ("Create a 1-slide deck on ML", "pptx"),
                        ("Create a RAG report", "docx"),
                        ("Create a salary Excel sheet", "xlsx"),
                    ):
                        r_doc = api.post("/agent/chat", json={"message": prompt, "conversation_id": "c1"})
                        self.assertEqual(r_doc.status_code, 200, r_doc.text)
                        body = r_doc.json()
                        self.assertEqual(body["file_type"], expected_ext)
                        dl = api.get(body["download_url"])
                        self.assertEqual(dl.status_code, 200)
                        self.assertGreater(len(dl.content), 1000)

                    # 6–7. Upload CSV and TXT
                    r_csv = api.post(
                        "/files/upload",
                        files={"file": ("data.csv", b"name,val\nA,10\nB,20\n", "text/csv")},
                    )
                    r_txt = api.post(
                        "/files/upload",
                        files={"file": ("info.txt", b"AgentX phase 7 notes.", "text/plain")},
                    )
                    self.assertEqual(r_csv.status_code, 200)
                    self.assertEqual(r_txt.status_code, 200)
                    fid_csv = r_csv.json()["file_id"]

                    # Verify explicit file_id bind and clear via `file_id: null`
                    orchestrator.conversation_store.set_active_file("c_ctx", fid_csv)
                    self.assertEqual(orchestrator.conversation_store.get_active_file("c_ctx"), fid_csv)
                    client_ctx = _mock_llm(
                        [
                            json.dumps({"tool_name": "plain_response", "arguments": {"query": "Hi"}, "reason": "chat"}),
                            "Cleared!",
                        ]
                    )
                    orchestrator_ctx = AgentOrchestrator(llm_client=client_ctx, registry=registry)
                    orchestrator_ctx.conversation_store.set_active_file("c_ctx", fid_csv)
                    app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator_ctx
                    r_clear = api.post(
                        "/agent/chat",
                        json={"message": "Hi", "conversation_id": "c_ctx", "file_id": None},
                    )
                    self.assertEqual(r_clear.status_code, 200)
                    self.assertIsNone(orchestrator_ctx.conversation_store.get_active_file("c_ctx"))


class TestStreamlitFrontendIntegration(unittest.TestCase):
    """Verify Streamlit UI handles connected, disconnected, timeout, and chat submit states."""

    def test_frontend_renders_disconnected_and_connected(self) -> None:
        app_path = str(Path(__file__).resolve().parent.parent / "frontend" / "streamlit_app.py")
        with patch("httpx.get", side_effect=httpx.ConnectError("refused")):
            at_down = AppTest.from_file(app_path).run(timeout=15)
        self.assertFalse(at_down.exception, at_down.exception)
        self.assertTrue(any("unreachable" in e.value.lower() for e in at_down.error))

        ok_resp = httpx.Response(
            200,
            json={"status": "ok", "phase": "phase-7-full-integration", "model_id": "test-model"},
        )
        with patch("httpx.get", return_value=ok_resp):
            at_up = AppTest.from_file(app_path).run(timeout=15)
        self.assertFalse(at_up.exception, at_up.exception)
        self.assertTrue(any("connected" in s.value.lower() for s in at_up.success))

    def test_frontend_error_handling_for_timeout_and_connect_error(self) -> None:
        with patch("frontend.streamlit_app.httpx.post", side_effect=httpx.ReadTimeout("timeout")):
            res_timeout = ui_module._send_agent_message("hi", conversation_id="c1", file_id=None)
        self.assertFalse(res_timeout["success"])
        self.assertIn("timed out", res_timeout["message"].lower())

        with patch(
            "frontend.streamlit_app.httpx.post",
            side_effect=httpx.ConnectError("refused"),
        ):
            res_conn = ui_module._send_agent_message("hi", conversation_id="c1", file_id=None)
        self.assertFalse(res_conn["success"])
        self.assertIn("cannot connect", res_conn["message"].lower())


if __name__ == "__main__":
    unittest.main()
