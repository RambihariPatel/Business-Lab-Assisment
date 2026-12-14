from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.config import TASK_ROOT, get_settings
from app.database import KnowledgeDatabase
from app.rag import GroundedRAGPipeline
from app.schemas import (
    ArticleSummary,
    EscalationCreateRequest,
    EscalationRecord,
    EscalationResolveRequest,
    HealthResponse,
    IngestionRunRequest,
    IngestionRunSummary,
    IngestionStatusResponse,
    QueryRequest,
    QueryResponse,
)
from ingestion.crawler import PoliteKnowledgeCrawler
from multimodal.vision import ScreenshotAnalyzer
from retrieval.embeddings import build_embedder
from retrieval.store import HybridRetriever

logger = logging.getLogger("knowledge_brain")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

settings = get_settings()
db = KnowledgeDatabase(settings.db_path)
embedder = build_embedder()
vision_analyzer = ScreenshotAnalyzer(settings)
crawler = PoliteKnowledgeCrawler(settings, db, embedder, vision_analyzer)
retriever = HybridRetriever(db, embedder)
rag_pipeline = GroundedRAGPipeline(settings, db, retriever)

scheduler = AsyncIOScheduler()
templates = Jinja2Templates(directory=str(TASK_ROOT / "app" / "templates"))


async def _scheduled_daily_sync() -> None:
    logger.info("Running scheduled daily incremental knowledge sync...")
    try:
        outcome = await crawler.run(mode="incremental", process_images=True)
        logger.info("Daily sync finished: %s", outcome)
    except Exception as exc:
        logger.error("Scheduled daily sync failed: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    scheduler.add_job(
        _scheduled_daily_sync,
        trigger="cron",
        hour=settings.knowledge_source.daily_sync_hour_utc,
        minute=0,
        id="daily_knowledge_sync",
        replace_existing=True,
    )
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(
    title="AI Tech Consultant — Knowledge Brain API (Task 1)",
    description=(
        "Shared multimodal RAG Knowledge Brain powering the Inbox Agent (Task 2) and "
        "Meeting-to-Scope Agent Team (Task 3). Supports polite resumable sitemap crawling, "
        "screenshot understanding, daily incremental updates, hybrid retrieval, grounded citations, "
        "and human-expert escalation feedback."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _verify_api_key(x_api_key: str | None) -> None:
    # Local dev allows omitted header or matching token; reject wrong non-empty key
    if x_api_key is not None and x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="Invalid X-API-Key header.")


# ------------------------------------------------------------------
# UI Screen 1: Knowledge Chat, Escalations & Ingestion
# ------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home(request: Request) -> HTMLResponse:
    counts = db.get_status_counts()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "product_name": settings.business.product_name,
            "business_name": settings.business.name,
            "sitemap_url": settings.knowledge_source.sitemap_url,
            "fast_model": settings.active_fast_model,
            "strong_model": settings.active_strong_model,
            "counts": counts,
        },
    )


# ------------------------------------------------------------------
# Public Knowledge Brain REST API (/api/v1/*)
# ------------------------------------------------------------------
@app.get("/api/v1/health", response_model=HealthResponse, tags=["System"])
async def health() -> HealthResponse:
    counts = db.get_status_counts()
    return HealthResponse(
        status="ok",
        product_name=settings.business.product_name,
        active_articles=counts["active_articles"],
        active_chunks=counts["active_chunks"],
        open_escalations=counts["open_escalations"],
        anthropic_configured=bool(settings.anthropic_api_key),
    )


@app.post("/api/v1/query", response_model=QueryResponse, tags=["Knowledge Query"])
async def query_knowledge_brain(
    payload: QueryRequest,
    x_api_key: str | None = Header(default=None),
) -> QueryResponse:
    _verify_api_key(x_api_key)
    return await rag_pipeline.answer(payload)


@app.post("/api/v1/ingestion/run", response_model=dict[str, str], tags=["Ingestion"])
async def trigger_ingestion(
    payload: IngestionRunRequest,
    background_tasks: BackgroundTasks,
    x_api_key: str | None = Header(default=None),
) -> dict[str, str]:
    _verify_api_key(x_api_key)

    async def _run_job() -> None:
        try:
            await crawler.run(
                mode=payload.mode,
                limit=payload.limit,
                process_images=payload.process_images,
                max_images_per_article=payload.max_images_per_article,
                sitemap_url=payload.sitemap_url,
            )
        except Exception as exc:
            logger.exception("Ingestion job failed: %s", exc)

    background_tasks.add_task(_run_job)
    return {
        "status": "accepted",
        "message": f"Started {payload.mode} ingestion job in background.",
    }


@app.get("/api/v1/ingestion/status", response_model=IngestionStatusResponse, tags=["Ingestion"])
async def ingestion_status() -> IngestionStatusResponse:
    counts = db.get_status_counts()
    latest = IngestionRunSummary(**counts["latest_run"]) if counts["latest_run"] else None
    return IngestionStatusResponse(
        total_articles=counts["total_articles"],
        active_articles=counts["active_articles"],
        removed_articles=counts["removed_articles"],
        failed_articles=counts["failed_articles"],
        active_chunks=counts["active_chunks"],
        processed_images=counts["processed_images"],
        active_expert_records=counts["active_expert_records"],
        latest_run=latest,
    )


@app.get("/api/v1/articles", response_model=list[ArticleSummary], tags=["Ingestion"])
async def list_articles(limit: int = 50, status: str | None = None) -> list[ArticleSummary]:
    rows = db.list_articles(limit=min(limit, 500), status=status)
    return [ArticleSummary(**r) for r in rows]


@app.get("/api/v1/escalations", response_model=list[EscalationRecord], tags=["Escalations"])
async def list_escalations(status: str | None = None) -> list[EscalationRecord]:
    rows = db.list_escalations(status=status)
    return [EscalationRecord(**r) for r in rows]


@app.post("/api/v1/escalations", response_model=EscalationRecord, tags=["Escalations"])
async def create_escalation(
    payload: EscalationCreateRequest,
    x_api_key: str | None = Header(default=None),
) -> EscalationRecord:
    _verify_api_key(x_api_key)
    row = db.create_escalation(
        question=payload.question,
        context=payload.context,
        reason=payload.reason,
        retrieved_sources=[s.model_dump() for s in payload.retrieved_sources],
    )
    return EscalationRecord(**row)


@app.post(
    "/api/v1/escalations/{escalation_id}/resolve",
    response_model=EscalationRecord,
    tags=["Escalations"],
)
async def resolve_escalation(
    escalation_id: str,
    payload: EscalationResolveRequest,
    x_api_key: str | None = Header(default=None),
) -> EscalationRecord:
    _verify_api_key(x_api_key)
    existing = db.get_escalation(escalation_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Escalation not found.")

    emb = None
    if payload.scope == "global":
        combined = f"Question: {existing['question']}\nApproved Answer: {payload.expert_answer}"
        emb = embedder.embed_query(combined)

    resolved = db.resolve_escalation(
        escalation_id,
        expert_answer=payload.expert_answer,
        expert_name=payload.expert_name,
        supporting_url=payload.supporting_url,
        scope=payload.scope,
        expires_in_days=payload.expires_in_days,
        embedding=emb,
    )
    assert resolved is not None
    return EscalationRecord(**resolved)
