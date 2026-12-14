from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import KnowledgeDatabase
from app.rag import GroundedRAGPipeline
from app.schemas import QueryRequest
from ingestion.crawler import PoliteKnowledgeCrawler
from ingestion.parser import parse_article_html
from ingestion.sitemap import SitemapEntry, diff_sitemap_against_manifest, parse_sitemap_xml
from multimodal.vision import ScreenshotAnalyzer
from retrieval.embeddings import SubwordHashEmbedder
from retrieval.store import HybridRetriever

SAMPLE_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://support.brilliantdirectories.com/support/solutions/articles/12000010001-connect-stripe</loc>
    <lastmod>2026-09-01</lastmod>
  </url>
  <url>
    <loc>https://support.brilliantdirectories.com/support/solutions/articles/12000010001-connect-stripe</loc>
    <lastmod>2026-09-01</lastmod>
  </url>
  <url>
    <loc>https://support.brilliantdirectories.com/support/solutions/articles/12000010002-upload-logo</loc>
    <lastmod>2026-09-02</lastmod>
  </url>
  <url>
    <loc>https://support.brilliantdirectories.com/support/home</loc>
  </url>
</urlset>
"""

SAMPLE_ARTICLE_HTML = """
<html>
<head><title>How to Connect Stripe - Brilliant Directories</title></head>
<body>
  <nav class="breadcrumb">
    <a href="/support/home">Home</a>
    <a href="/support/solutions/payments">Payments &amp; Billing</a>
    <a href="/support/solutions/gateways">Payment Gateways</a>
  </nav>
  <div class="article-body">
    <h1 class="heading">How to Connect Stripe Payment Gateway</h1>
    <p>Brilliant Directories supports Stripe natively for recurring memberships and digital products.</p>
    <h2>Step 1: Open Payment Settings</h2>
    <ol>
      <li>Log into your Admin Dashboard.</li>
      <li>Navigate to Finance &gt; Payment Settings.</li>
      <li>Click the Connect Stripe button.</li>
    </ol>
    <img src="https://support.brilliantdirectories.com/images/stripe-toggle.png" alt="Enable Live Mode Toggle" />
    <h2>Supported Currencies</h2>
    <table>
      <tr><th>Gateway</th><th>Recurring Billing</th><th>Refunds</th></tr>
      <tr><td>Stripe</td><td>Yes</td><td>Via Stripe Dashboard or Finance Transactions</td></tr>
    </table>
  </div>
</body>
</html>
"""


def test_sitemap_parsing_and_diff() -> None:
    entries, children = parse_sitemap_xml(
        SAMPLE_SITEMAP,
        allowed_prefix="https://support.brilliantdirectories.com/support/solutions/articles/",
    )
    assert children == []
    assert len(entries) == 2  # Deduplicated & filtered out /support/home

    manifest = {
        entries[0].url: {"lastmod": "2026-08-01", "status": "indexed"},
        "https://support.brilliantdirectories.com/support/solutions/articles/999-deleted": {
            "lastmod": "2026-01-01",
            "status": "indexed",
        },
    }
    diff = diff_sitemap_against_manifest(entries, manifest, detect_removals=True)
    assert len(diff.changed_entries) == 1
    assert len(diff.new_entries) == 1
    assert len(diff.removed_urls) == 1


def test_html_parser_extracts_sections_tables_and_images() -> None:
    url = "https://support.brilliantdirectories.com/support/solutions/articles/12000010001-connect-stripe"
    parsed = parse_article_html(url, SAMPLE_ARTICLE_HTML)
    assert parsed.article_id == "bd-12000010001"
    assert parsed.category == "Payments & Billing"
    assert parsed.folder == "Payment Gateways"
    assert len(parsed.sections) >= 3
    assert len(parsed.images) == 1
    assert "Finance > Payment Settings" in parsed.images[0].surrounding_text
    assert "Gateway | Recurring Billing | Refunds" in parsed.raw_text


@pytest.mark.asyncio
async def test_idempotent_ingestion_retrieval_deactivation_and_escalation(tmp_path: Path) -> None:
    settings = Settings(anthropic_api_key="", groq_api_key="", db_path=tmp_path / "kb_test.db")
    db = KnowledgeDatabase(settings.db_path)
    embedder = SubwordHashEmbedder(dim=384)
    vision = ScreenshotAnalyzer(settings)
    crawler = PoliteKnowledgeCrawler(settings, db, embedder, vision)
    retriever = HybridRetriever(db, embedder)
    rag = GroundedRAGPipeline(settings, db, retriever)

    url = "https://support.brilliantdirectories.com/support/solutions/articles/12000010001-connect-stripe"
    parsed, _, changed_1 = await crawler.ingest_article_html(
        url=url, html=SAMPLE_ARTICLE_HTML, lastmod="2026-09-01", process_images=True
    )
    assert changed_1 is True
    count_after_first = db.get_status_counts()["active_chunks"]
    assert count_after_first >= 3

    # Re-ingesting identical HTML must be idempotent (no duplicate chunks)
    _, _, changed_2 = await crawler.ingest_article_html(
        url=url, html=SAMPLE_ARTICLE_HTML, lastmod="2026-09-01", process_images=True
    )
    assert changed_2 is False
    assert db.get_status_counts()["active_chunks"] == count_after_first

    # Hybrid, vector, and keyword search all find Stripe instructions
    for mode in ("hybrid", "vector", "keyword"):
        hits = retriever.search("How do I connect Stripe in Finance Payment Settings?", top_k=3, mode=mode)  # type: ignore[arg-type]
        assert len(hits) >= 1
        assert hits[0].url == url

    # Unrelated question triggers abstention & escalation
    res = await rag.answer(QueryRequest(question="What is the quantum teleportation protocol on Mars?"))
    assert res.status == "insufficient_evidence"
    assert res.needs_human is True
    assert res.escalation_id is not None

    # Resolving escalation with global scope flows back into retrieval memory
    expert_emb = embedder.embed_query("Mars quantum protocol: Not supported by Brilliant Directories.")
    db.resolve_escalation(
        res.escalation_id,
        expert_answer="Brilliant Directories does not offer a quantum teleportation protocol.",
        expert_name="Lead Architect",
        supporting_url=None,
        scope="global",
        expires_in_days=90,
        embedding=expert_emb,
    )
    expert_hits = retriever.search("quantum teleportation protocol", top_k=3, mode="hybrid")
    assert any(h.source_type == "expert" for h in expert_hits)

    # Deactivating removed article removes it from active retrieval immediately
    assert db.deactivate_article(url) is True
    post_delete_hits = retriever.search("Connect Stripe Payment Gateway", top_k=3, mode="hybrid")
    assert all(h.url != url for h in post_delete_hits)


def test_api_health_and_auth() -> None:
    from app.main import app

    client = TestClient(app)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["service"] == "task1-knowledge-brain"

    bad_auth = client.post(
        "/api/v1/query",
        headers={"X-API-Key": "wrong-key"},
        json={"question": "How do I update my logo?"},
    )
    assert bad_auth.status_code == 401
