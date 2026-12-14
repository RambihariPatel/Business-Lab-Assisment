from __future__ import annotations

from pathlib import Path

import pytest

from agents.kb_client import KBQueryResult, Task1KnowledgeClient
from agents.pipeline import MeetingToScopeOrchestrator, split_transcript_chunks
from app.config import Settings
from app.database import ScopeDatabase


class FakeKBClient(Task1KnowledgeClient):
    """Stub Task 1 Knowledge Brain client for deterministic unit testing."""

    def __init__(self, *, available: bool = True) -> None:
        super().__init__(base_url="http://127.0.0.1:8001", api_key="test")
        self._available = available

    async def query(self, question: str, *, context: str | None = None) -> KBQueryResult:
        if not self._available:
            return KBQueryResult(available=False, error="Connection refused")
        return KBQueryResult(
            available=True,
            status="answered",
            answer=f"Verified documentation snippet for: {question[:80]}",
            needs_human=False,
            confidence=0.88,
            citations=[],
        )


def test_long_transcript_chunking_preserves_overlap() -> None:
    long_text = "\n".join(f"[00:{i:02d}:00] Client: Requirement line number {i} with detailed context." for i in range(120))
    chunks = split_transcript_chunks(long_text, max_chars=800, overlap_lines=2)
    assert len(chunks) >= 5
    # Second chunk starts with overlap lines from the end of chunk 1
    assert chunks[0].splitlines()[-1] in chunks[1]


@pytest.mark.asyncio
async def test_end_to_end_scope_approval_gate_and_followup_diff(tmp_path: Path) -> None:
    settings = Settings(anthropic_api_key="", groq_api_key="", db_path=tmp_path / "scope_test.db")
    db = ScopeDatabase(settings.db_path)

    # All 3 role-played transcripts are seeded cleanly across 2 projects
    projects = db.list_projects()
    assert len(projects) == 2
    localhome_meetings = db.list_meetings("proj-localhome")
    artisan_meetings = db.list_meetings("proj-artisan")
    assert len(localhome_meetings) == 2  # Meeting A + Follow-up C
    assert len(artisan_meetings) == 1    # Meeting B

    orch = MeetingToScopeOrchestrator(settings, db, FakeKBClient(available=True))

    # 1. Generate v1 from Meeting A
    mtg_a = db.get_meeting("mtg-a")
    assert mtg_a is not None
    rev_v1 = await orch.run_for_meeting(
        project_id="proj-localhome",
        project_name="LocalHome Pros Directory Modernization",
        meeting=mtg_a,
        persist=True,
    )
    assert rev_v1.version_number == 1
    assert rev_v1.approval_status == "pending_review"
    assert len(rev_v1.extraction.requirements) >= 5
    assert any(f.classification == "existing_setting" for f in rev_v1.feasibility)
    assert rev_v1.estimate.estimated_savings_hours_from_settings > 0

    # 2. Hard Human Approval Gate: unapproved revision CANNOT be sent to client
    ok_before, msg_before, _ = db.mark_sent_to_client(rev_v1.revision_id)
    assert ok_before is False
    assert "Blocked by human approval gate" in msg_before

    # 3. Approve v1 baseline -> now sending succeeds and baseline is locked for diffing
    approved = db.record_approval(rev_v1.revision_id, decision="approve", reviewer_name="Senior Lead", notes="LGTM")
    assert approved is not None and approved.approval_status == "approved"
    ok_after, _, _ = db.mark_sent_to_client(rev_v1.revision_id)
    assert ok_after is True

    # 4. Run Meeting C (follow-up) -> diffs strictly against approved baseline v1
    mtg_c = db.get_meeting("mtg-c")
    assert mtg_c is not None
    rev_v2 = await orch.run_for_meeting(
        project_id="proj-localhome",
        project_name="LocalHome Pros Directory Modernization",
        meeting=mtg_c,
        persist=True,
    )
    assert rev_v2.version_number == 2
    assert rev_v2.diff_report is not None
    assert rev_v2.diff_report.baseline_version == 1
    change_types = {item.change_type for item in rev_v2.diff_report.items}
    assert "removed" in change_types
    assert "out_of_scope_extra_quote" in change_types
    assert rev_v2.diff_report.extra_quote_hours_likely > 0
    assert "November 6" in rev_v2.diff_report.timeline_impact


@pytest.mark.asyncio
async def test_kb_unavailable_marks_needs_clarification(tmp_path: Path) -> None:
    settings = Settings(anthropic_api_key="", groq_api_key="", db_path=tmp_path / "scope_down.db")
    db = ScopeDatabase(settings.db_path)
    orch = MeetingToScopeOrchestrator(settings, db, FakeKBClient(available=False))
    mtg_b = db.get_meeting("mtg-b")
    assert mtg_b is not None

    rev = await orch.run_for_meeting(
        project_id="proj-artisan",
        project_name="Artisan Market Hub Checkout & Billing",
        meeting=mtg_b,
        persist=True,
    )
    assert all(f.classification == "needs_clarification" for f in rev.feasibility)
    assert all(f.kb_available is False for f in rev.feasibility)
