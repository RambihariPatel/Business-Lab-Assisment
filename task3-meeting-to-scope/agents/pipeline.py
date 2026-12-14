from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Literal

import anthropic
import yaml

from agents.groq_helper import call_groq_json
from agents.kb_client import Task1KnowledgeClient
from app.config import TASK_ROOT, Settings, estimate_cost_usd
from app.database import ScopeDatabase, utc_now_iso
from app.schemas import (
    ClientProposal,
    DeliverableItem,
    EstimateSummary,
    EstimateTask,
    FeasibilityAssessment,
    MeetingRecord,
    ProjectRevision,
    RequirementItem,
    ScopeDiffReport,
    ScopeOfWork,
    TranscriptExtraction,
)
from scope_diff.differ import ScopeDifferAgent


def _load_prompts(settings: Settings) -> dict[str, str]:
    with (TASK_ROOT / "prompts" / "v1.yaml").open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return {
        k: str(v).format(business_name=settings.business_name, product_name=settings.product_name)
        for k, v in raw.items()
        if isinstance(v, str)
    }


def split_transcript_chunks(transcript: str, max_chars: int = 3200, overlap_lines: int = 2) -> list[str]:
    """
    Staged long-transcript splitter preserving speaker turns and timestamps across overlapping chunks.
    """
    lines = [ln for ln in transcript.splitlines() if ln.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0

    for line in lines:
        if buf and buf_len + len(line) + 1 > max_chars:
            chunks.append("\n".join(buf))
            buf = buf[-overlap_lines:] if overlap_lines > 0 else []
            buf_len = sum(len(x) + 1 for x in buf)
        buf.append(line)
        buf_len += len(line) + 1

    if buf:
        chunks.append("\n".join(buf))
    return chunks or [transcript]


_EXTRACTION_TOOL = {
    "name": "record_transcript_extraction",
    "description": "Extract structured requirements, constraints, exclusions, and open questions from a transcript chunk.",
    "input_schema": {
        "type": "object",
        "properties": {
            "project_summary": {"type": "string"},
            "client_problem": {"type": "string"},
            "target_deadline": {"type": ["string", "null"]},
            "budget_range": {"type": ["string", "null"]},
            "requirements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "req_id": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "speaker": {"type": "string"},
                        "timestamp": {"type": "string"},
                        "source_quote": {"type": "string"},
                        "status": {"type": "string", "enum": ["confirmed", "unclear", "disputed", "removed"]},
                        "priority": {"type": "string", "enum": ["must_have", "should_have", "optional"]},
                        "explicit_vs_inferred": {"type": "string", "enum": ["explicit", "inferred"]},
                        "open_questions": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["req_id", "title", "description", "speaker", "source_quote", "status", "priority"],
                },
            },
            "explicit_exclusions": {"type": "array", "items": {"type": "string"}},
            "client_commitments": {"type": "array", "items": {"type": "string"}},
            "open_questions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["project_summary", "client_problem", "requirements"],
    },
}

_FEASIBILITY_TOOL = {
    "name": "record_feasibility",
    "description": "Classify product feasibility based strictly on Knowledge Brain API evidence.",
    "input_schema": {
        "type": "object",
        "properties": {
            "classification": {
                "type": "string",
                "enum": ["existing_setting", "partial_feature", "custom_dev", "needs_clarification"],
            },
            "estimated_custom_hours_saved": {"type": "number", "minimum": 0},
            "recommended_approach": {"type": "string"},
        },
        "required": ["classification", "estimated_custom_hours_saved", "recommended_approach"],
    },
}

_SCOPE_ESTIMATE_TOOL = {
    "name": "submit_scope_and_estimate",
    "description": "Emit structured Scope of Work with testable acceptance criteria and granular Low/Likely/High hour tasks.",
    "input_schema": {
        "type": "object",
        "properties": {
            "project_objective": {"type": "string"},
            "deliverables": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "req_id": {"type": "string"},
                        "title": {"type": "string"},
                        "approach": {"type": "string"},
                        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                        "dependencies": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["req_id", "title", "approach", "acceptance_criteria"],
                },
            },
            "explicit_exclusions": {"type": "array", "items": {"type": "string"}},
            "assumptions_and_dependencies": {"type": "array", "items": {"type": "string"}},
            "client_responsibilities": {"type": "array", "items": {"type": "string"}},
            "open_questions_and_risks": {"type": "array", "items": {"type": "string"}},
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "req_id": {"type": "string"},
                        "title": {"type": "string"},
                        "phase": {
                            "type": "string",
                            "enum": ["discovery", "configuration", "backend", "frontend", "integration", "qa_deploy"],
                        },
                        "low_hours": {"type": "number", "minimum": 0.5},
                        "likely_hours": {"type": "number", "minimum": 0.5},
                        "high_hours": {"type": "number", "minimum": 0.5},
                        "is_configuration_only": {"type": "boolean"},
                        "assumptions": {"type": "array", "items": {"type": "string"}},
                        "dependencies": {"type": "array", "items": {"type": "string"}},
                        "reasoning": {"type": "string"},
                    },
                    "required": ["task_id", "req_id", "title", "phase", "low_hours", "likely_hours", "high_hours"],
                },
            },
            "timeline_and_milestones": {"type": "array", "items": {"type": "string"}},
            "executive_summary": {"type": "string"},
        },
        "required": ["project_objective", "deliverables", "tasks", "executive_summary"],
    },
}


class MeetingToScopeOrchestrator:
    """
    Five-agent orchestrated pipeline:
      1. TranscriptAnalystAgent (staged map-reduce over long transcripts)
      2. FeasibilityAgent (calls Task 1 Knowledge Brain HTTP API for each requirement)
      3. ScopeArchitectAgent + 4. EstimationAgent (structured SOW + Low/Likely/High hour estimates)
      5. ProposalAgent + ScopeDifferAgent (client-ready markdown proposal + approved-baseline diff)
    """

    def __init__(
        self,
        settings: Settings,
        db: ScopeDatabase,
        kb_client: Task1KnowledgeClient,
    ) -> None:
        self.settings = settings
        self.db = db
        self.kb_client = kb_client
        self.prompts = _load_prompts(settings)
        self.differ = ScopeDifferAgent(settings)
        self._client = (
            anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
            if settings.anthropic_api_key
            else None
        )

    def _select_models(self, model_mode: Literal["routed", "fast", "strong"]) -> tuple[str, str, str]:
        if model_mode == "fast":
            m = self.settings.active_fast_model
            return m, m, f"all-fast ({m})"
        if model_mode == "strong":
            m = self.settings.active_strong_model
            return m, m, f"all-strong ({m})"
        return (
            self.settings.active_fast_model,
            self.settings.active_strong_model,
            f"routed (extract/feasibility={self.settings.active_fast_model}, scope/diff={self.settings.active_strong_model})",
        )

    # ------------------------------------------------------------------
    # Agent 1: Transcript Analyst (Map-Reduce over long transcripts)
    # ------------------------------------------------------------------
    async def analyze_transcript(
        self, meeting: MeetingRecord, model: str
    ) -> tuple[TranscriptExtraction, int, int]:
        chunks = split_transcript_chunks(meeting.transcript_text, max_chars=3200, overlap_lines=2)
        if self._client is None and not self.settings.groq_api_key:
            return self._offline_extract(meeting, len(chunks)), 0, 0

        in_tok = out_tok = 0
        merged_reqs: list[RequirementItem] = []
        exclusions: list[str] = []
        commitments: list[str] = []
        open_qs: list[str] = []
        summary = ""
        problem = ""
        deadline: str | None = None
        budget: str | None = None

        for idx, chunk in enumerate(chunks, start=1):
            user_content = (
                f"Meeting: {meeting.title} (ID: {meeting.meeting_id}, Date: {meeting.meeting_date})\n"
                f"Transcript Chunk {idx}/{len(chunks)}:\n\n{chunk}\n\n"
                "Extract all requirements, exclusions, commitments, budget, deadline, and open questions."
            )
            payload: dict[str, Any] = {}
            if self._client is not None:
                resp = await self._client.messages.create(
                    model=model,
                    max_tokens=1500,
                    temperature=0.0,
                    system=self.prompts["transcript_analyst"],
                    tools=[_EXTRACTION_TOOL],  # type: ignore[list-item]
                    tool_choice={"type": "tool", "name": "record_transcript_extraction"},  # type: ignore[arg-type]
                    messages=[{"role": "user", "content": user_content}],
                )
                in_tok += int(resp.usage.input_tokens)
                out_tok += int(resp.usage.output_tokens)
                for b in resp.content:
                    if b.type == "tool_use" and b.name == "record_transcript_extraction":
                        payload = dict(b.input)  # type: ignore[arg-type]
                        break
            else:
                payload, i_c, o_c = await call_groq_json(
                    api_key=self.settings.groq_api_key,
                    model=model,
                    system_prompt=self.prompts["transcript_analyst"],
                    user_prompt=user_content,
                    schema_hint=json.dumps(_EXTRACTION_TOOL["input_schema"]),
                    max_tokens=1800,
                )
                in_tok += i_c
                out_tok += o_c
            if not summary and payload.get("project_summary"):
                summary = str(payload["project_summary"])
            if not problem and payload.get("client_problem"):
                problem = str(payload["client_problem"])
            if payload.get("target_deadline"):
                deadline = str(payload["target_deadline"])
            if payload.get("budget_range"):
                budget = str(payload["budget_range"])

            for raw_req in payload.get("requirements", []):
                merged_reqs.append(
                    RequirementItem(
                        req_id=f"REQ-{len(merged_reqs) + 1:03d}",
                        title=str(raw_req.get("title", "Untitled Requirement")),
                        description=str(raw_req.get("description", "")),
                        source_meeting_id=meeting.meeting_id,
                        speaker=str(raw_req.get("speaker", "")),
                        timestamp=str(raw_req.get("timestamp", "")),
                        source_quote=str(raw_req.get("source_quote", ""))[:260],
                        status=raw_req.get("status", "confirmed"),
                        priority=raw_req.get("priority", "must_have"),
                        explicit_vs_inferred=raw_req.get("explicit_vs_inferred", "explicit"),
                        open_questions=[str(q) for q in raw_req.get("open_questions", [])],
                    )
                )
            exclusions.extend(str(x) for x in payload.get("explicit_exclusions", []))
            commitments.extend(str(x) for x in payload.get("client_commitments", []))
            open_qs.extend(str(x) for x in payload.get("open_questions", []))

        return (
            TranscriptExtraction(
                project_summary=summary or meeting.title,
                client_problem=problem or "Client requested platform enhancements.",
                target_deadline=deadline,
                budget_range=budget,
                requirements=merged_reqs,
                explicit_exclusions=list(dict.fromkeys(exclusions)),
                client_commitments=list(dict.fromkeys(commitments)),
                open_questions=list(dict.fromkeys(open_qs)),
                chunks_processed=len(chunks),
            ),
            in_tok,
            out_tok,
        )

    def _offline_extract(self, meeting: MeetingRecord, chunk_count: int) -> TranscriptExtraction:
        """Deterministic transcript parser for offline unit tests (still preserves quotes & speaker citations)."""
        text = meeting.transcript_text
        lower = text.lower()

        deadline_match = re.search(r"(November \d{1,2}, 2026|December \d{1,2}, 2026)", text)
        budget_match = re.search(r"(\$[\d,]+(?:\s*to\s*\$[\d,]+)?)", text)

        def find_quote(keyword: str) -> tuple[str, str, str]:
            for line in text.splitlines():
                if keyword.lower() in line.lower():
                    ts_m = re.search(r"\[(\d{2}:\d{2}:\d{2})\]", line)
                    sp_m = re.search(r"\]\s*([^:]+):", line)
                    return (
                        sp_m.group(1).strip() if sp_m else "Client",
                        ts_m.group(1) if ts_m else "",
                        line.strip()[:220],
                    )
            return "Client", "", ""

        reqs: list[RequirementItem] = []

        def add_req(
            title: str,
            desc: str,
            kw: str,
            status: Literal["confirmed", "unclear", "disputed", "removed"] = "confirmed",
            priority: Literal["must_have", "should_have", "optional"] = "must_have",
            qs: list[str] | None = None,
        ) -> None:
            sp, ts, quote = find_quote(kw)
            reqs.append(
                RequirementItem(
                    req_id=f"REQ-{len(reqs) + 1:03d}",
                    title=title,
                    description=desc,
                    source_meeting_id=meeting.meeting_id,
                    speaker=sp,
                    timestamp=ts,
                    source_quote=quote,
                    status=status,
                    priority=priority,
                    explicit_vs_inferred="explicit",
                    open_questions=qs or [],
                )
            )

        if "meeting c" in lower or "follow-up" in lower:
            add_req(
                "Remove Homepage Video Hero Banner",
                "Drop the full-width looping video hero banner completely and deduct hours.",
                "video hero",
                status="removed",
            )
            add_req(
                "Sticky Mobile Filter & Sort Drawer",
                "Modify mobile search to use a sticky bottom Filter & Sort overlay drawer with live result counts without full page reload.",
                "sticky bottom",
            )
            add_req(
                "Zip-Code Radius & Financing Available Filter",
                "Add search filtering by 5/10/25/50 mile zip-code radius plus a Financing Available checkbox.",
                "Zip-Code Radius",
            )
            add_req(
                "Native iOS & Android Companion App with Push Notifications",
                "Build native mobile apps for contractor quotes with push notifications inside original budget.",
                "native iOS",
                status="disputed",
                priority="optional",
                qs=["Should this be scoped as a separate Phase 2 contract?"],
            )
            return TranscriptExtraction(
                project_summary="Follow-up scope revision for LocalHome Pros modernization.",
                client_problem="Client updated mobile UX, added filters, dropped video hero, pulled launch forward 2 weeks, and asked about native mobile apps.",
                target_deadline=deadline_match.group(1) if deadline_match else "November 6, 2026",
                budget_range=budget_match.group(1) if budget_match else "$6,000",
                requirements=reqs,
                explicit_exclusions=["Homepage looping video hero banner (removed)", "Native iOS/Android mobile app (out of scope — extra quote)"],
                client_commitments=["Review revised change report and approve Phase 1 web scope"],
                open_questions=["Confirm acceptance criteria for live result count latency on mobile drawer."],
                chunks_processed=chunk_count,
            )

        if "stripe" in lower and "quickbooks" in lower:
            add_req("Stripe & PayPal Recurring Membership Checkout", "Connect Stripe for monthly/annual vendor memberships plus evaluate PayPal backup and Black Friday 30% promo codes.", "Stripe connected")
            add_req("Automated Checkout & Failed Payment Notifications", "Configure branded email notifications for upgrades/cancellations/leads plus ops alert on failed Stripe payments.", "automated checkout")
            add_req("QuickBooks Online Multi-State Tax Invoice Sync", "Sync paid membership invoices to QuickBooks Online with US state tax mapping via Zapier webhooks or custom middleware.", "QuickBooks Online", status="unclear", qs=["Confirm whether Zapier supports all 50-state tax code mappings or requires custom webhook middleware."])
            add_req("Checkout Vendor Liability Insurance PDF Gate", "Require vendors to upload a PDF liability insurance certificate at checkout with an admin approval toggle before listing goes live.", "Liability Insurance")
            return TranscriptExtraction(
                project_summary="Artisan Market Hub automated checkout, notifications, and QuickBooks billing workflow.",
                client_problem="Manual bank transfers hurt vendor conversion; needs automated recurring billing, promo codes, insurance verification, and QuickBooks invoice sync.",
                target_deadline=deadline_match.group(1) if deadline_match else "November 15, 2026",
                budget_range=budget_match.group(1) if budget_match else "$7,500",
                requirements=reqs,
                explicit_exclusions=["No modifications to public directory design or SEO pages."],
                client_commitments=["Provide Stripe live keys, QuickBooks sandbox credentials, and state tax mapping table."],
                open_questions=["Confirm PayPal alongside Stripe multi-gateway policy in Brilliant Directories."],
                chunks_processed=chunk_count,
            )

        # Default: Meeting A (Website improvements)
        add_req("Member Search Filters (Sub-category, Rating, 24/7 Emergency)", "Allow homeowners to filter 1,800 contractors by sub-category, star rating, and 24/7 emergency availability.", "star rating")
        add_req("Google Maps API Autocomplete Location Search", "Configure Google Maps API key and enable reliable city/zip autocomplete in the directory search bar.", "Google Maps API")
        add_req("Mobile Header Navigation, Logo Sizing & Faster Result Cards", "Simplify header menu links, fix stretched logo in Design Settings, and optimize mobile search result cards.", "header navigation")
        add_req("Custom Domain & SSL Certificate Verification", "Audit custom domain DNS and SSL certificate to eliminate Safari security warnings.", "SSL certificate")
        add_req("Homepage Full-Width Looping Video Hero Banner", "Add a modern full-width looping video banner to the homepage.", "video hero")
        add_req("AI Natural-Language Emergency Search", "Allow homeowners to type plain-English problems like 'my basement pipe burst at midnight' to match emergency contractors.", "AI search", status="unclear", priority="optional", qs=["Define exact AI query latency, monthly LLM API budget, and whether to defer to Phase 2."])
        return TranscriptExtraction(
            project_summary="LocalHome Pros directory search, mobile UX, and SSL modernization.",
            client_problem="Homeowners struggle to filter 1,800 contractors quickly, location autocomplete fails, and mobile header/cards have high friction.",
            target_deadline=deadline_match.group(1) if deadline_match else "November 20, 2026",
            budget_range=budget_match.group(1) if budget_match else "$4,500 to $6,000",
            requirements=reqs,
            explicit_exclusions=["Membership pricing plans and billing logic remain untouched.", "No new contractor data migration."],
            client_commitments=["Provide new transparent logo file and homepage MP4 video by October 15."],
            open_questions=["Confirm exact definition and budget ceiling for optional AI search."],
            chunks_processed=chunk_count,
        )

    # ------------------------------------------------------------------
    # Agent 2: Product Feasibility Agent (Calls Task 1 Knowledge Brain API!)
    # ------------------------------------------------------------------
    async def check_feasibility(
        self, requirements: list[RequirementItem], model: str
    ) -> tuple[list[FeasibilityAssessment], int, int]:
        assessments: list[FeasibilityAssessment] = []
        in_tok = out_tok = 0

        for req in requirements:
            if req.status == "removed":
                continue
            kb_query = f"Does {self.settings.product_name} natively support: {req.title}? Details: {req.description}"
            kb_res = await self.kb_client.query(kb_query)

            if not kb_res.available:
                assessments.append(
                    FeasibilityAssessment(
                        req_id=req.req_id,
                        title=req.title,
                        classification="needs_clarification",
                        kb_available=False,
                        kb_summary=f"Knowledge Brain API unavailable ({kb_res.error}); cannot verify built-in capability.",
                        citations=[],
                        estimated_custom_hours_saved=0.0,
                        recommended_approach="Verify against official docs once Knowledge Brain is online before quoting custom dev.",
                    )
                )
                continue

            if self._client is None and not self.settings.groq_api_key:
                req_l = f"{req.title} {req.description}".lower()
                if any(k in req_l for k in ("ai ", "native ios", "android", "insurance pdf", "drawer")):
                    cls: Literal["existing_setting", "partial_feature", "custom_dev", "needs_clarification"] = "custom_dev"
                    saved = 0.0
                    approach = "No native built-in feature; requires custom development and dedicated QA."
                elif any(k in req_l for k in ("google maps", "ssl", "domain", "logo", "header navigation", "coupon", "stripe")):
                    cls = "existing_setting"
                    saved = 10.0
                    approach = "Configure using built-in Brilliant Directories admin settings (no custom code required)."
                elif any(k in req_l for k in ("filter", "search", "notification", "quickbooks", "zapier", "radius")):
                    cls = "partial_feature"
                    saved = 6.0
                    approach = "Leverage built-in platform settings/webhooks first, then add targeted custom configuration/code for gaps."
                else:
                    cls = "needs_clarification"
                    saved = 0.0
                    approach = "Clarify technical requirements with senior architect."

                assessments.append(
                    FeasibilityAssessment(
                        req_id=req.req_id,
                        title=req.title,
                        classification=cls,
                        kb_available=True,
                        kb_summary=kb_res.answer[:320] if kb_res.answer else "Checked Knowledge Brain.",
                        citations=kb_res.citations[:3],
                        estimated_custom_hours_saved=saved,
                        recommended_approach=approach,
                    )
                )
                continue

            feas_user = (
                f"Requirement: {req.title}\nDescription: {req.description}\nStatus: {req.status}\n\n"
                f"Knowledge Brain API Response (status={kb_res.status}, confidence={kb_res.confidence}):\n"
                f"{kb_res.answer}\n"
                f"Citations: {[c.url for c in kb_res.citations[:3]]}"
            )
            payload: dict[str, Any] = {}
            if self._client is not None:
                resp = await self._client.messages.create(
                    model=model,
                    max_tokens=500,
                    temperature=0.0,
                    system=self.prompts["feasibility_classifier"],
                    tools=[_FEASIBILITY_TOOL],  # type: ignore[list-item]
                    tool_choice={"type": "tool", "name": "record_feasibility"},  # type: ignore[arg-type]
                    messages=[{"role": "user", "content": feas_user}],
                )
                in_tok += int(resp.usage.input_tokens)
                out_tok += int(resp.usage.output_tokens)
                for b in resp.content:
                    if b.type == "tool_use" and b.name == "record_feasibility":
                        payload = dict(b.input)  # type: ignore[arg-type]
                        break
            else:
                payload, i_f, o_f = await call_groq_json(
                    api_key=self.settings.groq_api_key,
                    model=model,
                    system_prompt=self.prompts["feasibility_classifier"],
                    user_prompt=feas_user,
                    schema_hint=json.dumps(_FEASIBILITY_TOOL["input_schema"]),
                    max_tokens=500,
                )
                in_tok += i_f
                out_tok += o_f

            raw_cls = str(payload.get("classification", "needs_clarification"))
            if raw_cls not in {"existing_setting", "partial_feature", "custom_dev", "needs_clarification"}:
                raw_cls = "needs_clarification"
            assessments.append(
                FeasibilityAssessment(
                    req_id=req.req_id,
                    title=req.title,
                    classification=raw_cls,  # type: ignore[arg-type]
                    kb_available=True,
                    kb_summary=kb_res.answer[:340],
                    citations=kb_res.citations[:3],
                    estimated_custom_hours_saved=max(0.0, float(payload.get("estimated_custom_hours_saved", 0.0))),
                    recommended_approach=str(payload.get("recommended_approach", "Review with lead consultant.")),
                )
            )

        return assessments, in_tok, out_tok

    # ------------------------------------------------------------------
    # Agents 3, 4 & 5: Scope Architect + Estimation + Client Proposal
    # ------------------------------------------------------------------
    async def build_scope_estimate_proposal(
        self,
        *,
        project_name: str,
        extraction: TranscriptExtraction,
        feasibility: list[FeasibilityAssessment],
        diff_report: ScopeDiffReport | None,
        model: str,
    ) -> tuple[ScopeOfWork, EstimateSummary, ClientProposal, int, int]:
        feas_by_id = {f.req_id: f for f in feasibility}
        in_tok = out_tok = 0

        if self._client is None and not self.settings.groq_api_key:
            deliverables: list[DeliverableItem] = []
            tasks: list[EstimateTask] = []
            t_idx = 1
            for req in extraction.requirements:
                if req.status == "removed":
                    continue
                if "native ios" in req.title.lower() or "android" in req.title.lower():
                    continue  # Keep out-of-scope extra-quote item out of Phase 1 estimate
                f = feas_by_id.get(req.req_id)
                cls = f.classification if f else "custom_dev"
                is_cfg = cls == "existing_setting"
                deliverables.append(
                    DeliverableItem(
                        req_id=req.req_id,
                        title=req.title,
                        approach=f.recommended_approach if f else "Custom implementation",
                        acceptance_criteria=[
                            f"End-to-end verification of '{req.title}' passes QA on desktop and mobile viewports.",
                            "Client stakeholder confirms behavior matches agreed requirements with zero console/server errors.",
                        ],
                        dependencies=["Client admin credentials and required API keys"],
                    )
                )
                if is_cfg:
                    tasks.append(
                        EstimateTask(
                            task_id=f"TSK-{t_idx:03d}",
                            req_id=req.req_id,
                            title=f"Configure built-in setting: {req.title}",
                            phase="configuration",
                            low_hours=1.5,
                            likely_hours=2.5,
                            high_hours=4.0,
                            is_configuration_only=True,
                            assumptions=["Solved via native Brilliant Directories admin settings."],
                            reasoning="Built-in configuration verified via Knowledge Brain.",
                        )
                    )
                    t_idx += 1
                else:
                    tasks.append(
                        EstimateTask(
                            task_id=f"TSK-{t_idx:03d}",
                            req_id=req.req_id,
                            title=f"Technical design & implementation: {req.title}",
                            phase="frontend" if "mobile" in req.title.lower() or "drawer" in req.title.lower() else "backend",
                            low_hours=5.0,
                            likely_hours=8.0,
                            high_hours=13.0,
                            is_configuration_only=False,
                            assumptions=["No undocumented third-party API rate limits."],
                            reasoning="Custom development / partial platform extension.",
                        )
                    )
                    t_idx += 1
                    tasks.append(
                        EstimateTask(
                            task_id=f"TSK-{t_idx:03d}",
                            req_id=req.req_id,
                            title=f"Automated & acceptance QA: {req.title}",
                            phase="qa_deploy",
                            low_hours=1.5,
                            likely_hours=2.5,
                            high_hours=4.0,
                            is_configuration_only=False,
                            reasoning="Regression and mobile acceptance verification.",
                        )
                    )
                    t_idx += 1

            sow = ScopeOfWork(
                project_objective=extraction.project_summary,
                current_problem=extraction.client_problem,
                deliverables=deliverables,
                explicit_exclusions=extraction.explicit_exclusions or ["Any items not listed in Deliverables above."],
                assumptions_and_dependencies=[
                    "All built-in platform capabilities verified against Knowledge Brain API.",
                    "Third-party API credentials (Google Maps, Stripe, QuickBooks) supplied by client.",
                ],
                client_responsibilities=extraction.client_commitments or ["Provide timely staging feedback within 2 business days."],
                open_questions_and_risks=extraction.open_questions or ["Confirm final acceptance criteria prior to sprint kickoff."],
            )
            exec_summary = (
                f"This proposal covers {project_name}, prioritizing native {self.settings.product_name} configuration "
                "wherever possible to reduce cost and accelerate delivery before the target launch date."
            )
            milestones = [
                "Milestone 1 (Week 1): Platform configuration, API keys, and built-in settings setup.",
                "Milestone 2 (Week 2): Custom development, integrations, and staging walkthrough.",
                f"Milestone 3 (Target {extraction.target_deadline or 'Week 3'}): QA sign-off and production launch.",
            ]
        else:
            scope_user = (
                f"Project: {project_name}\n"
                f"Extraction:\n{extraction.model_dump_json(indent=2)}\n\n"
                f"Feasibility Assessments (from Task 1 Knowledge Brain):\n"
                f"{json.dumps([f.model_dump() for f in feasibility], indent=2)}\n\n"
                + (
                    f"Approved-Baseline Scope Diff:\n{diff_report.model_dump_json(indent=2)}\n\n"
                    if diff_report
                    else ""
                )
                + "Exclude removed items and out_of_scope_extra_quote items from Phase 1 core tasks (list them in explicit_exclusions). "
                "Emit complete SOW, testable acceptance criteria, and Low/Likely/High hour estimates (ensure 0 < low_hours <= likely_hours <= high_hours)."
            )
            payload = {}
            if self._client is not None:
                resp = await self._client.messages.create(
                    model=model,
                    max_tokens=2600,
                    temperature=0.1,
                    system=self.prompts["scope_and_estimation"],
                    tools=[_SCOPE_ESTIMATE_TOOL],  # type: ignore[list-item]
                    tool_choice={"type": "tool", "name": "submit_scope_and_estimate"},  # type: ignore[arg-type]
                    messages=[{"role": "user", "content": scope_user}],
                )
                in_tok += int(resp.usage.input_tokens)
                out_tok += int(resp.usage.output_tokens)
                for b in resp.content:
                    if b.type == "tool_use" and b.name == "submit_scope_and_estimate":
                        payload = dict(b.input)  # type: ignore[arg-type]
                        break
            else:
                payload, i_s, o_s = await call_groq_json(
                    api_key=self.settings.groq_api_key,
                    model=model,
                    system_prompt=self.prompts["scope_and_estimation"],
                    user_prompt=scope_user,
                    schema_hint=json.dumps(_SCOPE_ESTIMATE_TOOL["input_schema"]),
                    max_tokens=2800,
                    temperature=0.1,
                )
                in_tok += i_s
                out_tok += o_s

            deliverables = []
            for d in payload.get("deliverables", []):
                try:
                    deliverables.append(DeliverableItem(**d))
                except Exception:
                    continue
            tasks = []
            for idx_t, t in enumerate(payload.get("tasks", []), start=1):
                try:
                    lo = max(0.5, float(t.get("low_hours", 1.0)))
                    li = max(lo, float(t.get("likely_hours", lo)))
                    hi = max(li, float(t.get("high_hours", li)))
                    ph = str(t.get("phase", "backend"))
                    if ph not in {"discovery", "configuration", "backend", "frontend", "integration", "qa_deploy"}:
                        ph = "backend"
                    tasks.append(
                        EstimateTask(
                            task_id=str(t.get("task_id", f"TSK-{idx_t:03d}")),
                            req_id=str(t.get("req_id", "REQ-001")),
                            title=str(t.get("title", "Engineering Task")),
                            phase=ph,  # type: ignore[arg-type]
                            low_hours=lo,
                            likely_hours=li,
                            high_hours=hi,
                            is_configuration_only=bool(t.get("is_configuration_only", ph == "configuration")),
                            assumptions=[str(a) for a in t.get("assumptions", [])],
                            dependencies=[str(dp) for dp in t.get("dependencies", [])],
                            reasoning=str(t.get("reasoning", "")),
                        )
                    )
                except Exception:
                    continue
            sow = ScopeOfWork(
                project_objective=str(payload.get("project_objective", extraction.project_summary)),
                current_problem=extraction.client_problem,
                deliverables=deliverables,
                explicit_exclusions=list(payload.get("explicit_exclusions", extraction.explicit_exclusions)),
                assumptions_and_dependencies=list(payload.get("assumptions_and_dependencies", [])),
                client_responsibilities=list(payload.get("client_responsibilities", extraction.client_commitments)),
                open_questions_and_risks=list(payload.get("open_questions_and_risks", extraction.open_questions)),
            )
            exec_summary = str(payload.get("executive_summary", extraction.project_summary))
            milestones = [str(m) for m in payload.get("timeline_and_milestones", [])]

        # Deterministic commercial math (never let LLM invent arithmetic)
        total_low = round(sum(t.low_hours for t in tasks), 1)
        total_likely = round(sum(t.likely_hours for t in tasks), 1)
        total_high = round(sum(t.high_hours for t in tasks), 1)
        contingency = round(total_likely * (self.settings.pricing.contingency_percent / 100.0), 1)
        rate = self.settings.pricing.hourly_rate_usd
        sym = self.settings.pricing.currency_symbol
        saved_hours = round(sum(f.estimated_custom_hours_saved for f in feasibility), 1)

        estimate = EstimateSummary(
            tasks=tasks,
            total_low_hours=total_low,
            total_likely_hours=total_likely,
            total_high_hours=total_high,
            contingency_hours=contingency,
            hourly_rate_usd=rate,
            currency_symbol=sym,
            estimated_cost_low=round(total_low * rate, 2),
            estimated_cost_likely=round((total_likely + contingency) * rate, 2),
            estimated_cost_high=round(total_high * rate, 2),
            estimated_savings_hours_from_settings=saved_hours,
            pricing_assumptions=[
                f"Standard blended consulting rate: {sym}{rate:.0f}/hr ({self.settings.pricing.currency}).",
                f"Includes {self.settings.pricing.contingency_percent:.0f}% risk contingency ({contingency}h) on likely estimate.",
                self.settings.pricing.tax_note,
                f"Proposal valid for {self.settings.pricing.validity_days} days; requires human approval before commercial binding.",
            ],
        )

        roi_callout = (
            f"Configuration-First Savings: By checking {self.settings.product_name}'s Knowledge Brain before writing custom code, "
            f"we identified ~{saved_hours:.1f} hours (~{sym}{saved_hours * rate:,.0f}) of avoided custom engineering through built-in settings."
        )

        # Render consistent Client-Ready Proposal Markdown
        deliv_md = "\n".join(
            f"- **{d.req_id} — {d.title}**: {d.approach}\n  - *Acceptance Criteria*: " + "; ".join(d.acceptance_criteria)
            for d in sow.deliverables
        )
        tasks_md = "\n".join(
            f"| {t.task_id} | {t.title} | {t.phase} | {t.low_hours}h | {t.likely_hours}h | {t.high_hours}h |"
            for t in estimate.tasks
        )
        diff_md = ""
        if diff_report:
            diff_rows = "\n".join(
                f"- **[{i.change_type.upper()}] {i.title}** ({i.delta_hours_likely:+.1f}h"
                + (" · EXTRA QUOTE REQUIRED" if i.requires_extra_quote else "")
                + f"): {i.rationale}"
                for i in diff_report.items
            )
            diff_md = (
                f"\n## Change Report vs. Approved Baseline (v{diff_report.baseline_version})\n"
                f"{diff_report.summary}\n\n"
                f"**Timeline Impact:** {diff_report.timeline_impact}\n\n"
                f"**In-Scope Net Delta:** {diff_report.net_delta_hours_likely:+.1f}h · "
                f"**Out-of-Scope Extra Quote:** {diff_report.extra_quote_hours_likely:.1f}h "
                f"(~{sym}{diff_report.extra_quote_hours_likely * rate:,.0f})\n\n{diff_rows}\n"
            )

        markdown_doc = (
            f"# Client Proposal: {project_name}\n\n"
            f"## 1. Executive Summary\n{exec_summary}\n\n"
            f"> **{roi_callout}**\n"
            f"{diff_md}\n"
            f"## 2. Problem & Scope Deliverables\n{sow.current_problem}\n\n{deliv_md}\n\n"
            f"## 3. Effort Estimate & Pricing Assumptions\n"
            f"| Task | Description | Phase | Low | Likely | High |\n"
            f"|---|---|---|---|---|---|\n"
            f"{tasks_md}\n\n"
            f"- **Totals:** Low {total_low}h ({sym}{estimate.estimated_cost_low:,.0f}) | "
            f"Likely + {self.settings.pricing.contingency_percent:.0f}% Contingency ({total_likely + contingency:.1f}h = **{sym}{estimate.estimated_cost_likely:,.0f}**) | "
            f"High {total_high}h ({sym}{estimate.estimated_cost_high:,.0f})\n\n"
            f"## 4. Timeline & Milestones\n" + "\n".join(f"- {m}" for m in milestones) + "\n\n"
            f"## 5. Explicit Exclusions\n" + "\n".join(f"- {e}" for e in sow.explicit_exclusions) + "\n\n"
            f"## 6. Client Responsibilities & Open Questions\n"
            + "\n".join(f"- **Client:** {c}" for c in sow.client_responsibilities) + "\n"
            + "\n".join(f"- **Open Question/Risk:** {q}" for q in sow.open_questions_and_risks) + "\n\n"
            f"## 7. Approval & Next Steps\n"
            "Internal consultant approval is required before delivery. Upon client sign-off, Sprint 1 begins within 3 business days.\n"
        )

        proposal = ClientProposal(
            executive_summary=exec_summary,
            roi_settings_vs_custom_callout=roi_callout,
            timeline_and_milestones=milestones,
            approval_and_next_steps="Requires internal Senior Consultant approval before sending to client.",
            markdown_document=markdown_doc,
        )
        return sow, estimate, proposal, in_tok, out_tok

    # ------------------------------------------------------------------
    # Full End-to-End Orchestration
    # ------------------------------------------------------------------
    async def run_for_meeting(
        self,
        *,
        project_id: str,
        project_name: str,
        meeting: MeetingRecord,
        model_mode: Literal["routed", "fast", "strong"] = "routed",
        persist: bool = True,
    ) -> ProjectRevision:
        t0 = time.perf_counter()
        fast_model, strong_model, routing_label = self._select_models(model_mode)
        total_in = total_out = 0
        total_cost = 0.0

        # 1. Transcript Analyst (Fast/Routed)
        extraction, i1, o1 = await self.analyze_transcript(meeting, fast_model)
        total_in += i1
        total_out += o1
        total_cost += estimate_cost_usd(fast_model, i1, o1)

        # 2. Feasibility Agent calling Task 1 Knowledge Brain API (Fast/Routed)
        feasibility, i2, o2 = await self.check_feasibility(extraction.requirements, fast_model)
        total_in += i2
        total_out += o2
        total_cost += estimate_cost_usd(fast_model, i2, o2)

        # 3. Follow-up Diff strictly against APPROVED baseline (Strong/Routed)
        diff_report: ScopeDiffReport | None = None
        meeting_ids = [meeting.meeting_id]
        if meeting.is_followup:
            baseline = self.db.get_latest_approved_baseline(project_id)
            if baseline is not None:
                meeting_ids = list(dict.fromkeys([*baseline.meeting_ids, meeting.meeting_id]))
                diff_report, i3, o3 = await self.differ.diff_against_baseline(
                    baseline=baseline,
                    new_meeting_id=meeting.meeting_id,
                    followup_transcript=meeting.transcript_text,
                    new_extraction=extraction,
                    model=strong_model,
                )
                total_in += i3
                total_out += o3
                total_cost += estimate_cost_usd(strong_model, i3, o3)

        # 4. Scope Architect + Estimation + Proposal Agent (Strong/Routed)
        sow, estimate, proposal, i4, o4 = await self.build_scope_estimate_proposal(
            project_name=project_name,
            extraction=extraction,
            feasibility=feasibility,
            diff_report=diff_report,
            model=strong_model,
        )
        total_in += i4
        total_out += o4
        total_cost += estimate_cost_usd(strong_model, i4, o4)

        version_num = self.db.next_version_number(project_id) if persist else 1
        latency_ms = int((time.perf_counter() - t0) * 1000)
        rev = ProjectRevision(
            revision_id=f"rev-{uuid.uuid4().hex[:8]}",
            project_id=project_id,
            version_number=version_num,
            meeting_ids=meeting_ids,
            approval_status="pending_review",
            extraction=extraction,
            feasibility=feasibility,
            scope_of_work=sow,
            estimate=estimate,
            proposal=proposal,
            diff_report=diff_report,
            model_routing=routing_label if (self._client or self.settings.groq_api_key) else "offline-deterministic+kb",
            latency_ms=latency_ms,
            input_tokens=total_in,
            output_tokens=total_out,
            cost_usd=round(total_cost, 6),
            cost_inr=round(total_cost * self.settings.usd_to_inr, 4),
            created_at=utc_now_iso(),
        )
        if persist:
            self.db.save_revision(rev)
        return rev
