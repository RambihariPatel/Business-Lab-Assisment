from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx
import yaml

from app.config import TASK_ROOT, Settings
from ingestion.parser import ExtractedImage


@dataclass
class VisionResult:
    vision_description: str
    ui_labels: list[str]
    uncertainty_notes: str
    status: str  # processed | skipped | failed
    input_tokens: int = 0
    output_tokens: int = 0


_ALLOWED_MEDIA_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_MAX_IMAGE_BYTES = 4 * 1024 * 1024  # 4 MB cap per screenshot


def _load_vision_prompt(product_name: str) -> str:
    prompt_path = TASK_ROOT / "prompts" / "v1.yaml"
    with prompt_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return str(data["vision_system_prompt"]).format(product_name=product_name)


_VISION_TOOL = {
    "name": "record_screenshot_analysis",
    "description": "Store structured factual observations extracted from a help-center screenshot.",
    "input_schema": {
        "type": "object",
        "properties": {
            "vision_description": {
                "type": "string",
                "description": "Concise 2-4 sentence description of what the screenshot shows and what step/setting it demonstrates.",
            },
            "ui_labels": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Exact menu items, tabs, buttons, toggle labels, or field names clearly legible in the screenshot.",
            },
            "uncertainty_notes": {
                "type": "string",
                "description": "Note any cropped, blurry, or unreadable areas; empty string if fully clear.",
            },
        },
        "required": ["vision_description", "ui_labels", "uncertainty_notes"],
    },
}


class ScreenshotAnalyzer:
    """Downloads accessible article screenshots and extracts searchable UI facts via Claude Vision."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.system_prompt = _load_vision_prompt(settings.business.product_name)
        self._client = (
            anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
            if settings.anthropic_api_key
            else None
        )

    async def analyze(
        self,
        image: ExtractedImage,
        *,
        article_title: str,
        http_client: httpx.AsyncClient,
    ) -> VisionResult:
        # Fallback metadata-only record if Anthropic key is not configured
        if self._client is None:
            fallback_desc = (
                f"Screenshot in '{article_title}' ({image.section_heading}). "
                f"Alt text: '{image.alt_text or 'none'}'. Context: {image.surrounding_text[:220]}"
            )
            return VisionResult(
                vision_description=fallback_desc,
                ui_labels=[image.alt_text] if image.alt_text else [],
                uncertainty_notes="Vision model skipped (ANTHROPIC_API_KEY not set); indexed alt/context only.",
                status="skipped",
            )

        try:
            resp = await http_client.get(image.url, timeout=15.0)
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type not in _ALLOWED_MEDIA_TYPES:
                return VisionResult(
                    vision_description="",
                    ui_labels=[],
                    uncertainty_notes=f"Unsupported image media type: {content_type}",
                    status="skipped",
                )
            raw_bytes = resp.content
            if not raw_bytes or len(raw_bytes) > _MAX_IMAGE_BYTES:
                return VisionResult(
                    vision_description="",
                    ui_labels=[],
                    uncertainty_notes="Image empty or exceeds 4MB limit.",
                    status="skipped",
                )

            b64_data = base64.standard_b64encode(raw_bytes).decode("ascii")
            msg = await self._client.messages.create(
                model=self.settings.claude_vision_model,
                max_tokens=450,
                system=self.system_prompt,
                tools=[_VISION_TOOL],  # type: ignore[list-item]
                tool_choice={"type": "tool", "name": "record_screenshot_analysis"},  # type: ignore[arg-type]
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": content_type,
                                    "data": b64_data,
                                },
                            },
                            {
                                "type": "text",
                                "text": (
                                    f"Article: {article_title}\n"
                                    f"Section: {image.section_heading}\n"
                                    f"Alt text: {image.alt_text}\n"
                                    f"Surrounding article text:\n{image.surrounding_text[:500]}\n\n"
                                    "Call record_screenshot_analysis with only clearly visible UI facts."
                                ),
                            },
                        ],
                    }
                ],
            )
            payload: dict[str, Any] = {}
            for block in msg.content:
                if block.type == "tool_use" and block.name == "record_screenshot_analysis":
                    payload = dict(block.input)  # type: ignore[arg-type]
                    break
            if not payload:
                text_parts = [b.text for b in msg.content if hasattr(b, "text")]
                payload = json.loads(text_parts[0]) if text_parts else {}

            return VisionResult(
                vision_description=str(payload.get("vision_description", "")).strip(),
                ui_labels=[str(x).strip() for x in payload.get("ui_labels", []) if str(x).strip()],
                uncertainty_notes=str(payload.get("uncertainty_notes", "")).strip(),
                status="processed",
                input_tokens=int(msg.usage.input_tokens),
                output_tokens=int(msg.usage.output_tokens),
            )
        except Exception as exc:
            return VisionResult(
                vision_description="",
                ui_labels=[],
                uncertainty_notes=f"Vision extraction error: {exc}",
                status="failed",
            )
