"""FastAPI routes for uploading, listing, and analyzing CSV and TXT files (Phase 6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.api.llm import get_llm_client
from app.config import get_settings
from app.tools.file_analyzer import FileAnalysisError, FileAnalysisResult, FileAnalyzer
from app.tools.file_reader import (
    CsvFileSummary,
    FileReadError,
    FileReader,
    InvalidFileFormatError,
    UploadedFileNotFoundError,
    UploadedFileStore,
    read_csv_file,
    read_txt_file,
)
from app.tools.file_storage import build_unique_output_path, sanitize_filename_stem

router = APIRouter(prefix="/files", tags=["Files"])

_UPLOAD_CHUNK_BYTES = 64 * 1024  # 64 KB
_ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    ".csv": {
        "text/csv",
        "application/csv",
        "application/vnd.ms-excel",
        "text/plain",
        "application/octet-stream",
    },
    ".txt": {
        "text/plain",
        "application/octet-stream",
    },
}


class UploadFileResponse(BaseModel):
    """Response returned after successfully uploading a CSV or TXT file."""

    success: bool = True
    file_id: str
    filename: str
    file_type: str
    content_type: str
    size_bytes: int
    uploaded_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class AnalyzeFileRequest(BaseModel):
    """Request payload for `POST /files/{file_id}/analyze`."""

    query: str = Field(..., min_length=1, description="Question to ask about the uploaded file.")

    @field_validator("query")
    @classmethod
    def query_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Query must not be empty or whitespace.")
        return stripped


def get_uploaded_file_store(request: Request) -> UploadedFileStore:
    store: UploadedFileStore | None = getattr(request.app.state, "uploaded_file_store", None)
    if store is None:
        store = UploadedFileStore()
        request.app.state.uploaded_file_store = store
    return store


def get_file_reader(request: Request) -> FileReader:
    reader: FileReader | None = getattr(request.app.state, "file_reader", None)
    if reader is None:
        settings = get_settings()
        reader = FileReader(store=get_uploaded_file_store(request), upload_dir=settings.upload_path)
        request.app.state.file_reader = reader
    return reader


def get_file_analyzer(request: Request) -> FileAnalyzer:
    analyzer: FileAnalyzer | None = getattr(request.app.state, "file_analyzer", None)
    if analyzer is None:
        analyzer = FileAnalyzer(
            llm_client=get_llm_client(request),
            file_reader=get_file_reader(request),
        )
        request.app.state.file_analyzer = analyzer
    return analyzer


def _error_response(status_code: int, error: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"success": False, "error": error, "detail": detail},
    )


@router.post(
    "/upload",
    response_model=UploadFileResponse,
    response_model_exclude_none=True,
)
async def upload_file(
    file: UploadFile = File(...),
    reader: FileReader = Depends(get_file_reader),
) -> UploadFileResponse | JSONResponse:
    """Upload a `.csv` or `.txt` file safely into `uploads/` and return a unique `file_id`."""
    settings = get_settings()
    raw_name = (file.filename or "").strip()
    if not raw_name:
        return _error_response(400, "invalid_filename", "Uploaded file must include a filename.")
    if "\x00" in raw_name:
        return _error_response(400, "invalid_filename", "Filename contains invalid characters.")

    # Strip any client-supplied directory components before checking extension.
    base_name = Path(raw_name.replace("\\", "/")).name
    suffix = Path(base_name).suffix.lower()
    if suffix not in _ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(_ALLOWED_EXTENSIONS))
        return _error_response(
            400,
            "unsupported_file_type",
            f"Unsupported file type '{suffix or 'none'}'. Allowed extensions: {allowed}.",
        )

    content_type = (file.content_type or "application/octet-stream").split(";")[0].strip().lower()
    if content_type not in _ALLOWED_EXTENSIONS[suffix]:
        return _error_response(
            400,
            "invalid_mime_type",
            f"MIME type '{content_type}' is not allowed for '{suffix}' uploads.",
        )

    file_type = suffix.lstrip(".")
    display_stem = sanitize_filename_stem(Path(base_name).stem, default="upload")
    safe_display_name = f"{display_stem}{suffix}"

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    upload_dir = settings.upload_path
    upload_dir.mkdir(parents=True, exist_ok=True)
    target_path = build_unique_output_path(upload_dir, display_stem, file_type)
    file_id = UploadedFileStore.generate_file_id()

    total_bytes = 0
    try:
        with target_path.open("wb") as out:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    out.close()
                    target_path.unlink(missing_ok=True)
                    return _error_response(
                        413,
                        "file_too_large",
                        f"File exceeds maximum allowed size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
                    )
                out.write(chunk)
    except OSError as exc:
        target_path.unlink(missing_ok=True)
        return _error_response(500, "upload_failed", f"Failed to save uploaded file: {exc}")
    finally:
        await file.close()

    if total_bytes == 0:
        target_path.unlink(missing_ok=True)
        return _error_response(400, "empty_file", "The uploaded file is empty.")

    # Validate file contents right away so malformed/empty files are rejected cleanly.
    try:
        if file_type == "csv":
            summary = read_csv_file(target_path, file_id=file_id, filename=safe_display_name)
            assert isinstance(summary, CsvFileSummary)
            metadata: dict[str, Any] = {
                "row_count": summary.row_count,
                "column_names": summary.column_names,
                "missing_values": summary.missing_values,
                "encoding": summary.encoding,
            }
        else:
            txt_summary = read_txt_file(target_path, file_id=file_id, filename=safe_display_name)
            metadata = {
                "line_count": txt_summary.line_count,
                "word_count": txt_summary.word_count,
                "char_count": txt_summary.char_count,
                "encoding": txt_summary.encoding,
            }
    except InvalidFileFormatError as exc:
        target_path.unlink(missing_ok=True)
        return _error_response(400, "invalid_file_content", str(exc))
    except FileReadError as exc:
        target_path.unlink(missing_ok=True)
        return _error_response(400, "file_read_error", str(exc))

    record = reader.register_uploaded_file(
        file_id=file_id,
        original_filename=safe_display_name,
        stored_filename=target_path.name,
        file_type=file_type,
        content_type=content_type,
        size_bytes=total_bytes,
        metadata=metadata,
    )
    return UploadFileResponse(
        success=True,
        file_id=record.file_id,
        filename=record.original_filename,
        file_type=record.file_type,
        content_type=record.content_type,
        size_bytes=record.size_bytes,
        uploaded_at=record.uploaded_at,
        metadata=record.metadata,
    )


@router.get("", response_model=list[UploadFileResponse])
async def list_uploaded_files(
    store: UploadedFileStore = Depends(get_uploaded_file_store),
) -> list[UploadFileResponse]:
    """List metadata for uploaded files registered in the current session."""
    return [
        UploadFileResponse(
            success=True,
            file_id=rec.file_id,
            filename=rec.original_filename,
            file_type=rec.file_type,
            content_type=rec.content_type,
            size_bytes=rec.size_bytes,
            uploaded_at=rec.uploaded_at,
            metadata=rec.metadata,
        )
        for rec in store.list_records()
    ]


@router.post(
    "/{file_id}/analyze",
    response_model=FileAnalysisResult,
    response_model_exclude_none=True,
)
async def analyze_uploaded_file(
    file_id: str,
    payload: AnalyzeFileRequest,
    analyzer: FileAnalyzer = Depends(get_file_analyzer),
) -> FileAnalysisResult | JSONResponse:
    """Analyze a specific uploaded file by `file_id` and answer `payload.query`."""
    try:
        return await analyzer.analyze(file_id, payload.query)
    except UploadedFileNotFoundError as exc:
        return _error_response(404, "file_not_found", str(exc))
    except (InvalidFileFormatError, ValueError) as exc:
        return _error_response(400, "invalid_file", str(exc))
    except FileAnalysisError as exc:
        return _error_response(502, "analysis_error", str(exc))
