"""LLM-powered intelligent analysis over uploaded CSV and TXT files."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel, Field

from app.llm import HuggingFaceModelClient, LLMError
from app.tools.file_reader import (
    CsvFileSummary,
    FileReader,
    TxtFileSummary,
    extract_matching_txt_lines,
)

logger = logging.getLogger(__name__)

_FILE_ANALYSIS_SYSTEM_PROMPT = """You are AgentX, an accurate data and document analysis assistant.
Answer the user's question using ONLY the provided file summary, statistics, and excerpt.

Rules:
1. For CSV files, trust the exact Pandas-computed `row_count`, `column_names`, `missing_values`, and `numeric_stats` (count, sum, mean, min, max).
2. Cite exact values from the provided data. Do NOT fabricate rows, columns, or statistics.
3. If the requested information is NOT present in the provided file summary or excerpt (for example, a column does not exist or the file was truncated before that section), clearly state that the information is unavailable in the provided data.
4. Keep answers concise, clear, and well structured."""


class FileAnalysisError(Exception):
    """Raised when analyzing an uploaded file fails (e.g., upstream LLM failure)."""


class FileAnalysisResult(BaseModel):
    """Structured result returned by `FileAnalyzer`."""

    success: bool = True
    file_id: str
    filename: str
    file_type: str
    query: str
    answer: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    context_truncated: bool = False


class FileAnalyzer:
    """Analyzes a single uploaded CSV or TXT file using Pandas summaries and the shared LLM client."""

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        file_reader: FileReader,
        *,
        max_tokens: int = 1024,
    ) -> None:
        self.llm_client = llm_client
        self.file_reader = file_reader
        self.max_tokens = max_tokens

    def build_context(self, file_id: str, query: str) -> tuple[str, dict[str, Any], bool, str, str]:
        """Build a bounded LLM context string strictly for `file_id`.

        Returns `(context_text, metadata_dict, truncated, filename, file_type)`.
        """
        summary = self.file_reader.read_file(file_id)

        if isinstance(summary, CsvFileSummary):
            context_dict = {
                "file_id": summary.file_id,
                "filename": summary.filename,
                "file_type": "csv",
                "encoding": summary.encoding,
                "row_count": summary.row_count,
                "column_names": summary.column_names,
                "dtypes": summary.dtypes,
                "missing_values": summary.missing_values,
                "numeric_stats": summary.numeric_stats,
                "sample_rows": summary.sample_rows,
            }
            truncated = summary.row_count > len(summary.sample_rows)
            if truncated:
                context_dict["note"] = (
                    f"Only the first {len(summary.sample_rows)} of {summary.row_count} rows are shown "
                    "as sample_rows; row_count, missing_values, and numeric_stats cover the ENTIRE file."
                )
            context_text = json.dumps(context_dict, indent=2, ensure_ascii=False, default=str)
            metadata = {
                "row_count": summary.row_count,
                "column_names": summary.column_names,
                "missing_values": summary.missing_values,
                "numeric_stats": summary.numeric_stats,
                "sample_row_count": len(summary.sample_rows),
            }
            return context_text, metadata, truncated, summary.filename, "csv"

        assert isinstance(summary, TxtFileSummary)
        _, safe_path = self.file_reader.resolve_record_path(file_id)
        matched_excerpt = ""
        if summary.truncated:
            matched_excerpt = extract_matching_txt_lines(
                safe_path,
                query,
                encoding=summary.encoding,
                max_chars=2000,
            )

        context_parts = [
            f"file_id: {summary.file_id}",
            f"filename: {summary.filename}",
            f"file_type: txt",
            f"line_count: {summary.line_count}",
            f"word_count: {summary.word_count}",
            f"char_count: {summary.char_count}",
            f"truncated: {summary.truncated}",
            "",
            "--- TEXT PREVIEW ---",
            summary.preview_text,
        ]
        if matched_excerpt:
            context_parts.extend(["", "--- MATCHING LINES FOR QUERY ---", matched_excerpt])

        metadata = {
            "line_count": summary.line_count,
            "word_count": summary.word_count,
            "char_count": summary.char_count,
            "truncated": summary.truncated,
        }
        return "\n".join(context_parts), metadata, summary.truncated, summary.filename, "txt"

    async def analyze(self, file_id: str, query: str) -> FileAnalysisResult:
        """Analyze the uploaded file identified by `file_id` to answer `query`."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValueError("Analysis query must not be empty.")

        context_text, metadata, truncated, filename, file_type = self.build_context(
            file_id,
            cleaned_query,
        )
        prompt = (
            f"Uploaded file context:\n{context_text}\n\n"
            f"User question: {cleaned_query}\n\n"
            "Provide an accurate answer grounded strictly in the file context above."
        )

        try:
            response = await self.llm_client.generate(
                prompt,
                system_prompt=_FILE_ANALYSIS_SYSTEM_PROMPT,
                temperature=0.1,
                max_tokens=self.max_tokens,
            )
        except LLMError as exc:
            logger.warning("LLM error during file analysis (file_id=%s): %s", file_id, exc.message)
            raise FileAnalysisError(f"LLM error while analyzing file '{file_id}': {exc.message}") from exc

        return FileAnalysisResult(
            success=True,
            file_id=file_id,
            filename=filename,
            file_type=file_type,
            query=cleaned_query,
            answer=response.content,
            metadata=metadata,
            context_truncated=truncated,
        )
