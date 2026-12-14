from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.database import KnowledgeDatabase
from ingestion.crawler import PoliteKnowledgeCrawler
from multimodal.vision import ScreenshotAnalyzer
from retrieval.embeddings import build_embedder


async def main() -> None:
    parser = argparse.ArgumentParser(description="Run Knowledge Brain sitemap ingestion.")
    parser.add_argument("--mode", choices=["sample", "incremental", "full"], default="sample")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-images", action="store_true")
    parser.add_argument("--max-images", type=int, default=2)
    args = parser.parse_args()

    settings = get_settings()
    db = KnowledgeDatabase(settings.db_path)
    embedder = build_embedder()
    vision = ScreenshotAnalyzer(settings)
    crawler = PoliteKnowledgeCrawler(settings, db, embedder, vision)

    outcome = await crawler.run(
        mode=args.mode,
        limit=args.limit,
        process_images=not args.no_images,
        max_images_per_article=args.max_images,
    )
    print(json.dumps(outcome.__dict__, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
