"""Shared file-storage utilities, filename sanitization, and path validation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

_UNSAFE_CHARS_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class OfficeGenerationError(Exception):
    """Raised when generating a PowerPoint, Word, or Excel file fails."""


class GeneratedFileResult(BaseModel):
    """Standardized metadata returned by all Office document generators."""

    success: bool = True
    filename: str
    file_type: str
    file_path: str
    download_url: str
    summary: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def sanitize_filename_stem(raw_name: str, *, default: str = "document", max_length: int = 50) -> str:
    """Sanitize arbitrary text into a safe, portable filename stem."""
    cleaned = raw_name.strip().lower().replace(" ", "_")
    cleaned = _UNSAFE_CHARS_RE.sub("_", cleaned)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("_-")
    if not cleaned:
        cleaned = default
    cleaned = cleaned[:max_length].rstrip("_-") or default
    if cleaned.upper() in _WINDOWS_RESERVED:
        cleaned = f"{cleaned}_file"
    return cleaned


def build_unique_output_path(output_dir: Path, stem: str, extension: str) -> Path:
    """Build a unique, non-overwriting output file path inside `output_dir`."""
    ext = extension.lstrip(".").lower()
    if not ext or not ext.isalnum():
        raise ValueError(f"Invalid file extension: {extension!r}")

    safe_stem = sanitize_filename_stem(stem)
    resolved_dir = output_dir.resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    for _ in range(10):
        unique_id = uuid4().hex[:8]
        candidate = (resolved_dir / f"{safe_stem}_{timestamp}_{unique_id}.{ext}").resolve()
        if candidate.parent != resolved_dir:
            raise ValueError("Generated file path escaped the configured output directory.")
        if not candidate.exists():
            return candidate

    raise RuntimeError("Could not allocate a unique filename for generated output.")


def resolve_safe_file_path(base_dir: Path, filename: str) -> Path:
    """Safely resolve a requested download filename strictly inside `base_dir`.

    Raises `ValueError` for invalid/traversal filenames and `FileNotFoundError`
    when the target file does not exist or is hidden (e.g., `.gitkeep`).
    """
    if not filename or "\x00" in filename:
        raise ValueError("Invalid filename.")
    if "/" in filename or "\\" in filename or ".." in filename or ":" in filename:
        raise ValueError("Directory traversal is not allowed.")
    if filename.startswith("."):
        raise FileNotFoundError(f"File '{filename}' not found.")

    resolved_base = base_dir.resolve()
    raw_candidate = resolved_base / filename
    if raw_candidate.is_symlink():
        raise ValueError("Symbolic links are not allowed.")
    candidate = raw_candidate.resolve()

    if candidate.parent != resolved_base:
        raise ValueError("Access outside the generated files directory is not allowed.")
    if not candidate.is_file():
        raise FileNotFoundError(f"File '{filename}' not found.")
    return candidate
