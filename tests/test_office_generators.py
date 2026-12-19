"""Comprehensive tests for Phase 5 PowerPoint, Word, Excel generation and file downloads."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient
import httpx
from openpyxl import load_workbook
from pptx import Presentation

from app.agent import AgentOrchestrator, AgentStatus, create_default_registry
from app.api.agent import get_agent_orchestrator
from app.config import Settings
from app.llm import HuggingFaceModelClient
from app.main import app
from app.tools import (
    ExcelGenerator,
    OfficeGenerationError,
    PowerPointGenerator,
    WordGenerator,
    resolve_safe_file_path,
    sanitize_filename_stem,
)


def _make_settings(generated_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        HF_TOKEN="hf_unit_test_dummy_token",
        HF_MODEL_ID="Qwen/Qwen2.5-Coder-7B-Instruct",
        HF_API_URL="https://router.huggingface.co/v1",
        MODEL_MAX_RETRIES=0,
        GENERATED_FILES_DIR=str(generated_dir),
    )


def _mock_llm(responses: list[str | tuple[int, str]]) -> HuggingFaceModelClient:
    queue = list(responses)

    def handler(_: httpx.Request) -> httpx.Response:
        if not queue:
            raise AssertionError("Unexpected extra LLM request.")
        item = queue.pop(0)
        if isinstance(item, tuple):
            status_code, body = item
            return httpx.Response(status_code, json={"error": body})
        return httpx.Response(
            200,
            json={
                "model": "Qwen/Qwen2.5-Coder-7B-Instruct",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": item},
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


def _sample_pptx_json(slide_count: int = 5) -> str:
    return json.dumps(
        {
            "title": "Generative AI Overview",
            "subtitle": "Foundations, Models, and Real-World Impact",
            "slides": [
                {
                    "title": f"Slide {i}: Key Concept {i}",
                    "bullets": [
                        f"Core insight {i} about generative models",
                        f"Practical enterprise application {i}",
                        f"Evaluation metric and guardrail {i}",
                    ],
                    "speaker_notes": f"Notes for slide {i}.",
                }
                for i in range(1, slide_count + 1)
            ],
        }
    )


def _sample_docx_json() -> str:
    return json.dumps(
        {
            "title": "AI-Powered Chatbot Project Report",
            "subtitle": "Design, Architecture, and Evaluation",
            "sections": [
                {
                    "heading": "Introduction",
                    "level": 1,
                    "paragraphs": [
                        "This report documents the design of an AI-powered enterprise chatbot."
                    ],
                    "bullets": [],
                    "numbered_items": [],
                    "table": None,
                },
                {
                    "heading": "Objectives",
                    "level": 1,
                    "paragraphs": ["The project focuses on accuracy, speed, and reliability."],
                    "bullets": [
                        "Answer user queries grounded in documentation.",
                        "Minimize hallucinated responses.",
                    ],
                    "numbered_items": ["Collect domain corpus", "Index embeddings", "Evaluate answers"],
                    "table": None,
                },
                {
                    "heading": "Architecture & Technologies",
                    "level": 1,
                    "paragraphs": ["A modular Python backend powers inference and retrieval."],
                    "bullets": [],
                    "numbered_items": [],
                    "table": {
                        "caption": "Core Technology Stack",
                        "headers": ["Layer", "Technology", "Purpose"],
                        "rows": [
                            ["API", "FastAPI", "REST endpoints"],
                            ["UI", "Streamlit", "Interactive frontend"],
                            ["LLM", "Qwen2.5-Coder", "Response generation"],
                        ],
                    },
                },
                {
                    "heading": "Conclusion",
                    "level": 1,
                    "paragraphs": ["The architecture supports scalable future enhancements."],
                    "bullets": [],
                    "numbered_items": [],
                    "table": None,
                },
            ],
        }
    )


def _sample_xlsx_json() -> str:
    return json.dumps(
        {
            "workbook_title": "Employee Salary Sheet",
            "sheets": [
                {
                    "name": "Salaries",
                    "headers": ["Employee Name", "Department", "Monthly Salary", "Annual Salary"],
                    "rows": [
                        ["Alice Johnson", "Engineering", 7500, None],
                        ["Bob Smith", "Finance", 6200, None],
                        ["Carol Lee", "Operations", 5800, None],
                    ],
                    "column_formats": {
                        "Monthly Salary": "currency",
                        "Annual Salary": "currency",
                    },
                    "row_formulas": [
                        {
                            "column_header": "Annual Salary",
                            "formula_template": "=C{row}*12",
                        }
                    ],
                    "summary_rows": [
                        {
                            "label": "Total Salary",
                            "formulas": {
                                "Monthly Salary": "=SUM(C2:C4)",
                                "Annual Salary": "=SUM(D2:D4)",
                            },
                        }
                    ],
                    "freeze_header": True,
                    "add_filter": True,
                },
                {
                    "name": "Summary",
                    "headers": ["Metric", "Value"],
                    "rows": [["Headcount", None]],
                    "column_formats": {"Value": "integer"},
                    "row_formulas": [
                        {"column_header": "Value", "formula_template": "=COUNTA(Salaries!A2:A4)"}
                    ],
                    "summary_rows": [],
                    "freeze_header": True,
                    "add_filter": False,
                },
            ],
        }
    )


class TestFileStorageSecurity(unittest.TestCase):
    """Tests for filename sanitization and path traversal protection."""

    def test_sanitize_filename_stem(self) -> None:
        self.assertEqual(sanitize_filename_stem("My Report: 2026 / Q1!"), "my_report_2026_q1")
        self.assertEqual(sanitize_filename_stem("../../etc/passwd"), "etc_passwd")
        self.assertEqual(sanitize_filename_stem("CON"), "con_file")
        self.assertEqual(sanitize_filename_stem("!!!"), "document")

    def test_resolve_safe_file_path_blocks_traversal_and_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            valid = base / "report_1.docx"
            valid.write_bytes(b"ok")
            (base / ".gitkeep").write_text("", encoding="utf-8")

            self.assertEqual(resolve_safe_file_path(base, "report_1.docx"), valid.resolve())
            for bad in ("../secret.txt", "..\\secret.txt", "sub/file.docx", "bad\x00name.docx"):
                with self.assertRaises(ValueError):
                    resolve_safe_file_path(base, bad)
            with self.assertRaises(FileNotFoundError):
                resolve_safe_file_path(base, ".gitkeep")
            with self.assertRaises(FileNotFoundError):
                resolve_safe_file_path(base, "does_not_exist.pptx")


class TestPowerPointGenerator(unittest.IsolatedAsyncioTestCase):
    """Tests for real PowerPoint (.pptx) file generation."""

    async def test_generates_title_plus_five_content_slides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([_sample_pptx_json(5)])
            gen = PowerPointGenerator(client, output_dir=Path(tmp))
            async with client:
                result = await gen.generate("Generative AI", 5)

            self.assertTrue(result.success)
            self.assertEqual(result.file_type, "pptx")
            self.assertTrue(result.download_url.startswith("/files/"))
            path = Path(result.file_path)
            self.assertTrue(path.is_file())

            prs = Presentation(str(path))
            # Counting convention: 1 title slide + 5 content slides = 6 total slides.
            self.assertEqual(len(prs.slides), 6)
            self.assertEqual(result.metadata["content_slides"], 5)
            self.assertEqual(result.metadata["total_slides"], 6)
            title_text = " ".join(s.text for s in prs.slides[0].shapes if s.has_text_frame)
            self.assertIn("Generative AI Overview", title_text)
            slide_2_text = " ".join(s.text for s in prs.slides[1].shapes if s.has_text_frame)
            self.assertIn("Slide 1: Key Concept 1", slide_2_text)
            self.assertIn("Notes for slide 1.", prs.slides[1].notes_slide.notes_text_frame.text)

    async def test_duplicate_generations_create_unique_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([_sample_pptx_json(2), _sample_pptx_json(2)])
            gen = PowerPointGenerator(client, output_dir=Path(tmp))
            async with client:
                r1 = await gen.generate("Generative AI", 2)
                r2 = await gen.generate("Generative AI", 2)
            self.assertNotEqual(r1.filename, r2.filename)
            self.assertTrue(Path(r1.file_path).is_file())
            self.assertTrue(Path(r2.file_path).is_file())

    async def test_invalid_inputs_and_generation_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm(["not json", "still not json"])
            gen = PowerPointGenerator(client, output_dir=Path(tmp), max_parse_retries=1)
            async with client:
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("   ", 3)
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("AI", 0)
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("AI", 3)


class TestWordGenerator(unittest.IsolatedAsyncioTestCase):
    """Tests for real Word (.docx) file generation."""

    async def test_generates_headings_paragraphs_lists_and_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([_sample_docx_json()])
            gen = WordGenerator(client, output_dir=Path(tmp))
            async with client:
                result = await gen.generate(
                    "AI-Powered Chatbot Project Report",
                    "Introduction, objectives, architecture, technologies, and conclusion",
                )

            self.assertTrue(result.success)
            self.assertEqual(result.file_type, "docx")
            path = Path(result.file_path)
            self.assertTrue(path.is_file())

            doc = Document(str(path))
            all_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("AI-Powered Chatbot Project Report", all_text)
            self.assertIn("Introduction", all_text)
            self.assertIn("Objectives", all_text)
            self.assertIn("Conclusion", all_text)

            styles = {p.style.name for p in doc.paragraphs}
            self.assertIn("Heading 1", styles)
            self.assertIn("List Bullet", styles)
            self.assertIn("List Number", styles)

            self.assertEqual(len(doc.tables), 1)
            table = doc.tables[0]
            self.assertEqual([c.text for c in table.rows[0].cells], ["Layer", "Technology", "Purpose"])
            self.assertEqual(len(table.rows), 4)  # 1 header + 3 data rows

    async def test_invalid_inputs_and_duplicate_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([_sample_docx_json(), _sample_docx_json()])
            gen = WordGenerator(client, output_dir=Path(tmp))
            async with client:
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("   ", "Some content")
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("Report", "   ")
                r1 = await gen.generate("Report", "Content A")
                r2 = await gen.generate("Report", "Content B")
            self.assertNotEqual(r1.filename, r2.filename)


class TestExcelGenerator(unittest.IsolatedAsyncioTestCase):
    """Tests for real Excel (.xlsx) workbook generation with working formulas."""

    async def test_generates_multi_sheet_workbook_with_formulas_and_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([_sample_xlsx_json()])
            gen = ExcelGenerator(client, output_dir=Path(tmp))
            async with client:
                result = await gen.generate(
                    "Employee salary sheet with monthly, annual, and total salary"
                )

            self.assertTrue(result.success)
            self.assertEqual(result.file_type, "xlsx")
            path = Path(result.file_path)
            self.assertTrue(path.is_file())

            wb = load_workbook(str(path), data_only=False)
            self.assertEqual(wb.sheetnames, ["Salaries", "Summary"])

            ws = wb["Salaries"]
            self.assertEqual(
                [ws.cell(row=1, column=i).value for i in range(1, 5)],
                ["Employee Name", "Department", "Monthly Salary", "Annual Salary"],
            )
            self.assertTrue(ws.cell(row=1, column=1).font.bold)
            self.assertEqual(ws.freeze_panes, "A2")
            self.assertEqual(ws.auto_filter.ref, "A1:D4")
            self.assertEqual(ws.cell(row=2, column=3).value, 7500)
            self.assertEqual(ws.cell(row=2, column=3).number_format, "$#,##0.00")
            # Formulas MUST be real Excel formula strings starting with '='.
            self.assertEqual(ws.cell(row=2, column=4).value, "=C2*12")
            self.assertEqual(ws.cell(row=4, column=4).value, "=C4*12")
            self.assertEqual(ws.cell(row=5, column=1).value, "Total Salary")
            self.assertEqual(ws.cell(row=5, column=3).value, "=SUM(C2:C4)")
            self.assertEqual(ws.cell(row=5, column=4).value, "=SUM(D2:D4)")

            summary_ws = wb["Summary"]
            self.assertEqual(summary_ws.cell(row=2, column=2).value, "=COUNTA(Salaries!A2:A4)")
            self.assertGreaterEqual(result.metadata["formula_count"], 6)

    async def test_rejects_non_formula_strings_and_empty_description(self) -> None:
        bad_json = json.dumps(
            {
                "workbook_title": "Bad",
                "sheets": [
                    {
                        "name": "Sheet1",
                        "headers": ["A", "B"],
                        "rows": [[1, 2]],
                        "row_formulas": [{"column_header": "B", "formula_template": "2"}],
                    }
                ],
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            client = _mock_llm([bad_json, bad_json])
            gen = ExcelGenerator(client, output_dir=Path(tmp), max_parse_retries=1)
            async with client:
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("   ")
                with self.assertRaises(OfficeGenerationError):
                    await gen.generate("Workbook with bad formula")


class TestAgentOfficeIntegrationAndDownloadAPI(unittest.TestCase):
    """End-to-end tests wiring AgentOrchestrator, Office generators, and `GET /files/{filename}`."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def _run_agent_with_temp_dir(self, responses: list[str | tuple[int, str]], message: str) -> tuple[dict, bytes | None]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = _make_settings(tmp_path)
            client = _mock_llm(responses)
            registry = create_default_registry(
                powerpoint_generator=PowerPointGenerator(client, output_dir=tmp_path),
                word_generator=WordGenerator(client, output_dir=tmp_path),
                excel_generator=ExcelGenerator(client, output_dir=tmp_path),
            )
            orchestrator = AgentOrchestrator(llm_client=client, registry=registry)
            app.dependency_overrides[get_agent_orchestrator] = lambda: orchestrator

            with patch("app.api.files.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    resp = api_client.post("/agent/chat", json={"message": message})
                    self.assertEqual(resp.status_code, 200, resp.text)
                    body = resp.json()
                    downloaded: bytes | None = None
                    if body.get("download_url"):
                        dl = api_client.get(body["download_url"])
                        self.assertEqual(dl.status_code, 200)
                        downloaded = dl.content
                    return body, downloaded

    def test_agent_routes_and_downloads_powerpoint(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "create_powerpoint",
                "arguments": {"topic": "Machine Learning", "slide_count": 3},
                "reason": "Presentation requested.",
            }
        )
        body, content = self._run_agent_with_temp_dir(
            [tool_json, _sample_pptx_json(3), "Your presentation is ready."],
            "Create a 3-slide presentation about machine learning.",
        )
        self.assertTrue(body["success"])
        self.assertEqual(body["tool_name"], "create_powerpoint")
        self.assertEqual(body["file_type"], "pptx")
        self.assertTrue(body["filename"].endswith(".pptx"))
        self.assertEqual(body["download_url"], f"/files/{body['filename']}")
        assert content is not None and len(content) > 1000

    def test_agent_routes_and_downloads_word_document(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "create_word_document",
                "arguments": {"title": "RAG Project Report", "content": "Explain RAG architecture."},
                "reason": "Word report requested.",
            }
        )
        body, content = self._run_agent_with_temp_dir(
            [tool_json, _sample_docx_json(), "Your Word report is ready."],
            "Prepare a project report about RAG.",
        )
        self.assertTrue(body["success"])
        self.assertEqual(body["tool_name"], "create_word_document")
        self.assertEqual(body["file_type"], "docx")
        self.assertTrue(body["filename"].endswith(".docx"))
        assert content is not None and len(content) > 1000

    def test_agent_routes_and_downloads_excel(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "create_excel",
                "arguments": {"description": "Monthly expenses tracker with totals"},
                "reason": "Excel workbook requested.",
            }
        )
        body, content = self._run_agent_with_temp_dir(
            [tool_json, _sample_xlsx_json(), "Your Excel sheet is ready."],
            "Create an Excel sheet to calculate monthly expenses.",
        )
        self.assertTrue(body["success"])
        self.assertEqual(body["tool_name"], "create_excel")
        self.assertEqual(body["file_type"], "xlsx")
        self.assertTrue(body["filename"].endswith(".xlsx"))
        assert content is not None and len(content) > 1000

    def test_normal_question_does_not_generate_files(self) -> None:
        tool_json = json.dumps(
            {
                "tool_name": "plain_response",
                "arguments": {"query": "Explain how Excel formulas work."},
                "reason": "Conceptual question.",
            }
        )
        body, content = self._run_agent_with_temp_dir(
            [tool_json, "Excel formulas start with '=' and perform calculations."],
            "Explain how Excel formulas work.",
        )
        self.assertTrue(body["success"])
        self.assertEqual(body["status"], AgentStatus.COMPLETED.value)
        self.assertEqual(body["tool_name"], "plain_response")
        self.assertIsNone(body["filename"])
        self.assertIsNone(body["download_url"])
        self.assertIsNone(content)

    def test_download_api_error_responses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_settings(Path(tmp))
            with patch("app.api.files.get_settings", return_value=cfg):
                with TestClient(app) as api_client:
                    r_missing = api_client.get("/files/missing.pptx")
                    self.assertEqual(r_missing.status_code, 404)
                    # Encoded forward slash is blocked by the router (404) or handler (400).
                    r_traversal_slash = api_client.get("/files/..%2Fsecret.txt")
                    self.assertIn(r_traversal_slash.status_code, (400, 404))
                    # Encoded backslash reaches our handler and is rejected with 400.
                    r_traversal_backslash = api_client.get("/files/..%5Csecret.txt")
                    self.assertEqual(r_traversal_backslash.status_code, 400)
                    r_dotfile = api_client.get("/files/.gitkeep")
                    self.assertEqual(r_dotfile.status_code, 404)


if __name__ == "__main__":
    unittest.main()
