from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag


@dataclass
class ExtractedImage:
    url: str
    alt_text: str
    surrounding_text: str
    section_heading: str


@dataclass
class ParsedSection:
    heading: str
    content: str
    image_urls: list[str] = field(default_factory=list)


@dataclass
class ParsedArticle:
    article_id: str
    url: str
    title: str
    category: str
    folder: str
    raw_text: str
    content_hash: str
    sections: list[ParsedSection]
    images: list[ExtractedImage]


_NOISE_SELECTORS = [
    "script",
    "style",
    "noscript",
    "nav",
    "footer",
    "header",
    "iframe",
    ".related-articles",
    ".article-votes",
    ".help-widget",
    ".sidebar",
    ".breadcrumb",
    ".breadcrumbs",
]


def _clean_whitespace(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_article_id(url: str) -> str:
    match = re.search(r"/articles/(\d+)", url)
    if match:
        return f"bd-{match.group(1)}"
    return f"art-{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}"


def _extract_breadcrumbs(soup: BeautifulSoup) -> tuple[str, str]:
    """Extract Freshdesk/Brilliant Directories category & folder hierarchy."""
    crumbs: list[str] = []
    for selector in (".breadcrumb a", ".breadcrumbs a", "ol.breadcrumb li a", "nav[aria-label='breadcrumb'] a"):
        links = soup.select(selector)
        if links:
            crumbs = [a.get_text(" ", strip=True) for a in links if a.get_text(strip=True)]
            break
    # Drop generic root crumbs like "Home" or "Solution home"
    filtered = [
        c for c in crumbs if c.lower() not in {"home", "solution home", "solutions", "support", "knowledge base"}
    ]
    category = filtered[0] if len(filtered) >= 1 else "General"
    folder = filtered[1] if len(filtered) >= 2 else "Articles"
    return category, folder


def _format_table(table: Tag) -> str:
    """Keep table headers attached to rows so tabular docs remain clear when chunked."""
    rows = table.find_all("tr")
    if not rows:
        return ""
    headers = [th.get_text(" ", strip=True) for th in rows[0].find_all(["th", "td"])]
    lines: list[str] = []
    if headers:
        lines.append(" | ".join(headers))
        lines.append(" | ".join(["---"] * len(headers)))
    for row in rows[1:]:
        cells = [td.get_text(" ", strip=True) for td in row.find_all(["td", "th"])]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _is_relevant_image(url: str, alt: str) -> bool:
    lower = url.lower()
    if any(skip in lower for skip in ("avatar", "gravatar", "emoji", "icon-16", "pixel", "tracking", "data:image/svg")):
        return False
    if lower.startswith("data:"):
        return False
    if alt.lower() in {"logo", "icon", "spacer"}:
        return False
    return True


def parse_article_html(url: str, html: str) -> ParsedArticle:
    """Parse a help center HTML page into normalized sections, metadata, and contextualized images."""
    soup = BeautifulSoup(html, "html.parser")
    category, folder = _extract_breadcrumbs(soup)

    title_el = (
        soup.select_one("h1.heading")
        or soup.select_one("article h1")
        or soup.select_one("h1")
        or soup.find("title")
    )
    title = _clean_whitespace(title_el.get_text(" ", strip=True)) if title_el else url
    title = re.sub(r"\s*[:|\-]\s*Brilliant Directories.*$", "", title, flags=re.IGNORECASE).strip() or title

    # Select main article body (Freshdesk uses .article-body / #article-body / article)
    body = (
        soup.select_one(".article-body")
        or soup.select_one("#article-body")
        or soup.select_one("[itemprop='articleBody']")
        or soup.select_one("article")
        or soup.select_one("main")
        or soup.body
        or soup
    )

    # Remove navigation, scripts, vote widgets, etc. from a copy of body
    for selector in _NOISE_SELECTORS:
        for node in body.select(selector):
            node.decompose()

    sections: list[ParsedSection] = []
    images: list[ExtractedImage] = []
    seen_img_urls: set[str] = set()

    current_heading = title
    current_blocks: list[str] = []
    current_img_urls: list[str] = []

    def flush_section() -> None:
        nonlocal current_blocks, current_img_urls
        text = _clean_whitespace("\n\n".join(b for b in current_blocks if b.strip()))
        if text or current_img_urls:
            sections.append(
                ParsedSection(
                    heading=current_heading,
                    content=text,
                    image_urls=list(current_img_urls),
                )
            )
        current_blocks = []
        current_img_urls = []

    elements = body.find_all(["h1", "h2", "h3", "h4", "p", "ul", "ol", "table", "pre", "blockquote", "img"])
    for el in elements:
        if el.name in {"h1", "h2", "h3", "h4"}:
            heading_text = _clean_whitespace(el.get_text(" ", strip=True))
            if heading_text and heading_text != title:
                flush_section()
                current_heading = heading_text
        elif el.name == "table":
            table_md = _format_table(el)
            if table_md:
                current_blocks.append(table_md)
        elif el.name in {"ul", "ol"}:
            # Skip nested lists already captured by parent list
            if el.find_parent(["ul", "ol"]):
                continue
            items = []
            for idx, li in enumerate(el.find_all("li", recursive=False), start=1):
                item_text = _clean_whitespace(li.get_text(" ", strip=True))
                if item_text:
                    prefix = f"{idx}." if el.name == "ol" else "-"
                    items.append(f"{prefix} {item_text}")
            if items:
                current_blocks.append("\n".join(items))
        elif el.name == "img":
            src = (el.get("src") or el.get("data-src") or "").strip()
            if not src:
                continue
            abs_url = urljoin(url, src)
            alt = _clean_whitespace(str(el.get("alt") or ""))
            if not _is_relevant_image(abs_url, alt) or abs_url in seen_img_urls:
                continue
            seen_img_urls.add(abs_url)
            surrounding = "\n".join(current_blocks[-2:])[-500:]
            images.append(
                ExtractedImage(
                    url=abs_url,
                    alt_text=alt,
                    surrounding_text=surrounding,
                    section_heading=current_heading,
                )
            )
            current_img_urls.append(abs_url)
        else:
            # Skip paragraphs inside lists or tables to avoid duplicating text
            if el.find_parent(["li", "table"]):
                continue
            text = _clean_whitespace(el.get_text(" ", strip=True))
            if text and text != title:
                current_blocks.append(text)

    flush_section()

    # Fallback if article uses plain divs without semantic tags
    if not sections:
        fallback_text = _clean_whitespace(body.get_text("\n", strip=True))
        if fallback_text:
            sections.append(ParsedSection(heading=title, content=fallback_text, image_urls=[]))

    raw_text = _clean_whitespace(
        f"# {title}\nCategory: {category} > {folder}\n\n"
        + "\n\n".join(f"## {s.heading}\n{s.content}" for s in sections if s.content)
    )
    content_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    return ParsedArticle(
        article_id=_extract_article_id(url),
        url=url,
        title=title,
        category=category,
        folder=folder,
        raw_text=raw_text,
        content_hash=content_hash,
        sections=sections,
        images=images,
    )
