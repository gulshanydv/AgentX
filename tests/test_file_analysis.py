"""Comprehensive tests for Phase 6 file upload, safe reading, intelligent analysis, and UI."""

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
from app.tools import (
    FileAnalyzer,
    FileReader,
    InvalidFileFormatError,
    UploadedFileNotFoundError,
    UploadedFileStore,
    read_csv_file,
    read_txt_file,
)


def _make_settings(upload_dir: Path, generated_dir: Path, max_mb: int = 10) -> Settings:
    return Settings(
        _env_file=None,
        HF_TOKEN="hf_unit_test_dummy_token",
        HF_MODEL_ID="Qwen/Qwen2.5-Coder-7B-Instruct",
        HF_API_URL="https://router.huggingface.co/v1",
        MODEL_MAX_RETRIES=0,
        UPLOAD_DIR=str(upload_dir),
        GENERATED_FILES_DIR=str(generated_dir),
        MAX_UPLOAD_SIZE_MB=max_mb,
    )


def _mock_llm(
    responses: list[str],
    captured: list[dict[str, object]] | None = None,
) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(json.loads(request.content.decode("utf-8")))
        if not queue:
            raise AssertionError("Unexpected extra LLM request.")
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


class TestFileReaderUnit(unittest.TestCase):
    """Unit tests for chunked CSV reading, TXT reading, encoding fallback, and errors."""

    def test_csv_chunked_reading_computes_exact_stats_and_missing_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "employees.csv"
            csv_path.write_text(
                "name,department,salary\n"
                "Alice,Engineering,8000\n"
                "Bob,Finance,6000\n"
                "Carol,HR,\n"
                "Dave,Engineering,10000\n",
                encoding="utf-8",
            )
            # Force multi-chunk reading (chunk_size=2).
            summary = read_csv_file(
                csv_path,
                file_id="file_1",
                filename="employees.csv",
                sample_size=2,
                chunk_size=2,
            )
            self.assertEqual(summary.row_count, 4)
            self.assertEqual(summary.column_names, ["name", "department", "salary"])
            self.assertEqual(summary.missing_values["salary"], 1)
            self.assertEqual(summary.numeric_stats["salary"]["count"], 3)
            self.assertEqual(summary.numeric_stats["salary"]["mean"], 8000.0)
            self.assertEqual(summary.numeric_stats["salary"]["min"], 6000.0)
            self.assertEqual(summary.numeric_stats["salary"]["max"], 10000.0)
            self.assertEqual(len(summary.sample_rows), 2)

    def test_txt_latin1_encoding_and_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = Path(tmp) / "notes.txt"
            content = "Caf\xe9 report summary.\n" + ("Line of text about AgentX.\n" * 40)
            txt_path.write_bytes(content.encode("latin-1"))

            summary = read_txt_file(
                txt_path,
                file_id="file_2",
                filename="notes.txt",
                max_preview_chars=120,
            )
            self.assertEqual(summary.encoding, "latin-1")
            self.assertTrue(summary.truncated)
            self.assertEqual(summary.line_count, 41)
            self.assertIn("Café", summary.preview_text)

    def test_empty_and_malformed_files_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_csv = Path(tmp) / "empty.csv"
            empty_csv.write_text("", encoding="utf-8")
            with self.assertRaises(InvalidFileFormatError):
                read_csv_file(empty_csv, file_id="f1", filename="empty.csv")

            bad_csv = Path(tmp) / "bad.csv"
            bad_csv.write_text("a,b\n1,2\n3,4,5,6\n", encoding="utf-8")
            with self.assertRaises(InvalidFileFormatError):
                read_csv_file(bad_csv, file_id="f2", filename="bad.csv")

            ws_txt = Path(tmp) / "ws.txt"
            ws_txt.write_text("   \n\t  \n", encoding="utf-8")
            with self.assertRaises(InvalidFileFormatError):
                read_txt_file(ws_txt, file_id="f3", filename="ws.txt")


class TestFileUploadAndAnalysisAPI(unittest.TestCase):
    """Integration tests for upload, validation, listing, analysis, and isolation."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def _setup_app(
        self,
        tmp_path: Path,
        llm_responses: list[str],
        captured: list[dict[str, object]] | None = None,
        max_mb: int = 10,
    ) -> tuple[Settings, UploadedFileStore, FileReader, FileAnalyzer, AgentOrchestrator]:
        upload_dir = tmp_path / "uploads"
        gen_dir = tmp_path / "generated"
        upload_dir.mkdir(exist_ok=True)
        gen_dir.mkdir(exist_ok=True)
        cfg = _make_settings(upload_dir, gen_dir, max_mb=max_mb)
        store = UploadedFileStore()
        reader = FileReader(store=store, upload_dir=upload_dir)
        client = _mock_llm(llm_responses, captured=captured)
        analyzer = FileAnalyzer(llm_client=client, file_reader=reader)
        registry = create_default_registry(file_analyzer=analyzer)
        orchestrator = AgentOrchestrator(llm_client=client, registry=registry)

        app.dependency_overrides[get_uploaded_file_store] = lambda: store
        app.dependency_overrides[get_file_reader] = lambda: reader
        app.dependency_overrides[get_file_analyzer] = lambda: analyzer
        app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator
        return cfg, store, reader, analyzer, orchestrator

    def test_csv_upload_list_and_analyze_with_stats(self) -> None:
        captured: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _, _, _, _ = self._setup_app(
                Path(tmp),
                ["The average salary across 3 employees is 7,500."],
                captured=captured,
            )
            with patch("app.api.file_routes.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    csv_bytes = (
                        b"employee,department,salary\n"
                        b"Alice,Eng,9000\n"
                        b"Bob,Sales,6000\n"
                        b"Cara,Ops,7500\n"
                    )
                    up = api_client.post(
                        "/files/upload",
                        files={"file": ("salaries.csv", csv_bytes, "text/csv")},
                    )
                    self.assertEqual(up.status_code, 200, up.text)
                    up_body = up.json()
                    self.assertTrue(up_body["success"])
                    file_id = up_body["file_id"]
                    self.assertTrue(file_id.startswith("file_"))
                    self.assertEqual(up_body["metadata"]["row_count"], 3)
                    self.assertEqual(
                        up_body["metadata"]["column_names"],
                        ["employee", "department", "salary"],
                    )

                    listed = api_client.get("/files")
                    self.assertEqual(listed.status_code, 200)
                    self.assertEqual(len(listed.json()), 1)

                    ans = api_client.post(
                        f"/files/{file_id}/analyze",
                        json={"query": "Find the average salary."},
                    )
                    self.assertEqual(ans.status_code, 200, ans.text)
                    self.assertIn("7,500", ans.json()["answer"])

            # Verify Pandas computed mean=7500.0 was passed to the LLM context.
            sent_prompt = captured[0]["messages"][-1]["content"]  # type: ignore[index]
            self.assertIn("7500.0", sent_prompt)
            self.assertIn("salaries.csv", sent_prompt)

    def test_txt_upload_and_path_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg, _, _, _, _ = self._setup_app(
                tmp_path,
                ["This note describes Project AgentX milestones."],
            )
            with patch("app.api.file_routes.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    up = api_client.post(
                        "/files/upload",
                        files={
                            "file": (
                                "../../notes.txt",
                                b"Project AgentX has six completed phases.\nAll tests pass.",
                                "text/plain",
                            )
                        },
                    )
                    self.assertEqual(up.status_code, 200, up.text)
                    body = up.json()
                    self.assertEqual(body["filename"], "notes.txt")
                    self.assertEqual(body["metadata"]["line_count"], 2)
                    # Ensure file was stored strictly inside temp uploads dir.
                    stored_files = list((tmp_path / "uploads").glob("*.txt"))
                    self.assertEqual(len(stored_files), 1)

                    ans = api_client.post(
                        f"/files/{body['file_id']}/analyze",
                        json={"query": "Explain the contents of this text file."},
                    )
                    self.assertEqual(ans.status_code, 200)
                    self.assertIn("AgentX", ans.json()["answer"])

    def test_upload_rejections_extension_mime_empty_malformed_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg, _, _, _, _ = self._setup_app(tmp_path, [], max_mb=1)
            with patch("app.api.file_routes.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    # Invalid extension
                    r_ext = api_client.post(
                        "/files/upload",
                        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
                    )
                    self.assertEqual(r_ext.status_code, 400)
                    self.assertEqual(r_ext.json()["error"], "unsupported_file_type")

                    # Invalid MIME type
                    r_mime = api_client.post(
                        "/files/upload",
                        files={"file": ("fake.csv", b"a,b\n1,2\n", "image/png")},
                    )
                    self.assertEqual(r_mime.status_code, 400)
                    self.assertEqual(r_mime.json()["error"], "invalid_mime_type")

                    # Empty file
                    r_empty = api_client.post(
                        "/files/upload",
                        files={"file": ("empty.txt", b"", "text/plain")},
                    )
                    self.assertEqual(r_empty.status_code, 400)
                    self.assertEqual(r_empty.json()["error"], "empty_file")

                    # Malformed CSV
                    r_bad_csv = api_client.post(
                        "/files/upload",
                        files={"file": ("broken.csv", b"a,b\n1,2\n3,4,5\n", "text/csv")},
                    )
                    self.assertEqual(r_bad_csv.status_code, 400)
                    self.assertEqual(r_bad_csv.json()["error"], "invalid_file_content")

                    # Oversized file (> 1 MB)
                    big_data = b"a" * (1024 * 1024 + 10)
                    r_big = api_client.post(
                        "/files/upload",
                        files={"file": ("huge.txt", big_data, "text/plain")},
                    )
                    self.assertEqual(r_big.status_code, 413)
                    self.assertEqual(r_big.json()["error"], "file_too_large")

                    # Ensure rejected files were cleaned up from disk.
                    self.assertEqual(list((tmp_path / "uploads").iterdir()), [])

    def test_invalid_file_id_returns_404_and_agent_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tool_json = json.dumps(
                {
                    "tool_name": "read_uploaded_file",
                    "arguments": {"file_id": "file_missing999", "query": "Summarize it"},
                    "reason": "User asked about an uploaded file.",
                }
            )
            cfg, _, _, _, _ = self._setup_app(Path(tmp), [tool_json])
            with patch("app.api.file_routes.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    r_direct = api_client.post(
                        "/files/file_missing999/analyze",
                        json={"query": "Summarize it"},
                    )
                    self.assertEqual(r_direct.status_code, 404)

                    r_agent = api_client.post(
                        "/agent/chat",
                        json={
                            "message": "Summarize my uploaded file.",
                            "conversation_id": "s_bad",
                            "file_id": "file_missing999",
                        },
                    )
                    self.assertEqual(r_agent.status_code, 500)
                    self.assertFalse(r_agent.json()["success"])
                    self.assertEqual(r_agent.json()["error"], "tool_execution_error")

    def test_multiple_uploaded_files_never_mix_in_agent_sessions(self) -> None:
        captured: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _, _, _, _ = self._setup_app(
                Path(tmp),
                [
                    "__PLACEHOLDER_1__",
                    "Alpha CSV has columns alpha_id and alpha_score.",
                    "__PLACEHOLDER_2__",
                    "Beta CSV has columns beta_id and beta_revenue.",
                ],
                captured=captured,
            )
            with patch("app.api.file_routes.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    up_a = api_client.post(
                        "/files/upload",
                        files={"file": ("alpha.csv", b"alpha_id,alpha_score\n1,95\n", "text/csv")},
                    ).json()
                    up_b = api_client.post(
                        "/files/upload",
                        files={"file": ("beta.csv", b"beta_id,beta_revenue\n9,5000\n", "text/csv")},
                    ).json()

                    # Swap placeholders with real generated file IDs cleanly.
                    fid_a, fid_b = up_a["file_id"], up_b["file_id"]
                    responses = [
                        json.dumps(
                            {
                                "tool_name": "read_uploaded_file",
                                "arguments": {"file_id": fid_a, "query": "What are the column names?"},
                                "reason": "Query targets alpha.csv.",
                            }
                        ),
                        "Alpha CSV has columns alpha_id and alpha_score.",
                        json.dumps(
                            {
                                "tool_name": "read_uploaded_file",
                                "arguments": {"file_id": fid_b, "query": "What are the column names?"},
                                "reason": "Query targets beta.csv.",
                            }
                        ),
                        "Beta CSV has columns beta_id and beta_revenue.",
                    ]
                    mock_client = _mock_llm(responses, captured=captured)
                    captured.clear()
                    # Reuse the exact overridden analyzer/orchestrator's store & reader.
                    override_reader = app.dependency_overrides[get_file_reader]()
                    analyzer = FileAnalyzer(llm_client=mock_client, file_reader=override_reader)
                    orch = AgentOrchestrator(
                        llm_client=mock_client,
                        registry=create_default_registry(file_analyzer=analyzer),
                    )
                    app.dependency_overrides[get_agent_orchestrator] = lambda: orch

                    r_a = api_client.post(
                        "/agent/chat",
                        json={
                            "message": "What are the column names?",
                            "conversation_id": "session_alpha",
                            "file_id": fid_a,
                        },
                    )
                    r_b = api_client.post(
                        "/agent/chat",
                        json={
                            "message": "What are the column names?",
                            "conversation_id": "session_beta",
                            "file_id": fid_b,
                        },
                    )

            self.assertEqual(r_a.status_code, 200, r_a.text)
            self.assertEqual(r_b.status_code, 200, r_b.text)
            self.assertEqual(r_a.json()["status"], AgentStatus.COMPLETED.value)
            self.assertEqual(r_b.json()["status"], AgentStatus.COMPLETED.value)

            # Verify analysis prompt for file A contained ONLY alpha columns, never beta.
            alpha_analysis_prompt = captured[1]["messages"][-1]["content"]  # type: ignore[index]
            beta_analysis_prompt = captured[3]["messages"][-1]["content"]  # type: ignore[index]
            self.assertIn("alpha_score", alpha_analysis_prompt)
            self.assertNotIn("beta_revenue", alpha_analysis_prompt)
            self.assertIn("beta_revenue", beta_analysis_prompt)
            self.assertNotIn("alpha_score", beta_analysis_prompt)

    def test_route_order_download_endpoint_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg, _, _, _, _ = self._setup_app(tmp_path, [])
            sample = tmp_path / "generated" / "sample.pptx"
            sample.write_bytes(b"PK\x03\x04fake")
            with patch("app.api.files.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    r = api_client.get("/files/sample.pptx")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.content, b"PK\x03\x04fake")


class TestStreamlitFrontendSmoke(unittest.TestCase):
    """Smoke test verifying the updated Streamlit UI renders cleanly."""

    def test_streamlit_app_renders_without_exceptions(self) -> None:
        app_path = Path(__file__).resolve().parent.parent / "frontend" / "streamlit_app.py"
        with patch("frontend.streamlit_app._check_backend_health", return_value=None):
            at = AppTest.from_file(str(app_path)).run(timeout=15)
        self.assertFalse(at.exception, at.exception)
        titles = [t.value for t in at.title]
        self.assertIn("AgentX", titles)


if __name__ == "__main__":
    unittest.main()
