"""Professional Excel (.xlsx) generator powered by the shared LLM client."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.tool_router import extract_json_object
from app.config import get_settings
from app.llm import HuggingFaceModelClient, LLMError
from app.tools.file_storage import (
    GeneratedFileResult,
    OfficeGenerationError,
    build_unique_output_path,
)

logger = logging.getLogger(__name__)

_FONT_FAMILY = "Calibri"
_HEADER_FILL = PatternFill(start_color="1B2A4A", end_color="1B2A4A", fill_type="solid")
_ZEBRA_FILL = PatternFill(start_color="F4F6F9", end_color="F4F6F9", fill_type="solid")
_SUMMARY_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_THIN_SIDE = Side(style="thin", color="CBD5E1")
_MEDIUM_TOP_SIDE = Side(style="medium", color="1B2A4A")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_SUMMARY_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_MEDIUM_TOP_SIDE, bottom=_THIN_SIDE)

_INVALID_SHEET_CHARS_RE = re.compile(r"[\[\]\*\?:/\\]+")

_FORMAT_ALIASES: dict[str, str] = {
    "currency": "$#,##0.00",
    "usd": "$#,##0.00",
    "money": "$#,##0.00",
    "number": "#,##0.00",
    "decimal": "#,##0.00",
    "integer": "#,##0",
    "int": "#,##0",
    "percent": "0.0%",
    "percentage": "0.0%",
    "date": "yyyy-mm-dd",
}

_XLSX_SYSTEM_PROMPT = """You are AgentX, a senior spreadsheet engineer.
Generate structured Excel workbook data as a SINGLE valid JSON object with NO markdown fences and NO extra prose.

CRITICAL RULES:
1. All calculated columns and totals MUST use REAL Excel formulas starting with `=` (NEVER write precomputed numbers as plain text in formula columns).
2. In `row_formulas`, use `{row}` as the row number placeholder (data rows start at Excel row 2, header is row 1). Example: `"=C{row}*12"`.
3. In `summary_rows`, write exact Excel formulas referencing the data rows (e.g., `"=SUM(C2:C6)"`, `"=AVERAGE(C2:C6)"`).
4. Include at least one working Excel formula in every workbook.
5. Put raw numeric values as JSON numbers (not formatted strings like "$5,000").
6. When sample data is requested, provide realistic, meaningful rows.

Required JSON schema:
{
  "workbook_title": "<title used for filename>",
  "sheets": [
    {
      "name": "<worksheet name>",
      "headers": ["Employee Name", "Department", "Monthly Salary", "Annual Salary"],
      "rows": [
        ["Alice Johnson", "Engineering", 7500, null],
        ["Bob Smith", "Finance", 6200, null]
      ],
      "column_formats": {
        "Monthly Salary": "currency",
        "Annual Salary": "currency"
      },
      "row_formulas": [
        {
          "column_header": "Annual Salary",
          "formula_template": "=C{row}*12"
        }
      ],
      "summary_rows": [
        {
          "label": "Total",
          "formulas": {
            "Monthly Salary": "=SUM(C2:C3)",
            "Annual Salary": "=SUM(D2:D3)"
          }
        }
      ],
      "freeze_header": true,
      "add_filter": true
    }
  ]
}"""

_JSON_REPAIR_PROMPT = """Your previous Excel workbook JSON was invalid.
Error: {error}

Previous output:
{raw_output}

Return ONLY a corrected valid JSON object matching the required schema with real Excel formulas starting with '='."""


class RowFormula(BaseModel):
    """Per-row Excel formula template targeting a column by header name."""

    column_header: str = Field(..., min_length=1)
    formula_template: str = Field(..., min_length=2)

    @field_validator("formula_template")
    @classmethod
    def must_be_excel_formula(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped.startswith("="):
            raise ValueError("Excel formula_template must start with '='.")
        return stripped


class SummaryRow(BaseModel):
    """Summary/totals row placed below the data table with real Excel formulas."""

    label: str = Field(..., min_length=1)
    formulas: dict[str, str] = Field(..., min_length=1)

    @field_validator("formulas")
    @classmethod
    def formulas_must_start_with_equals(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for header, formula in value.items():
            f_str = str(formula).strip()
            if not f_str.startswith("="):
                raise ValueError(f"Summary formula for '{header}' must start with '='.")
            cleaned[header] = f_str
        return cleaned


class ExcelSheetPlan(BaseModel):
    """Structured plan for a single Excel worksheet."""

    name: str = Field(..., min_length=1)
    headers: list[str] = Field(..., min_length=1)
    rows: list[list[Any]] = Field(default_factory=list)
    column_formats: dict[str, str] = Field(default_factory=dict)
    row_formulas: list[RowFormula] = Field(default_factory=list)
    summary_rows: list[SummaryRow] = Field(default_factory=list)
    freeze_header: bool = True
    add_filter: bool = True

    @field_validator("headers")
    @classmethod
    def clean_headers(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        if not cleaned:
            raise ValueError("Worksheet headers must not be empty.")
        return cleaned


class ExcelWorkbookPlan(BaseModel):
    """Complete structured plan used to render an `.xlsx` workbook."""

    workbook_title: str = Field(..., min_length=1)
    sheets: list[ExcelSheetPlan] = Field(..., min_length=1)

    @field_validator("workbook_title")
    @classmethod
    def title_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Workbook title must not be blank.")
        return stripped


def _sanitize_sheet_name(raw_name: str, existing: set[str]) -> str:
    cleaned = _INVALID_SHEET_CHARS_RE.sub("_", raw_name).strip().strip("'") or "Sheet"
    cleaned = cleaned[:31]
    candidate = cleaned
    counter = 2
    while candidate.lower() in existing:
        suffix = f"_{counter}"
        candidate = f"{cleaned[: 31 - len(suffix)]}{suffix}"
        counter += 1
    existing.add(candidate.lower())
    return candidate


def _resolve_number_format(fmt: str | None) -> str | None:
    if not fmt:
        return None
    stripped = fmt.strip()
    if not stripped:
        return None
    return _FORMAT_ALIASES.get(stripped.lower(), stripped)


def _auto_fit_columns(ws, col_count: int) -> None:
    for col_idx in range(1, col_count + 1):
        letter = get_column_letter(col_idx)
        max_len = 10
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            text = str(val)
            # Formulas can be wider than their rendered result; keep reasonable width.
            display_len = 14 if text.startswith("=") else len(text)
            max_len = max(max_len, display_len)
        ws.column_dimensions[letter].width = min(max_len + 4, 42)


def build_excel_workbook_file(plan: ExcelWorkbookPlan, output_path: Path) -> tuple[Path, int]:
    """Render a validated `ExcelWorkbookPlan` to disk using `openpyxl`.

    Returns `(saved_path, total_formula_count)`.
    """
    wb = Workbook()
    # Remove default blank sheet; we add styled sheets explicitly.
    default_ws = wb.active
    wb.remove(default_ws)

    used_names: set[str] = set()
    total_formulas = 0

    for sheet_plan in plan.sheets:
        sheet_name = _sanitize_sheet_name(sheet_plan.name, used_names)
        ws = wb.create_sheet(title=sheet_name)

        headers = sheet_plan.headers
        col_count = len(headers)
        header_to_col = {h.strip().lower(): idx for idx, h in enumerate(headers, start=1)}

        # Write styled header row (row 1).
        for col_idx, header_text in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=col_idx, value=header_text)
            cell.font = Font(name=_FONT_FAMILY, size=11, bold=True, color="FFFFFF")
            cell.fill = _HEADER_FILL
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = _CELL_BORDER
        ws.row_dimensions[1].height = 24

        # Map column number formats.
        col_formats: dict[int, str] = {}
        for header_key, fmt_value in sheet_plan.column_formats.items():
            resolved = _resolve_number_format(fmt_value)
            col_idx = header_to_col.get(header_key.strip().lower())
            if resolved and col_idx is not None:
                col_formats[col_idx] = resolved

        # Map row formula templates by column index.
        row_formula_map: dict[int, str] = {}
        for rf in sheet_plan.row_formulas:
            col_idx = header_to_col.get(rf.column_header.strip().lower())
            if col_idx is not None:
                row_formula_map[col_idx] = rf.formula_template

        # Write data rows (starting at row 2).
        for data_idx, row_values in enumerate(sheet_plan.rows):
            excel_row = data_idx + 2
            use_zebra = data_idx % 2 == 1
            for col_idx in range(1, col_count + 1):
                raw_value = row_values[col_idx - 1] if (col_idx - 1) < len(row_values) else None
                if col_idx in row_formula_map:
                    value: Any = row_formula_map[col_idx].format(row=excel_row)
                    total_formulas += 1
                else:
                    value = raw_value
                    if isinstance(value, str) and value.strip().startswith("="):
                        total_formulas += 1

                cell = ws.cell(row=excel_row, column=col_idx, value=value)
                cell.font = Font(name=_FONT_FAMILY, size=10.5, color="243447")
                cell.border = _CELL_BORDER
                if use_zebra:
                    cell.fill = _ZEBRA_FILL
                if col_idx in col_formats:
                    cell.number_format = col_formats[col_idx]
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")

        last_data_row = 1 + len(sheet_plan.rows)

        # Write summary rows with real Excel formulas below data rows.
        current_row = last_data_row + 1
        for summary in sheet_plan.summary_rows:
            label_cell = ws.cell(row=current_row, column=1, value=summary.label)
            label_cell.font = Font(name=_FONT_FAMILY, size=10.5, bold=True, color="1B2A4A")
            label_cell.fill = _SUMMARY_FILL
            label_cell.border = _SUMMARY_BORDER
            label_cell.alignment = Alignment(horizontal="left", vertical="center")

            for col_idx in range(2, col_count + 1):
                cell = ws.cell(row=current_row, column=col_idx)
                cell.font = Font(name=_FONT_FAMILY, size=10.5, bold=True, color="1B2A4A")
                cell.fill = _SUMMARY_FILL
                cell.border = _SUMMARY_BORDER
                cell.alignment = Alignment(horizontal="right", vertical="center")
                if col_idx in col_formats:
                    cell.number_format = col_formats[col_idx]

            for target_header, formula in summary.formulas.items():
                col_idx = header_to_col.get(target_header.strip().lower())
                if col_idx is not None:
                    cell = ws.cell(row=current_row, column=col_idx, value=formula)
                    cell.font = Font(name=_FONT_FAMILY, size=10.5, bold=True, color="1B2A4A")
                    cell.fill = _SUMMARY_FILL
                    cell.border = _SUMMARY_BORDER
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                    if col_idx in col_formats:
                        cell.number_format = col_formats[col_idx]
                    total_formulas += 1

            current_row += 1

        # Freeze header row.
        if sheet_plan.freeze_header:
            ws.freeze_panes = "A2"

        # Add AutoFilter strictly over header + data rows (excluding summary rows).
        if sheet_plan.add_filter and last_data_row >= 1:
            end_col_letter = get_column_letter(col_count)
            ws.auto_filter.ref = f"A1:{end_col_letter}{max(last_data_row, 1)}"

        ws.views.sheetView[0].showGridLines = True
        _auto_fit_columns(ws, col_count)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_path))
    return output_path, total_formulas


class ExcelGenerator:
    """Generates styled Excel (`.xlsx`) workbooks using the shared Phase 2 LLM client."""

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        *,
        output_dir: Path | None = None,
        max_parse_retries: int = 1,
        max_tokens: int = 2560,
    ) -> None:
        self.llm_client = llm_client
        self.output_dir = output_dir
        self.max_parse_retries = max(0, max_parse_retries)
        self.max_tokens = max_tokens

    def _resolved_output_dir(self) -> Path:
        return self.output_dir if self.output_dir is not None else get_settings().generated_files_path

    async def generate(
        self,
        description: str,
        *,
        data: list[Any] | None = None,
        instructions: str | None = None,
    ) -> GeneratedFileResult:
        """Generate a `.xlsx` workbook and save it in `generated_files/`."""
        cleaned_desc = description.strip()
        if not cleaned_desc:
            raise OfficeGenerationError("Excel workbook description must not be empty.")

        plan = await self._generate_plan(cleaned_desc, data=data, instructions=instructions)
        output_path = build_unique_output_path(
            self._resolved_output_dir(),
            plan.workbook_title or cleaned_desc,
            "xlsx",
        )
        saved_path, total_formulas = build_excel_workbook_file(plan, output_path)
        if total_formulas < 1:
            logger.warning("Generated workbook '%s' contains zero Excel formulas.", saved_path.name)

        return GeneratedFileResult(
            success=True,
            filename=saved_path.name,
            file_type="xlsx",
            file_path=str(saved_path),
            download_url=f"/files/{saved_path.name}",
            summary=(
                f"Created Excel workbook '{plan.workbook_title}' with {len(plan.sheets)} "
                f"worksheet(s) and {total_formulas} formula(s)."
            ),
            metadata={
                "workbook_title": plan.workbook_title,
                "sheets": [s.name for s in plan.sheets],
                "formula_count": total_formulas,
            },
        )

    async def _generate_plan(
        self,
        description: str,
        *,
        data: list[Any] | None = None,
        instructions: str | None = None,
    ) -> ExcelWorkbookPlan:
        prompt_lines = [f"Workbook request: {description}"]
        if data:
            prompt_lines.append(f"Provided data (JSON):\n{json.dumps(data, ensure_ascii=False)}")
        if instructions and instructions.strip():
            prompt_lines.append(f"Additional instructions: {instructions.strip()}")
        prompt_lines.append("Return the Excel workbook JSON now.")
        base_prompt = "\n".join(prompt_lines)

        last_error = ""
        last_raw = ""
        for attempt in range(self.max_parse_retries + 1):
            prompt = (
                base_prompt
                if attempt == 0
                else _JSON_REPAIR_PROMPT.format(error=last_error, raw_output=last_raw)
            )
            try:
                response = await self.llm_client.generate(
                    prompt,
                    system_prompt=_XLSX_SYSTEM_PROMPT,
                    temperature=0.2,
                    max_tokens=self.max_tokens,
                )
            except LLMError as exc:
                raise OfficeGenerationError(f"LLM error while generating Excel workbook content: {exc.message}") from exc

            last_raw = response.content
            try:
                parsed = extract_json_object(last_raw)
                return ExcelWorkbookPlan.model_validate(parsed)
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                logger.warning(
                    "Invalid XLSX JSON plan (attempt=%d/%d, error=%s)",
                    attempt + 1,
                    self.max_parse_retries + 1,
                    last_error,
                )

        raise OfficeGenerationError(
            f"Failed to generate valid Excel workbook content after {self.max_parse_retries + 1} attempt(s): {last_error}"
        )
