"""FastAPI endpoint for downloading generated files safely (Phase 5)."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from app.config import get_settings
from app.tools.file_storage import resolve_safe_file_path

router = APIRouter(prefix="/files", tags=["Files"])

_MEDIA_TYPES: dict[str, str] = {
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".csv": "text/csv; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


@router.get(
    "/{filename}",
    response_class=FileResponse,
    response_model=None,
    responses={
        400: {"description": "Invalid filename or directory traversal attempt."},
        404: {"description": "Requested file does not exist."},
    },
)
async def download_generated_file(filename: str) -> FileResponse | JSONResponse:
    """Download a file stored inside the configured `generated_files/` directory."""
    settings = get_settings()
    try:
        safe_path = resolve_safe_file_path(settings.generated_files_path, filename)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "invalid_filename", "detail": str(exc)},
        )
    except FileNotFoundError as exc:
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": "file_not_found", "detail": str(exc)},
        )

    media_type = _MEDIA_TYPES.get(safe_path.suffix.lower())
    if media_type is None:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "disallowed_file_type",
                "detail": f"Downloading files with extension '{safe_path.suffix or 'none'}' is not allowed.",
            },
        )
    return FileResponse(
        path=safe_path,
        filename=safe_path.name,
        media_type=media_type,
    )
