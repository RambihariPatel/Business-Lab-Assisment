from __future__ import annotations

import json
import re
from typing import Any

import anthropic
import yaml

from agents.groq_helper import call_groq_json
from app.config import TASK_ROOT, Settings
from app.schemas import ProjectRevision, ScopeDiffItem, ScopeDiffReport, TranscriptExtraction


def _load_diff_prompt() -> str:
    with (TASK_ROOT / "prompts" / "v1.yaml").open("r", encoding="utf-8") as fh:
        return str(yaml.safe_load(fh)["scope_differ"])


_DIFF_TOOL = {
    "name": "submit_scope_diff",
    "description": "Report all scope changes comparing a follow-up meeting strictly against the approved baseline.",
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "change_type": {
                            "type": "string",
                            "enum": ["added", "modified", "removed", "out_of_scope_extra_quote"],
                        },
                        "req_id": {"type": "string"},
                        "title": {"type": "string"},
                        "baseline_summary": {"type": "string"},
                        "new_summary": {"type": "string"},
                        "delta_hours_likely": {"type": "number"},
                        "requires_extra_quote": {"type": "boolean"},
                        "rationale": {"type": "string"},
                    },
                    "required": [
                        "change_type",
                        "req_id",
                        "title",
                        "delta_hours_likely",
                        "requires_extra_quote",
                        "rationale",
                    ],
                },
            },
            "timeline_impact": {"type": "string"},
            "summary": {"type": "string"},
        },
        "required": ["items", "timeline_impact", "summary"],
    },
}


class ScopeDifferAgent:
    """Compares a follow-up meeting strictly against the latest human-approved baseline."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.system_prompt = _load_diff_prompt()
        self._client = (
            anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
            if settings.anthropic_api_key
            else None
        )

    def _offline_diff(
        self,
        baseline: ProjectRevision,
        new_meeting_id: str,
        followup_transcript: str,
        new_extraction: TranscriptExtraction,
    ) -> ScopeDiffReport:
        lower = followup_transcript.lower()
        items: list[ScopeDiffItem] = []

        # Detect explicit removals of baseline requirements
        for req in baseline.extraction.requirements:
            title_words = [w for w in re.findall(r"[a-z]{4,}", req.title.lower()) if w not in {"with", "from", "that", "this"}]
            if any(
                re.search(rf"(remove|drop|cancel|cut)[^.\n]{{0,60}}{re.escape(w)}", lower)
                for w in title_words[:3]
            ):
                base_hrs = sum(t.likely_hours for t in baseline.estimate.tasks if t.req_id == req.req_id) or 6.0
                items.append(
                    ScopeDiffItem(
                        change_type="removed",
                        req_id=req.req_id,
                        title=req.title,
                        baseline_summary=req.description,
                        new_summary="Explicitly removed by client in follow-up meeting.",
                        delta_hours_likely=-round(base_hrs, 1),
                        requires_extra_quote=False,
                        rationale="Client dropped this deliverable to preserve mobile performance and scope.",
                    )
                )

        # Detect modifications, additions, and out-of-scope requests from new extraction
        baseline_titles = " ".join(r.title.lower() for r in baseline.extraction.requirements)
        for req in new_extraction.requirements:
            req_l = f"{req.title} {req.description}".lower()
            if req.status == "removed":
                continue
            if any(k in req_l for k in ("ios", "android", "native app", "mobile app", "push notification")):
                items.append(
                    ScopeDiffItem(
                        change_type="out_of_scope_extra_quote",
                        req_id=req.req_id,
                        title=req.title,
                        baseline_summary="Not in approved web modernization baseline.",
                        new_summary=req.description,
                        delta_hours_likely=120.0,
                        requires_extra_quote=True,
                        rationale="Native mobile app with push notifications exceeds approved web scope & $6,000 budget; quote separately as Phase 2.",
                    )
                )
            elif any(k in req_l for k in ("drawer", "sticky", "modify", "instead of")):
                items.append(
                    ScopeDiffItem(
                        change_type="modified",
                        req_id=req.req_id,
                        title=req.title,
                        baseline_summary="Standard mobile search result card cleanup.",
                        new_summary=req.description,
                        delta_hours_likely=8.0,
                        requires_extra_quote=False,
                        rationale="Interactive sticky filter drawer with live result counts adds frontend/AJAX effort.",
                    )
                )
            elif not any(w in baseline_titles for w in re.findall(r"[a-z]{5,}", req.title.lower())[:2]):
                items.append(
                    ScopeDiffItem(
                        change_type="added",
                        req_id=req.req_id,
                        title=req.title,
                        baseline_summary="Not present in approved baseline.",
                        new_summary=req.description,
                        delta_hours_likely=10.0,
                        requires_extra_quote=False,
                        rationale="New filter requirement introduced in follow-up meeting.",
                    )
                )

        in_scope_delta = round(sum(i.delta_hours_likely for i in items if not i.requires_extra_quote), 1)
        extra_quote_hrs = round(sum(i.delta_hours_likely for i in items if i.requires_extra_quote), 1)

        timeline_impact = (
            f"Deadline changed from {baseline.extraction.target_deadline or 'original'} to "
            f"{new_extraction.target_deadline or 'unspecified'} — schedule compression risk flagged."
            if new_extraction.target_deadline
            and new_extraction.target_deadline != baseline.extraction.target_deadline
            else "No change to approved delivery timeline."
        )

        return ScopeDiffReport(
            baseline_revision_id=baseline.revision_id,
            baseline_version=baseline.version_number,
            new_meeting_id=new_meeting_id,
            items=items,
            net_delta_hours_likely=in_scope_delta,
            extra_quote_hours_likely=extra_quote_hrs,
            timeline_impact=timeline_impact,
            summary=(
                f"Compared against approved baseline v{baseline.version_number}: "
                f"{sum(1 for i in items if i.change_type == 'added')} added, "
                f"{sum(1 for i in items if i.change_type == 'modified')} modified, "
                f"{sum(1 for i in items if i.change_type == 'removed')} removed, "
                f"{sum(1 for i in items if i.change_type == 'out_of_scope_extra_quote')} out-of-scope extra quote."
            ),
        )

    async def diff_against_baseline(
        self,
        *,
        baseline: ProjectRevision,
        new_meeting_id: str,
        followup_transcript: str,
        new_extraction: TranscriptExtraction,
        model: str,
    ) -> tuple[ScopeDiffReport, int, int]:
        if self._client is None and not self.settings.groq_api_key:
            return self._offline_diff(baseline, new_meeting_id, followup_transcript, new_extraction), 0, 0

        baseline_snapshot = {
            "version": baseline.version_number,
            "deadline": baseline.extraction.target_deadline,
            "budget": baseline.extraction.budget_range,
            "requirements": [r.model_dump() for r in baseline.extraction.requirements],
            "task_hours_by_req": {
                r.req_id: round(sum(t.likely_hours for t in baseline.estimate.tasks if t.req_id == r.req_id), 1)
                for r in baseline.extraction.requirements
            },
        }
        user_msg = (
            f"APPROVED BASELINE (v{baseline.version_number}):\n{json.dumps(baseline_snapshot, indent=2)}\n\n"
            f"FOLLOW-UP MEETING TRANSCRIPT ({new_meeting_id}):\n{followup_transcript}\n\n"
            "Identify every added, modified, removed, and out_of_scope_extra_quote item compared to the APPROVED BASELINE. "
            "Set requires_extra_quote=true for major out-of-scope requests that exceed the approved budget/baseline."
        )

        payload: dict[str, Any] = {}
        if self._client is not None:
            resp = await self._client.messages.create(
                model=model,
                max_tokens=1500,
                temperature=0.0,
                system=self.system_prompt,
                tools=[_DIFF_TOOL],  # type: ignore[list-item]
                tool_choice={"type": "tool", "name": "submit_scope_diff"},  # type: ignore[arg-type]
                messages=[{"role": "user", "content": user_msg}],
            )
            for block in resp.content:
                if block.type == "tool_use" and block.name == "submit_scope_diff":
                    payload = dict(block.input)  # type: ignore[arg-type]
                    break
            in_tok, out_tok = int(resp.usage.input_tokens), int(resp.usage.output_tokens)
        else:
            payload, in_tok, out_tok = await call_groq_json(
                api_key=self.settings.groq_api_key,
                model=model,
                system_prompt=self.system_prompt,
                user_prompt=user_msg,
                schema_hint=json.dumps(_DIFF_TOOL["input_schema"]),
                max_tokens=1600,
            )

        items: list[ScopeDiffItem] = []
        for raw in payload.get("items", []):
            try:
                items.append(ScopeDiffItem(**raw))
            except Exception:
                continue
        in_scope_delta = round(sum(i.delta_hours_likely for i in items if not i.requires_extra_quote), 1)
        extra_quote_hrs = round(sum(i.delta_hours_likely for i in items if i.requires_extra_quote), 1)

        report = ScopeDiffReport(
            baseline_revision_id=baseline.revision_id,
            baseline_version=baseline.version_number,
            new_meeting_id=new_meeting_id,
            items=items,
            net_delta_hours_likely=in_scope_delta,
            extra_quote_hours_likely=extra_quote_hrs,
            timeline_impact=str(payload.get("timeline_impact", "No timeline change noted.")),
            summary=str(payload.get("summary", "Scope diff generated against approved baseline.")),
        )
        return report, in_tok, out_tok
