"""Professional Word (.docx) generator powered by the shared LLM client."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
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
_NAVY_HEX = "1B2A4A"
_ZEBRA_HEX = "F4F6F9"
_BORDER_HEX = "CBD5E1"
_RGB_NAVY = RGBColor(0x1B, 0x2A, 0x4A)
_RGB_ACCENT = RGBColor(0x2E, 0x6F, 0x95)
_RGB_TEXT = RGBColor(0x24, 0x34, 0x47)
_RGB_MUTED = RGBColor(0x64, 0x74, 0x8B)
_RGB_WHITE = RGBColor(0xFF, 0xFF, 0xFF)

_DOCX_SYSTEM_PROMPT = """You are AgentX, a senior technical writer creating professional Word documents.
Generate structured document content as a SINGLE valid JSON object with NO markdown fences and NO extra prose.

Required JSON schema:
{
  "title": "<document title>",
  "subtitle": "<optional concise subtitle or null>",
  "sections": [
    {
      "heading": "<section heading>",
      "level": 1,
      "paragraphs": ["<well-written paragraph>"],
      "bullets": ["<optional bullet point>"],
      "numbered_items": ["<optional numbered step or item>"],
      "table": {
        "caption": "<optional table caption>",
        "headers": ["Column 1", "Column 2"],
        "rows": [["Row 1 Col 1", "Row 1 Col 2"]]
      }
    }
  ]
}

Guidelines:
- Include meaningful headings (`level` 1 to 3), well-structured paragraphs, and lists where appropriate.
- Include at least one structured `table` (set `table` to null on sections that do not need one) when requested or helpful for summarizing components, comparisons, milestones, or specifications.
- Never use placeholder text like 'Lorem ipsum' or 'TBD'."""

_JSON_REPAIR_PROMPT = """Your previous Word document JSON was invalid.
Error: {error}

Previous output:
{raw_output}

Return ONLY a corrected valid JSON object matching the required schema."""


class DocumentTable(BaseModel):
    """Structured table block inside a Word document section."""

    headers: list[str] = Field(..., min_length=1)
    rows: list[list[str]] = Field(..., min_length=1)
    caption: str | None = None

    @field_validator("headers")
    @classmethod
    def clean_headers(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        if not cleaned:
            raise ValueError("Table headers must not be empty.")
        return cleaned


class DocumentSection(BaseModel):
    """Single logical section of a generated Word document."""

    heading: str = Field(..., min_length=1)
    level: int = Field(default=1, ge=1, le=3)
    paragraphs: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    numbered_items: list[str] = Field(default_factory=list)
    table: DocumentTable | None = None

    @field_validator("heading")
    @classmethod
    def heading_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Section heading must not be blank.")
        return stripped


class WordDocumentPlan(BaseModel):
    """Complete structured plan used to render a `.docx` document."""

    title: str = Field(..., min_length=1)
    subtitle: str | None = None
    sections: list[DocumentSection] = Field(..., min_length=1)

    @field_validator("title")
    @classmethod
    def title_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Document title must not be blank.")
        return stripped


def _set_cell_shading(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table, color_hex: str = _BORDER_HEX) -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color_hex}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _set_cell_margins(cell, *, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, value in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _add_bottom_border(paragraph, color_hex: str = _NAVY_HEX) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:bottom w:val="single" w:sz="12" w:space="6" w:color="{color_hex}"/>'
        "</w:pBdr>"
    )
    p_pr.append(p_bdr)


def _configure_document_styles(doc: Document) -> None:
    for section in doc.sections:
        section.top_margin = Inches(0.85)
        section.bottom_margin = Inches(0.85)
        section.left_margin = Inches(0.9)
        section.right_margin = Inches(0.9)

        footer = section.footer
        fp = footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = fp.add_run("Generated by AgentX")
        run.font.name = _FONT_FAMILY
        run.font.size = Pt(9)
        run.font.color.rgb = _RGB_MUTED

    normal = doc.styles["Normal"]
    normal.font.name = _FONT_FAMILY
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = _RGB_TEXT
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15


def _render_styled_table(doc: Document, table_data: DocumentTable) -> None:
    if table_data.caption and table_data.caption.strip():
        cap = doc.add_paragraph()
        cap.paragraph_format.space_before = Pt(6)
        cap.paragraph_format.space_after = Pt(3)
        cap.paragraph_format.keep_with_next = True
        run = cap.add_run(table_data.caption.strip())
        run.font.name = _FONT_FAMILY
        run.font.size = Pt(9.5)
        run.font.italic = True
        run.font.color.rgb = _RGB_MUTED

    col_count = len(table_data.headers)
    table = doc.add_table(rows=1, cols=col_count)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = True
    _set_table_borders(table)

    # Header row
    hdr_cells = table.rows[0].cells
    for col_idx, header_text in enumerate(table_data.headers):
        cell = hdr_cells[col_idx]
        _set_cell_shading(cell, _NAVY_HEX)
        _set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(header_text)
        run.font.name = _FONT_FAMILY
        run.font.size = Pt(10)
        run.font.bold = True
        run.font.color.rgb = _RGB_WHITE

    # Body rows
    for row_idx, row_values in enumerate(table_data.rows):
        row_cells = table.add_row().cells
        for col_idx in range(col_count):
            val = str(row_values[col_idx]) if col_idx < len(row_values) else ""
            cell = row_cells[col_idx]
            if row_idx % 2 == 1:
                _set_cell_shading(cell, _ZEBRA_HEX)
            _set_cell_margins(cell)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(val)
            run.font.name = _FONT_FAMILY
            run.font.size = Pt(9.5)
            run.font.color.rgb = _RGB_TEXT

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(4)


def build_word_document_file(plan: WordDocumentPlan, output_path: Path) -> Path:
    """Render a validated `WordDocumentPlan` to disk using `python-docx`."""
    doc = Document()
    _configure_document_styles(doc)

    # Document title block
    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_before = Pt(0)
    title_p.paragraph_format.space_after = Pt(6)
    title_run = title_p.add_run(plan.title)
    title_run.font.name = _FONT_FAMILY
    title_run.font.size = Pt(24)
    title_run.font.bold = True
    title_run.font.color.rgb = _RGB_NAVY
    _add_bottom_border(title_p, _NAVY_HEX)

    if plan.subtitle and plan.subtitle.strip():
        sub_p = doc.add_paragraph()
        sub_p.paragraph_format.space_before = Pt(4)
        sub_p.paragraph_format.space_after = Pt(14)
        sub_run = sub_p.add_run(plan.subtitle.strip())
        sub_run.font.name = _FONT_FAMILY
        sub_run.font.size = Pt(12)
        sub_run.font.italic = True
        sub_run.font.color.rgb = _RGB_MUTED

    heading_sizes = {1: Pt(16), 2: Pt(13), 3: Pt(11.5)}
    heading_colors = {1: _RGB_NAVY, 2: _RGB_ACCENT, 3: _RGB_TEXT}

    for section in plan.sections:
        heading = doc.add_heading(level=section.level)
        heading.paragraph_format.space_before = Pt(14 if section.level == 1 else 10)
        heading.paragraph_format.space_after = Pt(5)
        heading.paragraph_format.keep_with_next = True
        h_run = heading.add_run(section.heading)
        h_run.font.name = _FONT_FAMILY
        h_run.font.size = heading_sizes[section.level]
        h_run.font.bold = True
        h_run.font.color.rgb = heading_colors[section.level]

        for paragraph_text in section.paragraphs:
            cleaned = paragraph_text.strip()
            if cleaned:
                p = doc.add_paragraph(cleaned)
                p.paragraph_format.space_after = Pt(6)
                p.paragraph_format.line_spacing = 1.15

        for bullet_text in section.bullets:
            cleaned = bullet_text.strip()
            if cleaned:
                bp = doc.add_paragraph(style="List Bullet")
                bp.paragraph_format.space_after = Pt(3)
                br = bp.add_run(cleaned)
                br.font.name = _FONT_FAMILY
                br.font.size = Pt(10.5)
                br.font.color.rgb = _RGB_TEXT

        for item_text in section.numbered_items:
            cleaned = item_text.strip()
            if cleaned:
                np = doc.add_paragraph(style="List Number")
                np.paragraph_format.space_after = Pt(3)
                nr = np.add_run(cleaned)
                nr.font.name = _FONT_FAMILY
                nr.font.size = Pt(10.5)
                nr.font.color.rgb = _RGB_TEXT

        if section.table is not None:
            _render_styled_table(doc, section.table)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


class WordGenerator:
    """Generates styled Word (`.docx`) documents using the shared Phase 2 LLM client."""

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
        title: str,
        content: str,
        *,
        instructions: str | None = None,
    ) -> GeneratedFileResult:
        """Generate a `.docx` document and save it in `generated_files/`."""
        cleaned_title = title.strip()
        cleaned_content = content.strip()
        if not cleaned_title:
            raise OfficeGenerationError("Document title must not be empty.")
        if not cleaned_content:
            raise OfficeGenerationError("Document content description must not be empty.")

        plan = await self._generate_plan(cleaned_title, cleaned_content, instructions=instructions)
        output_path = build_unique_output_path(self._resolved_output_dir(), plan.title or cleaned_title, "docx")
        build_word_document_file(plan, output_path)

        table_count = sum(1 for s in plan.sections if s.table is not None)
        return GeneratedFileResult(
            success=True,
            filename=output_path.name,
            file_type="docx",
            file_path=str(output_path),
            download_url=f"/files/{output_path.name}",
            summary=(
                f"Created Word document '{plan.title}' with {len(plan.sections)} section(s) "
                f"and {table_count} table(s)."
            ),
            metadata={
                "title": plan.title,
                "section_count": len(plan.sections),
                "table_count": table_count,
            },
        )

    async def _generate_plan(
        self,
        title: str,
        content: str,
        *,
        instructions: str | None = None,
    ) -> WordDocumentPlan:
        prompt_lines = [
            f"Document title: {title}",
            f"Requested content/topics: {content}",
        ]
        if instructions and instructions.strip():
            prompt_lines.append(f"Additional instructions: {instructions.strip()}")
        prompt_lines.append("Return the document JSON now.")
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
                    system_prompt=_DOCX_SYSTEM_PROMPT,
                    temperature=0.3,
                    max_tokens=self.max_tokens,
                )
            except LLMError as exc:
                raise OfficeGenerationError(f"LLM error while generating Word document content: {exc.message}") from exc

            last_raw = response.content
            try:
                data = extract_json_object(last_raw)
                return WordDocumentPlan.model_validate(data)
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                logger.warning(
                    "Invalid DOCX JSON plan (attempt=%d/%d, error=%s)",
                    attempt + 1,
                    self.max_parse_retries + 1,
                    last_error,
                )

        raise OfficeGenerationError(
            f"Failed to generate valid Word document content after {self.max_parse_retries + 1} attempt(s): {last_error}"
        )
