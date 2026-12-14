from __future__ import annotations

import hashlib
from typing import Any

from ingestion.parser import ParsedArticle


def chunk_article(
    article: ParsedArticle,
    *,
    image_descriptions: dict[str, dict[str, Any]] | None = None,
    max_chars: int = 1200,
    overlap_chars: int = 180,
) -> list[dict[str, Any]]:
    """
    Section-aware document chunker:
    - Splits on heading boundaries first so troubleshooting, configuration, and refund steps stay intact.
    - Keeps paragraphs/tables intact where possible and adds bounded overlap for long sections.
    - Emits dedicated searchable image chunks linked to their parent article and section heading.
    """
    chunks: list[dict[str, Any]] = []
    image_descriptions = image_descriptions or {}

    def make_chunk_id(suffix: str) -> str:
        digest = hashlib.sha1(f"{article.article_id}:{suffix}".encode("utf-8")).hexdigest()[:12]
        return f"{article.article_id}-c-{digest}"

    for s_idx, section in enumerate(article.sections):
        body = section.content.strip()
        if not body:
            continue

        header_prefix = (
            f"Article: {article.title}\n"
            f"Path: {article.category} > {article.folder}\n"
            f"Section: {section.heading}\n\n"
        )

        if len(body) <= max_chars:
            chunks.append(
                {
                    "id": make_chunk_id(f"s{s_idx}-0"),
                    "source_type": "article",
                    "title": article.title,
                    "section_heading": section.heading,
                    "url": article.url,
                    "content": header_prefix + body,
                    "image_urls": section.image_urls,
                }
            )
            continue

        # Split long section by paragraphs first, then window with controlled overlap
        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        buffer = ""
        part_idx = 0
        for para in paragraphs:
            candidate = f"{buffer}\n\n{para}".strip() if buffer else para
            if len(candidate) <= max_chars:
                buffer = candidate
                continue

            if buffer:
                chunks.append(
                    {
                        "id": make_chunk_id(f"s{s_idx}-{part_idx}"),
                        "source_type": "article",
                        "title": article.title,
                        "section_heading": section.heading,
                        "url": article.url,
                        "content": header_prefix + buffer,
                        "image_urls": section.image_urls,
                    }
                )
                part_idx += 1
                tail = buffer[-overlap_chars:] if overlap_chars > 0 else ""
                buffer = f"{tail}\n\n{para}".strip() if tail else para
            else:
                # Single paragraph exceeds max_chars; slice with overlap
                start = 0
                while start < len(para):
                    piece = para[start : start + max_chars]
                    chunks.append(
                        {
                            "id": make_chunk_id(f"s{s_idx}-{part_idx}"),
                            "source_type": "article",
                            "title": article.title,
                            "section_heading": section.heading,
                            "url": article.url,
                            "content": header_prefix + piece,
                            "image_urls": section.image_urls,
                        }
                    )
                    part_idx += 1
                    step = max(1, max_chars - overlap_chars)
                    start += step
                buffer = ""

        if buffer:
            chunks.append(
                {
                    "id": make_chunk_id(f"s{s_idx}-{part_idx}"),
                    "source_type": "article",
                    "title": article.title,
                    "section_heading": section.heading,
                    "url": article.url,
                    "content": header_prefix + buffer,
                    "image_urls": section.image_urls,
                }
            )

    # Create searchable multimodal chunks for analyzed screenshots
    for i_idx, img in enumerate(article.images):
        desc_data = image_descriptions.get(img.url)
        if not desc_data:
            continue
        desc = str(desc_data.get("vision_description") or "").strip()
        if not desc:
            continue
        labels = desc_data.get("ui_labels") or []
        uncertainty = str(desc_data.get("uncertainty_notes") or "").strip()
        label_line = f"Visible UI Labels/Settings: {', '.join(labels)}\n" if labels else ""
        uncertainty_line = f"Clarity Notes: {uncertainty}\n" if uncertainty else ""
        content = (
            f"Article Screenshot: {article.title}\n"
            f"Section: {img.section_heading}\n"
            f"Image URL: {img.url}\n"
            f"{label_line}"
            f"Screenshot Description: {desc}\n"
            f"{uncertainty_line}"
            f"Surrounding Context: {img.surrounding_text[:300]}"
        )
        chunks.append(
            {
                "id": make_chunk_id(f"img-{i_idx}"),
                "source_type": "image",
                "title": article.title,
                "section_heading": f"{img.section_heading} (Screenshot)",
                "url": article.url,
                "content": content,
                "image_urls": [img.url],
            }
        )

    return chunks
