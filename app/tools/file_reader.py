"""Safe, memory-bounded reader and metadata store for uploaded CSV and TXT files."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
from pydantic import BaseModel, Field

from app.config import get_settings
from app.tools.file_storage import resolve_safe_file_path

logger = logging.getLogger(__name__)

_ENCODINGS = ("utf-8-sig", "utf-8", "latin-1")
_CSV_CHUNK_SIZE = 10_000
_DEFAULT_SAMPLE_ROWS = 10
_DEFAULT_TXT_PREVIEW_CHARS = 6_000


class FileReadError(Exception):
    """Base exception for uploaded file reading errors."""


class UploadedFileNotFoundError(FileReadError):
    """Raised when a requested `file_id` is unknown or its file is missing on disk."""


class InvalidFileFormatError(FileReadError):
    """Raised when an uploaded file is empty, malformed, or unsupported."""


class UploadedFileRecord(BaseModel):
    """Metadata registered for a single uploaded file."""

    file_id: str
    original_filename: str
    stored_filename: str
    file_type: str  # "csv" | "txt"
    content_type: str
    size_bytes: int
    uploaded_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class CsvFileSummary(BaseModel):
    """Structured summary extracted from a CSV file via chunked Pandas reads."""

    file_id: str
    filename: str
    file_type: str = "csv"
    encoding: str
    column_names: list[str]
    row_count: int
    dtypes: dict[str, str]
    missing_values: dict[str, int]
    numeric_stats: dict[str, dict[str, float]] = Field(default_factory=dict)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class TxtFileSummary(BaseModel):
    """Structured summary extracted from a TXT file using bounded streaming reads."""

    file_id: str
    filename: str
    file_type: str = "txt"
    encoding: str
    line_count: int
    word_count: int
    char_count: int
    truncated: bool
    preview_text: str


UploadedFileSummary = CsvFileSummary | TxtFileSummary


class UploadedFileStore:
    """In-memory registry mapping unique `file_id` values to isolated uploaded files."""

    def __init__(self) -> None:
        self._records: dict[str, UploadedFileRecord] = {}

    @staticmethod
    def generate_file_id() -> str:
        return f"file_{uuid4().hex[:12]}"

    def add(self, record: UploadedFileRecord) -> None:
        self._records[record.file_id] = record

    def get(self, file_id: str) -> UploadedFileRecord:
        cleaned = file_id.strip()
        if not cleaned or cleaned not in self._records:
            raise UploadedFileNotFoundError(f"Uploaded file ID '{file_id}' was not found.")
        return self._records[cleaned]

    def has(self, file_id: str) -> bool:
        return file_id.strip() in self._records

    def list_records(self) -> list[UploadedFileRecord]:
        return list(self._records.values())

    def remove(self, file_id: str) -> None:
        self._records.pop(file_id.strip(), None)


def _clean_sample_value(value: Any) -> Any:
    if pd.isna(value):
        return None
    if isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    return text if len(text) <= 120 else f"{text[:117]}..."


def read_csv_file(
    path: Path,
    *,
    file_id: str,
    filename: str,
    sample_size: int = _DEFAULT_SAMPLE_ROWS,
    chunk_size: int = _CSV_CHUNK_SIZE,
) -> CsvFileSummary:
    """Stream a CSV file in chunks using Pandas to compute exact metadata and stats."""
    if not path.is_file():
        raise UploadedFileNotFoundError(f"CSV file for '{file_id}' is missing from storage.")
    if path.stat().st_size == 0:
        raise InvalidFileFormatError("The uploaded CSV file is empty.")

    last_decode_error: Exception | None = None
    for encoding in _ENCODINGS:
        try:
            row_count = 0
            column_names: list[str] = []
            dtypes: dict[str, str] = {}
            missing_values: dict[str, int] = {}
            sample_rows: list[dict[str, Any]] = []
            num_acc: dict[str, dict[str, float]] = {}

            reader = pd.read_csv(
                path,
                encoding=encoding,
                chunksize=chunk_size,
                on_bad_lines="error",
            )
            for chunk_idx, chunk in enumerate(reader):
                if chunk_idx == 0:
                    column_names = [str(col) for col in chunk.columns]
                    if not column_names:
                        raise InvalidFileFormatError("The uploaded CSV file has no column headers.")
                    dtypes = {str(col): str(dtype) for col, dtype in chunk.dtypes.items()}
                    missing_values = {col: 0 for col in column_names}

                    head_df = chunk.head(sample_size)
                    for record in head_df.to_dict(orient="records"):
                        sample_rows.append(
                            {str(k): _clean_sample_value(v) for k, v in record.items()}
                        )

                row_count += len(chunk)

                # Accumulate exact missing value counts across chunks.
                nulls = chunk.isna().sum()
                for col in column_names:
                    missing_values[col] += int(nulls[col])

                # Accumulate exact numeric stats incrementally (count, sum, min, max).
                numeric_df = chunk.select_dtypes(include="number")
                for col in numeric_df.columns:
                    col_name = str(col)
                    series = pd.to_numeric(numeric_df[col], errors="coerce").dropna()
                    if series.empty:
                        continue
                    c_count = float(len(series))
                    c_sum = float(series.sum())
                    c_min = float(series.min())
                    c_max = float(series.max())
                    if col_name not in num_acc:
                        num_acc[col_name] = {
                            "count": c_count,
                            "sum": c_sum,
                            "min": c_min,
                            "max": c_max,
                        }
                    else:
                        acc = num_acc[col_name]
                        acc["count"] += c_count
                        acc["sum"] += c_sum
                        acc["min"] = min(acc["min"], c_min)
                        acc["max"] = max(acc["max"], c_max)

            if not column_names:
                raise InvalidFileFormatError("The uploaded CSV file contains no readable data.")

            numeric_stats: dict[str, dict[str, float]] = {}
            for col_name, acc in num_acc.items():
                if acc["count"] > 0:
                    numeric_stats[col_name] = {
                        "count": int(acc["count"]),
                        "sum": round(acc["sum"], 4),
                        "mean": round(acc["sum"] / acc["count"], 4),
                        "min": round(acc["min"], 4),
                        "max": round(acc["max"], 4),
                    }

            return CsvFileSummary(
                file_id=file_id,
                filename=filename,
                encoding=encoding,
                column_names=column_names,
                row_count=row_count,
                dtypes=dtypes,
                missing_values=missing_values,
                numeric_stats=numeric_stats,
                sample_rows=sample_rows,
            )
        except UnicodeDecodeError as exc:
            last_decode_error = exc
            continue
        except pd.errors.EmptyDataError as exc:
            raise InvalidFileFormatError("The uploaded CSV file is empty or contains no columns.") from exc
        except pd.errors.ParserError as exc:
            raise InvalidFileFormatError(f"Malformed CSV file: {exc}") from exc

    raise InvalidFileFormatError(
        f"Unable to decode CSV file using supported encodings ({', '.join(_ENCODINGS)}): {last_decode_error}"
    )


def read_txt_file(
    path: Path,
    *,
    file_id: str,
    filename: str,
    max_preview_chars: int = _DEFAULT_TXT_PREVIEW_CHARS,
) -> TxtFileSummary:
    """Stream a TXT file safely with encoding fallback and bounded preview length."""
    if not path.is_file():
        raise UploadedFileNotFoundError(f"TXT file for '{file_id}' is missing from storage.")
    if path.stat().st_size == 0:
        raise InvalidFileFormatError("The uploaded TXT file is empty.")

    last_decode_error: Exception | None = None
    for encoding in _ENCODINGS:
        try:
            line_count = 0
            word_count = 0
            char_count = 0
            preview_parts: list[str] = []
            preview_len = 0
            truncated = False

            with path.open("r", encoding=encoding) as handle:
                for line in handle:
                    line_count += 1
                    word_count += len(line.split())
                    char_count += len(line)
                    if preview_len < max_preview_chars:
                        remaining = max_preview_chars - preview_len
                        piece = line[:remaining]
                        preview_parts.append(piece)
                        preview_len += len(piece)
                        if len(line) > remaining:
                            truncated = True
                    else:
                        truncated = True

            if char_count == 0 or word_count == 0:
                raise InvalidFileFormatError("The uploaded TXT file is empty or contains only whitespace.")

            return TxtFileSummary(
                file_id=file_id,
                filename=filename,
                encoding=encoding,
                line_count=line_count,
                word_count=word_count,
                char_count=char_count,
                truncated=truncated,
                preview_text="".join(preview_parts).strip(),
            )
        except UnicodeDecodeError as exc:
            last_decode_error = exc
            continue

    raise InvalidFileFormatError(
        f"Unable to decode TXT file using supported encodings ({', '.join(_ENCODINGS)}): {last_decode_error}"
    )


def extract_matching_txt_lines(path: Path, query: str, *, encoding: str, max_chars: int = 2000) -> str:
    """Find a bounded snippet of lines matching query keywords for large TXT files."""
    keywords = [word.lower() for word in query.split() if len(word) >= 3]
    if not keywords or not path.is_file():
        return ""
    matches: list[str] = []
    total = 0
    try:
        with path.open("r", encoding=encoding, errors="replace") as handle:
            for line_num, line in enumerate(handle, start=1):
                lower_line = line.lower()
                if any(kw in lower_line for kw in keywords):
                    entry = f"L{line_num}: {line.strip()}"
                    if total + len(entry) > max_chars:
                        break
                    matches.append(entry)
                    total += len(entry) + 1
    except OSError:
        return ""
    return "\n".join(matches)


class FileReader:
    """Reads uploaded CSV and TXT files strictly by validated `file_id`."""

    def __init__(
        self,
        store: UploadedFileStore | None = None,
        *,
        upload_dir: Path | None = None,
    ) -> None:
        self.store = store or UploadedFileStore()
        self.upload_dir = upload_dir

    def _resolved_upload_dir(self) -> Path:
        return self.upload_dir if self.upload_dir is not None else get_settings().upload_path

    def resolve_record_path(self, file_id: str) -> tuple[UploadedFileRecord, Path]:
        """Look up `file_id` and safely validate its path inside `uploads/`."""
        record = self.store.get(file_id)
        try:
            safe_path = resolve_safe_file_path(self._resolved_upload_dir(), record.stored_filename)
        except ValueError as exc:
            raise InvalidFileFormatError(f"Unsafe file path for '{file_id}': {exc}") from exc
        except FileNotFoundError as exc:
            raise UploadedFileNotFoundError(
                f"Stored file for ID '{file_id}' could not be found."
            ) from exc
        return record, safe_path

    def read_file(self, file_id: str) -> UploadedFileSummary:
        """Read and summarize a single uploaded file identified by `file_id`."""
        record, safe_path = self.resolve_record_path(file_id)
        if record.file_type == "csv":
            return read_csv_file(safe_path, file_id=record.file_id, filename=record.original_filename)
        if record.file_type == "txt":
            return read_txt_file(safe_path, file_id=record.file_id, filename=record.original_filename)
        raise InvalidFileFormatError(f"Unsupported file type '{record.file_type}'.")

    def register_uploaded_file(
        self,
        *,
        file_id: str,
        original_filename: str,
        stored_filename: str,
        file_type: str,
        content_type: str,
        size_bytes: int,
        metadata: dict[str, Any],
    ) -> UploadedFileRecord:
        record = UploadedFileRecord(
            file_id=file_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_type=file_type,
            content_type=content_type,
            size_bytes=size_bytes,
            uploaded_at=datetime.now(timezone.utc).isoformat(),
            metadata=metadata,
        )
        self.store.add(record)
        return record
