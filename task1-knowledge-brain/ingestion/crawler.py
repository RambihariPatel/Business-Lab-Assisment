from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.config import Settings
from app.database import KnowledgeDatabase
from ingestion.parser import ParsedArticle, parse_article_html
from ingestion.sitemap import SitemapEntry, diff_sitemap_against_manifest, fetch_sitemap_entries
from multimodal.vision import ScreenshotAnalyzer
from retrieval.chunker import chunk_article
from retrieval.embeddings import Embedder

logger = logging.getLogger(__name__)


@dataclass
class CrawlOutcome:
    run_id: str
    status: str
    discovered: int
    added: int
    updated: int
    unchanged: int
    removed: int
    failed: int
    images_processed: int
    notes: str = ""


class PoliteKnowledgeCrawler:
    """
    Polite, resumable, idempotent help-center crawler:
    - Respects robots.txt and enforces bounded concurrency + per-request delay.
    - Retries transient 429/5xx/network errors with exponential backoff.
    - Checkpoints every article in SQLite so an interrupted job resumes seamlessly.
    - Isolates per-page failures so one broken URL never halts ingestion.
    - Detects daily additions, updates (via lastmod or content SHA-256), and removals.
    """

    def __init__(
        self,
        settings: Settings,
        db: KnowledgeDatabase,
        embedder: Embedder,
        vision: ScreenshotAnalyzer,
    ) -> None:
        self.settings = settings
        self.db = db
        self.embedder = embedder
        self.vision = vision
        self.user_agent = "AITechConsultant-KnowledgeBrain/1.0 (+polite-crawler)"

    async def _load_robots(self, client: httpx.AsyncClient, sitemap_url: str) -> RobotFileParser:
        parsed = urlparse(sitemap_url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        rp = RobotFileParser()
        try:
            resp = await client.get(robots_url, timeout=10.0)
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
                return rp
        except Exception as exc:
            logger.warning("Could not fetch robots.txt (%s); proceeding cautiously.", exc)
        rp.parse([])
        return rp

    async def _fetch_with_retries(
        self, client: httpx.AsyncClient, url: str, max_retries: int = 3
    ) -> str:
        delay = 1.0
        last_exc: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                resp = await client.get(url, timeout=20.0)
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise httpx.HTTPStatusError(
                        f"Transient HTTP {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                return resp.text
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                # Do not retry permanent 4xx errors (except 429)
                if isinstance(exc, httpx.HTTPStatusError) and 400 <= exc.response.status_code < 500 and exc.response.status_code != 429:
                    raise
                if attempt < max_retries:
                    await asyncio.sleep(delay)
                    delay *= 2.0
        assert last_exc is not None
        raise last_exc

    async def ingest_article_html(
        self,
        *,
        url: str,
        html: str,
        lastmod: str | None = None,
        process_images: bool = True,
        max_images_per_article: int = 3,
        http_client: httpx.AsyncClient | None = None,
    ) -> tuple[ParsedArticle, int, bool]:
        """Parse, analyze images, chunk, embed, and idempotently index a single article."""
        parsed = parse_article_html(url, html)
        manifest = self.db.get_manifest()
        existing = manifest.get(url)

        # Idempotency check: skip re-chunking if content hash is unchanged and already indexed
        if (
            existing
            and existing.get("status") == "indexed"
            and existing.get("content_hash") == parsed.content_hash
        ):
            return parsed, 0, False

        # Checkpoint parsed article before image analysis so FK constraints hold and restarts resume cleanly
        self.db.upsert_article_record(
            article_id=parsed.article_id,
            url=url,
            title=parsed.title,
            category=parsed.category,
            folder=parsed.folder,
            lastmod=lastmod,
            content_hash=parsed.content_hash,
            status="fetched",
            raw_text=parsed.raw_text,
            sections=[
                {"heading": s.heading, "content": s.content, "image_urls": s.image_urls}
                for s in parsed.sections
            ],
            attempts=(int(existing["attempts"]) + 1) if existing else 1,
            last_error=None,
        )

        image_descriptions: dict[str, dict[str, object]] = {}
        images_processed = 0

        if process_images and parsed.images and max_images_per_article > 0:
            client = http_client or httpx.AsyncClient(
                follow_redirects=True, headers={"User-Agent": self.user_agent}
            )
            should_close = http_client is None
            try:
                for img in parsed.images[:max_images_per_article]:
                    v_res = await self.vision.analyze(
                        img, article_title=parsed.title, http_client=client
                    )
                    self.db.upsert_article_image(
                        article_id=parsed.article_id,
                        image_url=img.url,
                        alt_text=img.alt_text,
                        surrounding_text=img.surrounding_text,
                        vision_description=v_res.vision_description,
                        ui_labels=v_res.ui_labels,
                        uncertainty_notes=v_res.uncertainty_notes,
                        status=v_res.status,
                    )
                    if v_res.vision_description:
                        image_descriptions[img.url] = {
                            "vision_description": v_res.vision_description,
                            "ui_labels": v_res.ui_labels,
                            "uncertainty_notes": v_res.uncertainty_notes,
                        }
                    if v_res.status == "processed":
                        images_processed += 1
            finally:
                if should_close:
                    await client.aclose()

        chunks = chunk_article(parsed, image_descriptions=image_descriptions)
        embeddings = self.embedder.embed_texts([c["content"] for c in chunks]) if chunks else []

        self.db.upsert_article_record(
            article_id=parsed.article_id,
            url=url,
            title=parsed.title,
            category=parsed.category,
            folder=parsed.folder,
            lastmod=lastmod,
            content_hash=parsed.content_hash,
            status="indexed",
            raw_text=parsed.raw_text,
            sections=[
                {"heading": s.heading, "content": s.content, "image_urls": s.image_urls}
                for s in parsed.sections
            ],
            attempts=(int(existing["attempts"]) + 1) if existing else 1,
            last_error=None,
        )
        self.db.replace_chunks_for_article(parsed.article_id, chunks, embeddings)
        return parsed, images_processed, True

    async def run(
        self,
        *,
        mode: str = "incremental",
        limit: int | None = None,
        process_images: bool = True,
        max_images_per_article: int = 3,
        sitemap_url: str | None = None,
    ) -> CrawlOutcome:
        target_sitemap = sitemap_url or self.settings.knowledge_source.sitemap_url
        allowed_prefix = self.settings.knowledge_source.allowed_url_prefix
        run_id = self.db.start_ingestion_run(mode=mode, notes=f"sitemap={target_sitemap}")

        added = updated = unchanged = removed = failed = images_processed = 0
        discovered = 0

        try:
            entries = await fetch_sitemap_entries(target_sitemap, allowed_prefix=allowed_prefix)
            discovered = len(entries)
            manifest = self.db.get_manifest()

            # Only deactivate removed pages when inspecting the full sitemap (not a limited sample)
            detect_removals = mode in {"incremental", "full"} and limit is None
            diff = diff_sitemap_against_manifest(entries, manifest, detect_removals=detect_removals)

            for rem_url in diff.removed_urls:
                if self.db.deactivate_article(rem_url):
                    removed += 1

            unchanged = len(diff.unchanged_entries)
            if mode == "full":
                work_items: list[tuple[SitemapEntry, str]] = [
                    (e, "updated" if e.url in manifest else "added") for e in entries
                ]
                unchanged = 0
            else:
                work_items = (
                    [(e, "added") for e in diff.new_entries]
                    + [(e, "updated") for e in diff.changed_entries]
                    + [(e, "added") for e in diff.retry_entries]
                )

            effective_limit = limit if limit is not None else (20 if mode == "sample" else None)
            if effective_limit is not None:
                work_items = work_items[:effective_limit]

            sem = asyncio.Semaphore(max(1, self.settings.crawl_max_concurrency))
            delay = max(0.0, self.settings.crawl_delay_seconds)

            async with httpx.AsyncClient(
                follow_redirects=True, headers={"User-Agent": self.user_agent}
            ) as client:
                robots = await self._load_robots(client, target_sitemap)

                async def process_one(entry: SitemapEntry, kind: str) -> None:
                    nonlocal added, updated, unchanged, failed, images_processed
                    if not robots.can_fetch(self.user_agent, entry.url):
                        logger.info("Skipping disallowed URL per robots.txt: %s", entry.url)
                        return
                    async with sem:
                        try:
                            html = await self._fetch_with_retries(
                                client, entry.url, max_retries=self.settings.knowledge_source.max_retries
                            )
                            _, img_cnt, changed = await self.ingest_article_html(
                                url=entry.url,
                                html=html,
                                lastmod=entry.lastmod,
                                process_images=process_images,
                                max_images_per_article=max_images_per_article,
                                http_client=client,
                            )
                            images_processed += img_cnt
                            if not changed:
                                unchanged += 1
                            elif kind == "updated":
                                updated += 1
                            else:
                                added += 1
                        except Exception as exc:
                            failed += 1
                            self.db.mark_article_failed(
                                article_id=f"fail-{abs(hash(entry.url)) % 10**8}",
                                url=entry.url,
                                lastmod=entry.lastmod,
                                error=str(exc),
                            )
                        finally:
                            if delay > 0:
                                await asyncio.sleep(delay)

                await asyncio.gather(*(process_one(e, kind) for e, kind in work_items))

            self.db.finish_ingestion_run(
                run_id,
                status="completed",
                discovered=discovered,
                added=added,
                updated=updated,
                unchanged=unchanged,
                removed=removed,
                failed=failed,
                images_processed=images_processed,
                notes=f"Processed {len(work_items)} queued URLs.",
            )
            return CrawlOutcome(
                run_id=run_id,
                status="completed",
                discovered=discovered,
                added=added,
                updated=updated,
                unchanged=unchanged,
                removed=removed,
                failed=failed,
                images_processed=images_processed,
            )
        except Exception as exc:
            self.db.finish_ingestion_run(
                run_id,
                status="failed",
                discovered=discovered,
                added=added,
                updated=updated,
                unchanged=unchanged,
                removed=removed,
                failed=failed + 1,
                images_processed=images_processed,
                notes=str(exc)[:400],
            )
            raise
