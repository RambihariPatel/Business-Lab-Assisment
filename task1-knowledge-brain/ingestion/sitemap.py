from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: str | None = None


@dataclass
class SitemapDiff:
    new_entries: list[SitemapEntry]
    changed_entries: list[SitemapEntry]
    unchanged_entries: list[SitemapEntry]
    removed_urls: list[str]
    retry_entries: list[SitemapEntry]


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_sitemap_xml(
    xml_text: str,
    *,
    allowed_prefix: str | None = None,
) -> tuple[list[SitemapEntry], list[str]]:
    """
    Parse sitemap XML.
    Returns (article_entries, child_sitemap_urls) so nested sitemapindex files are handled cleanly.
    """
    root = ET.fromstring(xml_text)
    root_name = _strip_ns(root.tag)

    entries: list[SitemapEntry] = []
    child_sitemaps: list[str] = []
    seen_urls: set[str] = set()

    if root_name == "sitemapindex":
        for elem in root:
            if _strip_ns(elem.tag) != "sitemap":
                continue
            loc = None
            for child in elem:
                if _strip_ns(child.tag) == "loc" and child.text:
                    loc = child.text.strip()
            if loc and loc not in seen_urls:
                seen_urls.add(loc)
                child_sitemaps.append(loc)
        return entries, child_sitemaps

    for elem in root:
        if _strip_ns(elem.tag) != "url":
            continue
        loc: str | None = None
        lastmod: str | None = None
        for child in elem:
            name = _strip_ns(child.tag)
            if name == "loc" and child.text:
                loc = child.text.strip()
            elif name == "lastmod" and child.text:
                lastmod = child.text.strip()
        if not loc:
            continue
        parsed = urlparse(loc)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        if allowed_prefix and not loc.startswith(allowed_prefix):
            continue
        if loc in seen_urls:
            continue
        seen_urls.add(loc)
        entries.append(SitemapEntry(url=loc, lastmod=lastmod))

    return entries, child_sitemaps


async def fetch_sitemap_entries(
    sitemap_url: str,
    *,
    allowed_prefix: str | None = None,
    timeout_seconds: float = 20.0,
) -> list[SitemapEntry]:
    """Download sitemap (recursively resolving sitemapindex if present) and deduplicate URLs."""
    headers = {"User-Agent": "AITechConsultant-KnowledgeBrain/1.0 (+polite-crawler)"}
    all_entries: list[SitemapEntry] = []
    seen: set[str] = set()

    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True, headers=headers) as client:
        queue = [sitemap_url]
        visited_sitemaps: set[str] = set()
        while queue:
            current = queue.pop(0)
            if current in visited_sitemaps:
                continue
            visited_sitemaps.add(current)
            resp = await client.get(current)
            resp.raise_for_status()
            entries, child_sitemaps = parse_sitemap_xml(resp.text, allowed_prefix=allowed_prefix)
            for child in child_sitemaps:
                if child not in visited_sitemaps:
                    queue.append(child)
            for entry in entries:
                if entry.url not in seen:
                    seen.add(entry.url)
                    all_entries.append(entry)

    return all_entries


def diff_sitemap_against_manifest(
    entries: list[SitemapEntry],
    manifest: dict[str, dict[str, object]],
    *,
    detect_removals: bool = True,
) -> SitemapDiff:
    """Classify sitemap URLs into new, changed, unchanged, retryable-failed, and removed."""
    new_entries: list[SitemapEntry] = []
    changed_entries: list[SitemapEntry] = []
    unchanged_entries: list[SitemapEntry] = []
    retry_entries: list[SitemapEntry] = []

    live_urls = {e.url for e in entries}

    for entry in entries:
        existing = manifest.get(entry.url)
        if existing is None or existing.get("status") == "removed":
            new_entries.append(entry)
            continue
        status = existing.get("status")
        if status in {"pending", "failed"}:
            retry_entries.append(entry)
            continue
        prev_lastmod = existing.get("lastmod")
        if entry.lastmod and prev_lastmod and entry.lastmod != prev_lastmod:
            changed_entries.append(entry)
        else:
            unchanged_entries.append(entry)

    removed_urls: list[str] = []
    if detect_removals:
        for url, record in manifest.items():
            if url not in live_urls and record.get("status") != "removed":
                removed_urls.append(url)

    return SitemapDiff(
        new_entries=new_entries,
        changed_entries=changed_entries,
        unchanged_entries=unchanged_entries,
        removed_urls=removed_urls,
        retry_entries=retry_entries,
    )
