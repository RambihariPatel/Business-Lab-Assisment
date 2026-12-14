from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RequirementItem(BaseModel):
    req_id: str
    title: str
    description: str
    source_meeting_id: str
    speaker: str = ""
    timestamp: str = ""
    source_quote: str = ""
    status: Literal["confirmed", "unclear", "disputed", "removed"] = "confirmed"
    priority: Literal["must_have", "should_have", "optional"] = "must_have"
    explicit_vs_inferred: Literal["explicit", "inferred"] = "explicit"
    open_questions: list[str] = Field(default_factory=list)


class TranscriptExtraction(BaseModel):
    project_summary: str
    client_problem: str
    target_deadline: str | None = None
    budget_range: str | None = None
    requirements: list[RequirementItem]
    explicit_exclusions: list[str] = Field(default_factory=list)
    client_commitments: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    chunks_processed: int = 1


class KBCitation(BaseModel):
    title: str
    url: str
    section: str = ""
    relevance: float = 0.0


class FeasibilityAssessment(BaseModel):
    req_id: str
    title: str
    classification: Literal[
        "existing_setting",
        "partial_feature",
        "custom_dev",
        "needs_clarification",
    ]
    kb_available: bool = True
    kb_summary: str
    citations: list[KBCitation] = Field(default_factory=list)
    estimated_custom_hours_saved: float = 0.0
    recommended_approach: str


class DeliverableItem(BaseModel):
    req_id: str
    title: str
    approach: str
    acceptance_criteria: list[str]
    dependencies: list[str] = Field(default_factory=list)


class ScopeOfWork(BaseModel):
    project_objective: str
    current_problem: str
    deliverables: list[DeliverableItem]
    explicit_exclusions: list[str]
    assumptions_and_dependencies: list[str]
    client_responsibilities: list[str]
    open_questions_and_risks: list[str]


class EstimateTask(BaseModel):
    task_id: str
    req_id: str
    title: str
    phase: Literal["discovery", "configuration", "backend", "frontend", "integration", "qa_deploy"]
    low_hours: float = Field(ge=0.0)
    likely_hours: float = Field(ge=0.0)
    high_hours: float = Field(ge=0.0)
    is_configuration_only: bool = False
    assumptions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    reasoning: str = ""


class EstimateSummary(BaseModel):
    tasks: list[EstimateTask]
    total_low_hours: float
    total_likely_hours: float
    total_high_hours: float
    contingency_hours: float
    hourly_rate_usd: float
    currency_symbol: str = "$"
    estimated_cost_low: float
    estimated_cost_likely: float
    estimated_cost_high: float
    estimated_savings_hours_from_settings: float
    pricing_assumptions: list[str] = Field(default_factory=list)


class ClientProposal(BaseModel):
    executive_summary: str
    roi_settings_vs_custom_callout: str
    timeline_and_milestones: list[str]
    approval_and_next_steps: str
    markdown_document: str


class ScopeDiffItem(BaseModel):
    change_type: Literal["added", "modified", "removed", "out_of_scope_extra_quote"]
    req_id: str
    title: str
    baseline_summary: str = ""
    new_summary: str = ""
    delta_hours_likely: float = 0.0
    requires_extra_quote: bool = False
    rationale: str = ""


class ScopeDiffReport(BaseModel):
    baseline_revision_id: str
    baseline_version: int
    new_meeting_id: str
    items: list[ScopeDiffItem]
    net_delta_hours_likely: float
    extra_quote_hours_likely: float
    timeline_impact: str
    summary: str


class ProjectRevision(BaseModel):
    revision_id: str
    project_id: str
    version_number: int
    meeting_ids: list[str]
    approval_status: Literal["draft", "pending_review", "approved", "sent", "rejected"] = "pending_review"
    approved_by: str | None = None
    approved_at: str | None = None
    sent_at: str | None = None
    reviewer_notes: str = ""
    extraction: TranscriptExtraction
    feasibility: list[FeasibilityAssessment]
    scope_of_work: ScopeOfWork
    estimate: EstimateSummary
    proposal: ClientProposal
    diff_report: ScopeDiffReport | None = None
    model_routing: str = ""
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_inr: float = 0.0
    created_at: str


class ProjectSummary(BaseModel):
    project_id: str
    name: str
    client_name: str
    created_at: str
    meeting_count: int
    revision_count: int
    latest_status: str | None = None


class MeetingRecord(BaseModel):
    meeting_id: str
    project_id: str
    title: str
    meeting_date: str
    is_followup: bool = False
    transcript_text: str
    created_at: str


class CreateMeetingRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    meeting_date: str = "2026-10-15"
    is_followup: bool = False
    transcript_text: str = Field(..., min_length=30)


class GenerateScopeRequest(BaseModel):
    meeting_id: str
    model_mode: Literal["routed", "fast", "strong"] = "routed"


class ApprovalRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer_name: str = Field(default="Senior Consultant", min_length=1)
    notes: str = ""
