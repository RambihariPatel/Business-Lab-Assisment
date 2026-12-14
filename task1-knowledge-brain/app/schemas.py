from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SourceCitation(BaseModel):
    article_id: str
    title: str
    url: str
    section: str = ""
    snippet: str = ""
    source_type: Literal["article", "image", "expert"] = "article"
    relevance: float = Field(ge=0.0, le=1.0)


class ImageReference(BaseModel):
    image_url: str
    article_url: str
    article_title: str
    description: str
    ui_labels: list[str] = Field(default_factory=list)


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000)
    context: str | None = Field(default=None, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)
    retrieval_mode: Literal["hybrid", "vector", "keyword"] = "hybrid"
    include_images: bool = True
    model: str | None = None
    auto_escalate: bool = True


class QueryResponse(BaseModel):
    answer: str
    status: Literal["answered", "insufficient_evidence"]
    sources: list[SourceCitation] = Field(default_factory=list)
    image_references: list[ImageReference] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    needs_human: bool = False
    escalation_id: str | None = None
    reasoning: str = ""
    model_used: str = ""
    prompt_version: str = "v1"
    retrieval_mode: str = "hybrid"
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_inr: float = 0.0


class IngestionRunRequest(BaseModel):
    mode: Literal["sample", "incremental", "full"] = "incremental"
    limit: int | None = Field(default=None, ge=1, le=5000)
    process_images: bool = True
    max_images_per_article: int = Field(default=3, ge=0, le=10)
    sitemap_url: str | None = None


class IngestionRunSummary(BaseModel):
    run_id: str
    mode: str
    status: Literal["running", "completed", "failed"]
    started_at: str
    finished_at: str | None = None
    discovered: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    images_processed: int = 0
    notes: str = ""


class IngestionStatusResponse(BaseModel):
    total_articles: int
    active_articles: int
    removed_articles: int
    failed_articles: int
    active_chunks: int
    processed_images: int
    active_expert_records: int
    latest_run: IngestionRunSummary | None = None


class EscalationCreateRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=2000)
    context: str | None = None
    reason: str = "Insufficient evidence in knowledge base"
    retrieved_sources: list[SourceCitation] = Field(default_factory=list)


class EscalationResolveRequest(BaseModel):
    expert_answer: str = Field(..., min_length=5, max_length=5000)
    expert_name: str = Field(default="Support Lead", min_length=1, max_length=120)
    supporting_url: str | None = None
    scope: Literal["global", "customer_specific"] = "global"
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class EscalationRecord(BaseModel):
    id: str
    question: str
    context: str | None = None
    reason: str
    status: Literal["open", "resolved", "expired"]
    expert_answer: str | None = None
    expert_name: str | None = None
    supporting_url: str | None = None
    scope: Literal["global", "customer_specific"] = "global"
    expires_at: str | None = None
    created_at: str
    resolved_at: str | None = None


class ArticleSummary(BaseModel):
    id: str
    url: str
    title: str
    category: str
    folder: str
    status: str
    lastmod: str | None = None
    image_count: int = 0
    chunk_count: int = 0
    updated_at: str


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str = "task1-knowledge-brain"
    product_name: str
    active_articles: int
    active_chunks: int
    open_escalations: int
    anthropic_configured: bool
