from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from agents.kb_client import Task1KnowledgeClient
from agents.pipeline import MeetingToScopeOrchestrator
from app.config import TASK_ROOT, get_settings
from app.database import ScopeDatabase
from app.schemas import (
    ApprovalRequest,
    CreateMeetingRequest,
    GenerateScopeRequest,
    MeetingRecord,
    ProjectRevision,
    ProjectSummary,
)

settings = get_settings()
db = ScopeDatabase(settings.db_path)
kb_client = Task1KnowledgeClient(settings.knowledge_brain_url, settings.knowledge_brain_api_key)
orchestrator = MeetingToScopeOrchestrator(settings, db, kb_client)
templates = Jinja2Templates(directory=str(TASK_ROOT / "app" / "templates"))

app = FastAPI(
    title="AI Tech Consultant — Meeting to Scope Agent Team (Task 3)",
    description=(
        "Multi-agent Python workflow converting client meeting transcripts into structured requirements, "
        "Task 1 Knowledge Brain feasibility checks, Scopes of Work, Low/Likely/High hour estimates, "
        "client proposals, approved-baseline change reports, and human-gated approval."
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "product_name": settings.product_name,
            "business_name": settings.business_name,
            "hourly_rate": settings.pricing.hourly_rate_usd,
            "currency_symbol": settings.pricing.currency_symbol,
        },
    )


@app.get("/api/health")
async def health() -> dict[str, object]:
    kb_ok, kb_detail = await kb_client.check_health()
    return {
        "status": "ok" if kb_ok else "degraded",
        "service": "task3-meeting-to-scope",
        "knowledge_brain": {"ok": kb_ok, "detail": kb_detail},
        "projects": len(db.list_projects()),
        "anthropic_configured": bool(settings.anthropic_api_key),
    }


@app.get("/api/projects", response_model=list[ProjectSummary])
async def list_projects() -> list[ProjectSummary]:
    return db.list_projects()


class CreateProjectBody(BaseModel):
    name: str
    client_name: str


@app.post("/api/projects", response_model=ProjectSummary, status_code=201)
async def create_project(body: CreateProjectBody) -> ProjectSummary:
    return db.create_project(body.name, body.client_name)


@app.get("/api/projects/{project_id}/meetings", response_model=list[MeetingRecord])
async def list_meetings(project_id: str) -> list[MeetingRecord]:
    return db.list_meetings(project_id)


@app.post("/api/projects/{project_id}/meetings", response_model=MeetingRecord, status_code=201)
async def create_meeting(project_id: str, body: CreateMeetingRequest) -> MeetingRecord:
    return db.create_meeting(
        project_id=project_id,
        title=body.title,
        meeting_date=body.meeting_date,
        is_followup=body.is_followup,
        transcript_text=body.transcript_text,
    )


@app.post("/api/projects/{project_id}/generate", response_model=ProjectRevision)
async def generate_scope(project_id: str, body: GenerateScopeRequest) -> ProjectRevision:
    projects = {p.project_id: p for p in db.list_projects()}
    proj = projects.get(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    meeting = db.get_meeting(body.meeting_id)
    if not meeting or meeting.project_id != project_id:
        raise HTTPException(status_code=404, detail="Meeting not found for this project.")

    if meeting.is_followup and db.get_latest_approved_baseline(project_id) is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot diff follow-up meeting yet: no APPROVED baseline exists for this project. "
                "Generate and human-approve the initial meeting scope first."
            ),
        )

    return await orchestrator.run_for_meeting(
        project_id=project_id,
        project_name=proj.name,
        meeting=meeting,
        model_mode=body.model_mode,
        persist=True,
    )


@app.get("/api/projects/{project_id}/revisions", response_model=list[ProjectRevision])
async def list_revisions(project_id: str) -> list[ProjectRevision]:
    return db.list_revisions(project_id)


@app.get("/api/projects/{project_id}/audit")
async def list_audit(project_id: str) -> list[dict[str, object]]:
    return db.list_audit_log(project_id)


@app.post("/api/revisions/{revision_id}/approval", response_model=ProjectRevision)
async def approve_or_reject(revision_id: str, body: ApprovalRequest) -> ProjectRevision:
    updated = db.record_approval(
        revision_id,
        decision=body.decision,
        reviewer_name=body.reviewer_name,
        notes=body.notes,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Revision not found.")
    return updated


@app.post("/api/revisions/{revision_id}/send")
async def send_to_client(revision_id: str) -> dict[str, object]:
    ok, msg, rev = db.mark_sent_to_client(revision_id)
    if not ok:
        raise HTTPException(status_code=403, detail=msg)
    return {"status": "sent", "message": msg, "revision_id": revision_id, "sent_at": rev.sent_at if rev else None}
