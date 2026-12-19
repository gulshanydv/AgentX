"""Professional PowerPoint (.pptx) generator powered by the shared LLM client."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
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

# Consistent corporate palette
_COLOR_NAVY = RGBColor(0x1B, 0x2A, 0x4A)
_COLOR_ACCENT = RGBColor(0x2E, 0x6F, 0x95)
_COLOR_BG_LIGHT = RGBColor(0xF4, 0xF6, 0xF9)
_COLOR_TEXT_DARK = RGBColor(0x24, 0x34, 0x47)
_COLOR_TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)
_COLOR_WHITE = RGBColor(0xFF, 0xFF, 0xFF)
_COLOR_CARD = RGBColor(0xFF, 0xFF, 0xFF)
_FONT_FAMILY = "Calibri"

_PPTX_SYSTEM_PROMPT = """You are AgentX, an expert presentation designer.
Generate structured slide content as a SINGLE valid JSON object with NO markdown fences and NO extra prose.

Counting rule: `slides` must contain EXACTLY the requested number of CONTENT slides (the title slide is created separately from `title` and `subtitle`).

Required JSON schema:
{
  "title": "<concise presentation title>",
  "subtitle": "<short engaging subtitle>",
  "slides": [
    {
      "title": "<clear content slide title>",
      "bullets": ["<concise key point 1>", "<concise key point 2>", "<concise key point 3>"],
      "speaker_notes": "<optional brief speaker note>"
    }
  ]
}

Guidelines:
- Provide 3 to 5 informative, concise bullet points per content slide.
- Avoid placeholder text like 'Bullet 1' or 'TBD'.
- Keep each bullet clear and under 18 words where practical."""

_JSON_REPAIR_PROMPT = """Your previous presentation JSON was invalid.
Error: {error}

Previous output:
{raw_output}

Return ONLY a corrected valid JSON object matching the required schema with exactly {slide_count} content slides."""


class SlideContent(BaseModel):
    """Structured content for a single content slide."""

    title: str = Field(..., min_length=1)
    bullets: list[str] = Field(..., min_length=1)
    speaker_notes: str | None = None

    @field_validator("title")
    @classmethod
    def title_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Slide title must not be blank.")
        return stripped

    @field_validator("bullets")
    @classmethod
    def bullets_non_empty(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if not cleaned:
            raise ValueError("Each content slide must contain at least one non-empty bullet point.")
        return cleaned


class PresentationPlan(BaseModel):
    """Complete structured plan used to render a `.pptx` deck.

    Counting convention: `slides` holds CONTENT slides only.
    The rendered file always contains **1 title slide + len(slides) content slides**.
    """

    title: str = Field(..., min_length=1)
    subtitle: str = Field(default="")
    slides: list[SlideContent] = Field(..., min_length=1)

    @field_validator("title")
    @classmethod
    def deck_title_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Presentation title must not be blank.")
        return stripped


def _set_slide_background(slide, color: RGBColor) -> None:
    background = slide.background
    fill = background.fill
    fill.solid()
    fill.fore_color.rgb = color


def _render_title_slide(prs: Presentation, plan: PresentationPlan) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank layout
    _set_slide_background(slide, _COLOR_NAVY)

    # Left vertical accent stripe
    stripe = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.0), Inches(0.0), Inches(0.32), Inches(7.5))
    stripe.fill.solid()
    stripe.fill.fore_color.rgb = _COLOR_ACCENT
    stripe.line.fill.background()

    # Horizontal accent rule
    rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.0), Inches(4.25), Inches(2.2), Inches(0.08))
    rule.fill.solid()
    rule.fill.fore_color.rgb = _COLOR_ACCENT
    rule.line.fill.background()

    # Title text box
    title_box = slide.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(11.3), Inches(2.1))
    title_tf = title_box.text_frame
    title_tf.word_wrap = True
    p = title_tf.paragraphs[0]
    p.text = plan.title
    p.font.name = _FONT_FAMILY
    p.font.size = Pt(42)
    p.font.bold = True
    p.font.color.rgb = _COLOR_WHITE
    p.alignment = PP_ALIGN.LEFT

    # Subtitle text box
    subtitle_text = plan.subtitle.strip() or f"{len(plan.slides)} Content Slides"
    sub_box = slide.shapes.add_textbox(Inches(1.0), Inches(4.55), Inches(10.8), Inches(1.2))
    sub_tf = sub_box.text_frame
    sub_tf.word_wrap = True
    sp = sub_tf.paragraphs[0]
    sp.text = subtitle_text
    sp.font.name = _FONT_FAMILY
    sp.font.size = Pt(22)
    sp.font.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)

    # Footer brand label
    footer_box = slide.shapes.add_textbox(Inches(1.0), Inches(6.75), Inches(11.0), Inches(0.45))
    fp = footer_box.text_frame.paragraphs[0]
    fp.text = "Generated by AgentX"
    fp.font.name = _FONT_FAMILY
    fp.font.size = Pt(12)
    fp.font.color.rgb = RGBColor(0x94, 0xA3, 0xB8)


def _render_content_slide(
    prs: Presentation,
    slide_data: SlideContent,
    *,
    index: int,
    total_content_slides: int,
    deck_title: str,
) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank layout
    _set_slide_background(slide, _COLOR_BG_LIGHT)

    # Top header banner
    header = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.0), Inches(0.0), Inches(13.333), Inches(1.25))
    header.fill.solid()
    header.fill.fore_color.rgb = _COLOR_NAVY
    header.line.fill.background()

    # Accent underline below header
    underline = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.0), Inches(1.25), Inches(13.333), Inches(0.07))
    underline.fill.solid()
    underline.fill.fore_color.rgb = _COLOR_ACCENT
    underline.line.fill.background()

    # Slide title text
    title_box = slide.shapes.add_textbox(Inches(0.75), Inches(0.28), Inches(11.8), Inches(0.72))
    title_tf = title_box.text_frame
    title_tf.word_wrap = True
    tp = title_tf.paragraphs[0]
    tp.text = slide_data.title
    tp.font.name = _FONT_FAMILY
    tp.font.size = Pt(28)
    tp.font.bold = True
    tp.font.color.rgb = _COLOR_WHITE

    # Content card container for clean readability
    card = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(0.75),
        Inches(1.68),
        Inches(11.83),
        Inches(4.92),
    )
    card.fill.solid()
    card.fill.fore_color.rgb = _COLOR_CARD
    card.line.color.rgb = RGBColor(0xE2, 0xE8, 0xF0)
    card.line.width = Pt(1)
    card.adjustments[0] = 0.02

    # Bullet list text box
    body_box = slide.shapes.add_textbox(Inches(1.15), Inches(2.05), Inches(11.0), Inches(4.2))
    body_tf = body_box.text_frame
    body_tf.word_wrap = True

    bullet_font_size = Pt(18) if len(slide_data.bullets) <= 5 else Pt(15)
    for bullet_idx, bullet_text in enumerate(slide_data.bullets):
        p = body_tf.paragraphs[0] if bullet_idx == 0 else body_tf.add_paragraph()
        p.text = f"•  {bullet_text}"
        p.font.name = _FONT_FAMILY
        p.font.size = bullet_font_size
        p.font.color.rgb = _COLOR_TEXT_DARK
        p.space_after = Pt(16)
        p.line_spacing = 1.25

    # Footer bar with deck title & slide counter
    footer_left = slide.shapes.add_textbox(Inches(0.75), Inches(6.92), Inches(8.5), Inches(0.35))
    flp = footer_left.text_frame.paragraphs[0]
    flp.text = deck_title
    flp.font.name = _FONT_FAMILY
    flp.font.size = Pt(11)
    flp.font.color.rgb = _COLOR_TEXT_MUTED

    footer_right = slide.shapes.add_textbox(Inches(10.0), Inches(6.92), Inches(2.58), Inches(0.35))
    frp = footer_right.text_frame.paragraphs[0]
    frp.text = f"Slide {index} of {total_content_slides}"
    frp.alignment = PP_ALIGN.RIGHT
    frp.font.name = _FONT_FAMILY
    frp.font.size = Pt(11)
    frp.font.color.rgb = _COLOR_TEXT_MUTED

    if slide_data.speaker_notes and slide_data.speaker_notes.strip():
        slide.notes_slide.notes_text_frame.text = slide_data.speaker_notes.strip()


def build_presentation_file(plan: PresentationPlan, output_path: Path) -> Path:
    """Render a validated `PresentationPlan` to disk using `python-pptx`."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    _render_title_slide(prs, plan)
    total_content = len(plan.slides)
    for idx, slide_data in enumerate(plan.slides, start=1):
        _render_content_slide(
            prs,
            slide_data,
            index=idx,
            total_content_slides=total_content,
            deck_title=plan.title,
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_path))
    return output_path


class PowerPointGenerator:
    """Generates styled PowerPoint decks using the shared Phase 2 LLM client.

    Counting convention: `slide_count` specifies the number of **content slides**
    (excluding the title slide). Requesting `slide_count=5` generates **6 total slides**:
    1 title slide + 5 content slides.
    """

    def __init__(
        self,
        llm_client: HuggingFaceModelClient,
        *,
        output_dir: Path | None = None,
        max_parse_retries: int = 1,
        max_tokens: int = 2048,
    ) -> None:
        self.llm_client = llm_client
        self.output_dir = output_dir
        self.max_parse_retries = max(0, max_parse_retries)
        self.max_tokens = max_tokens

    def _resolved_output_dir(self) -> Path:
        return self.output_dir if self.output_dir is not None else get_settings().generated_files_path

    async def generate(
        self,
        topic: str,
        slide_count: int,
        *,
        instructions: str | None = None,
    ) -> GeneratedFileResult:
        """Generate a `.pptx` presentation and save it in `generated_files/`."""
        cleaned_topic = topic.strip()
        if not cleaned_topic:
            raise OfficeGenerationError("Presentation topic must not be empty.")
        if slide_count < 1 or slide_count > 50:
            raise OfficeGenerationError("slide_count must be between 1 and 50 content slides.")

        plan = await self._generate_plan(cleaned_topic, slide_count, instructions=instructions)
        output_path = build_unique_output_path(self._resolved_output_dir(), plan.title or cleaned_topic, "pptx")
        build_presentation_file(plan, output_path)

        total_slides = 1 + len(plan.slides)
        return GeneratedFileResult(
            success=True,
            filename=output_path.name,
            file_type="pptx",
            file_path=str(output_path),
            download_url=f"/files/{output_path.name}",
            summary=(
                f"Created PowerPoint presentation '{plan.title}' with 1 title slide and "
                f"{len(plan.slides)} content slide(s) ({total_slides} total slides)."
            ),
            metadata={
                "title": plan.title,
                "content_slides": len(plan.slides),
                "total_slides": total_slides,
                "counting_convention": "slide_count excludes the title slide (total = 1 + slide_count)",
            },
        )

    async def _generate_plan(
        self,
        topic: str,
        slide_count: int,
        *,
        instructions: str | None = None,
    ) -> PresentationPlan:
        prompt_lines = [
            f"Topic: {topic}",
            f"Required number of content slides: {slide_count} (title slide is added separately).",
        ]
        if instructions and instructions.strip():
            prompt_lines.append(f"Additional instructions: {instructions.strip()}")
        prompt_lines.append("Return the presentation JSON now.")
        base_prompt = "\n".join(prompt_lines)

        last_error = ""
        last_raw = ""
        for attempt in range(self.max_parse_retries + 1):
            prompt = (
                base_prompt
                if attempt == 0
                else _JSON_REPAIR_PROMPT.format(
                    error=last_error,
                    raw_output=last_raw,
                    slide_count=slide_count,
                )
            )
            try:
                response = await self.llm_client.generate(
                    prompt,
                    system_prompt=_PPTX_SYSTEM_PROMPT,
                    temperature=0.3,
                    max_tokens=self.max_tokens,
                )
            except LLMError as exc:
                raise OfficeGenerationError(f"LLM error while generating presentation content: {exc.message}") from exc

            last_raw = response.content
            try:
                data = extract_json_object(last_raw)
                plan = PresentationPlan.model_validate(data)
                if len(plan.slides) != slide_count:
                    raise ValueError(
                        f"Expected exactly {slide_count} content slide(s), got {len(plan.slides)}."
                    )
                return plan
            except (ValueError, ValidationError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                logger.warning(
                    "Invalid PPTX JSON plan (attempt=%d/%d, error=%s)",
                    attempt + 1,
                    self.max_parse_retries + 1,
                    last_error,
                )

        raise OfficeGenerationError(
            f"Failed to generate valid presentation content after {self.max_parse_retries + 1} attempt(s): {last_error}"
        )
