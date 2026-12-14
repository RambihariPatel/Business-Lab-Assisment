from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import TASK_ROOT
from app.schemas import MeetingRecord, ProjectRevision, ProjectSummary


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ScopeDatabase:
    """SQLite store for projects, verbatim meeting transcripts, immutable scope revisions, and approval audit trail."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.seed_roleplayed_transcripts()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    client_name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS meetings (
                    meeting_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    meeting_date TEXT NOT NULL,
                    is_followup INTEGER NOT NULL DEFAULT 0,
                    transcript_text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS revisions (
                    revision_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    version_number INTEGER NOT NULL,
                    approval_status TEXT NOT NULL DEFAULT 'pending_review',
                    approved_by TEXT,
                    approved_at TEXT,
                    sent_at TEXT,
                    reviewer_notes TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    revision_id TEXT,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    def seed_roleplayed_transcripts(self) -> None:
        """Load the 3 role-played meeting transcripts into SQLite on first launch."""
        t_dir = TASK_ROOT / "transcripts"
        if not t_dir.exists():
            return
        with self.connect() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            if cnt > 0:
                return
            now = utc_now_iso()
            conn.execute(
                "INSERT INTO projects (project_id, name, client_name, created_at) VALUES (?, ?, ?, ?)",
                ("proj-localhome", "LocalHome Pros Directory Modernization", "Maya Patel (LocalHome Pros)", now),
            )
            conn.execute(
                "INSERT INTO projects (project_id, name, client_name, created_at) VALUES (?, ?, ?, ?)",
                ("proj-artisan", "Artisan Market Hub Checkout & Billing", "Daniel Okafor (Artisan Market Hub)", now),
            )

            seeds = [
                (
                    "mtg-a",
                    "proj-localhome",
                    "Meeting A — Website Improvements & Search Overhaul",
                    "2026-10-08",
                    0,
                    t_dir / "meeting_a_website_improvements.txt",
                ),
                (
                    "mtg-c",
                    "proj-localhome",
                    "Meeting C — Follow-up & Scope Change Review (Changes Meeting A)",
                    "2026-10-14",
                    1,
                    t_dir / "meeting_c_followup_meeting_a.txt",
                ),
                (
                    "mtg-b",
                    "proj-artisan",
                    "Meeting B — E-Commerce Checkout & Automated Billing Workflow",
                    "2026-10-10",
                    0,
                    t_dir / "meeting_b_ecommerce_workflow.txt",
                ),
            ]
            for mid, pid, title, mdate, is_fup, fpath in seeds:
                if fpath.exists():
                    conn.execute(
                        """
                        INSERT INTO meetings (meeting_id, project_id, title, meeting_date, is_followup, transcript_text, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (mid, pid, title, mdate, is_fup, fpath.read_text(encoding="utf-8"), now),
                    )

    def list_projects(self) -> list[ProjectSummary]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.project_id, p.name, p.client_name, p.created_at,
                       (SELECT COUNT(*) FROM meetings m WHERE m.project_id = p.project_id) AS meeting_count,
                       (SELECT COUNT(*) FROM revisions r WHERE r.project_id = p.project_id) AS revision_count,
                       (SELECT r.approval_status FROM revisions r WHERE r.project_id = p.project_id ORDER BY r.version_number DESC LIMIT 1) AS latest_status
                FROM projects p
                ORDER BY p.created_at ASC
                """
            ).fetchall()
            return [ProjectSummary(**dict(r)) for r in rows]

    def create_project(self, name: str, client_name: str) -> ProjectSummary:
        pid = f"proj-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO projects (project_id, name, client_name, created_at) VALUES (?, ?, ?, ?)",
                (pid, name, client_name, now),
            )
        return ProjectSummary(
            project_id=pid,
            name=name,
            client_name=client_name,
            created_at=now,
            meeting_count=0,
            revision_count=0,
            latest_status=None,
        )

    def list_meetings(self, project_id: str) -> list[MeetingRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meetings WHERE project_id = ? ORDER BY meeting_date ASC, created_at ASC",
                (project_id,),
            ).fetchall()
            return [
                MeetingRecord(
                    meeting_id=r["meeting_id"],
                    project_id=r["project_id"],
                    title=r["title"],
                    meeting_date=r["meeting_date"],
                    is_followup=bool(r["is_followup"]),
                    transcript_text=r["transcript_text"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def get_meeting(self, meeting_id: str) -> MeetingRecord | None:
        with self.connect() as conn:
            r = conn.execute("SELECT * FROM meetings WHERE meeting_id = ?", (meeting_id,)).fetchone()
            if not r:
                return None
            return MeetingRecord(
                meeting_id=r["meeting_id"],
                project_id=r["project_id"],
                title=r["title"],
                meeting_date=r["meeting_date"],
                is_followup=bool(r["is_followup"]),
                transcript_text=r["transcript_text"],
                created_at=r["created_at"],
            )

    def create_meeting(
        self, project_id: str, title: str, meeting_date: str, is_followup: bool, transcript_text: str
    ) -> MeetingRecord:
        mid = f"mtg-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO meetings (meeting_id, project_id, title, meeting_date, is_followup, transcript_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, project_id, title, meeting_date, 1 if is_followup else 0, transcript_text, now),
            )
        return MeetingRecord(
            meeting_id=mid,
            project_id=project_id,
            title=title,
            meeting_date=meeting_date,
            is_followup=is_followup,
            transcript_text=transcript_text,
            created_at=now,
        )

    # ------------------------------------------------------------------
    # Revisions & Strict Human Approval State Machine
    # ------------------------------------------------------------------
    def next_version_number(self, project_id: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS mx FROM revisions WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            return int(row["mx"]) + 1

    def save_revision(self, rev: ProjectRevision) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO revisions (
                    revision_id, project_id, version_number, approval_status,
                    approved_by, approved_at, sent_at, reviewer_notes, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rev.revision_id,
                    rev.project_id,
                    rev.version_number,
                    rev.approval_status,
                    rev.approved_by,
                    rev.approved_at,
                    rev.sent_at,
                    rev.reviewer_notes,
                    rev.model_dump_json(),
                    rev.created_at,
                ),
            )
            conn.execute(
                "INSERT INTO audit_log (id, project_id, revision_id, action, actor, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"aud-{uuid.uuid4().hex[:8]}",
                    rev.project_id,
                    rev.revision_id,
                    "revision_generated",
                    "agent_pipeline",
                    f"Generated v{rev.version_number} ({rev.model_routing})",
                    rev.created_at,
                ),
            )

    def list_revisions(self, project_id: str) -> list[ProjectRevision]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM revisions WHERE project_id = ? ORDER BY version_number DESC",
                (project_id,),
            ).fetchall()
            return [ProjectRevision.model_validate_json(r["payload_json"]) for r in rows]

    def get_revision(self, revision_id: str) -> ProjectRevision | None:
        with self.connect() as conn:
            r = conn.execute(
                "SELECT payload_json FROM revisions WHERE revision_id = ?", (revision_id,)
            ).fetchone()
            return ProjectRevision.model_validate_json(r["payload_json"]) if r else None

    def get_latest_approved_baseline(self, project_id: str) -> ProjectRevision | None:
        """
        Critical business safeguard: follow-up meetings MUST diff against the latest
        human-APPROVED (or sent) baseline, never an unapproved AI draft.
        """
        with self.connect() as conn:
            r = conn.execute(
                """
                SELECT payload_json FROM revisions
                WHERE project_id = ? AND approval_status IN ('approved', 'sent')
                ORDER BY version_number DESC LIMIT 1
                """,
                (project_id,),
            ).fetchone()
            return ProjectRevision.model_validate_json(r["payload_json"]) if r else None

    def record_approval(
        self, revision_id: str, *, decision: str, reviewer_name: str, notes: str = ""
    ) -> ProjectRevision | None:
        rev = self.get_revision(revision_id)
        if not rev:
            return None
        now = utc_now_iso()
        new_status = "approved" if decision == "approve" else "rejected"
        rev.approval_status = new_status  # type: ignore[assignment]
        rev.approved_by = reviewer_name
        rev.approved_at = now
        rev.reviewer_notes = notes

        with self.connect() as conn:
            conn.execute(
                """
                UPDATE revisions
                SET approval_status = ?, approved_by = ?, approved_at = ?, reviewer_notes = ?, payload_json = ?
                WHERE revision_id = ?
                """,
                (new_status, reviewer_name, now, notes, rev.model_dump_json(), revision_id),
            )
            conn.execute(
                "INSERT INTO audit_log (id, project_id, revision_id, action, actor, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"aud-{uuid.uuid4().hex[:8]}",
                    rev.project_id,
                    revision_id,
                    f"revision_{new_status}",
                    reviewer_name,
                    notes,
                    now,
                ),
            )
        return rev

    def mark_sent_to_client(self, revision_id: str, actor: str = "Account Manager") -> tuple[bool, str, ProjectRevision | None]:
        """Hard human-approval gate: strictly refuses to send any revision that is not approved."""
        rev = self.get_revision(revision_id)
        if not rev:
            return False, "Revision not found.", None
        if rev.approval_status != "approved":
            return (
                False,
                f"Blocked by human approval gate: revision v{rev.version_number} has status '{rev.approval_status}'. A human reviewer must approve it before sending to the client.",
                rev,
            )
        now = utc_now_iso()
        rev.approval_status = "sent"
        rev.sent_at = now
        with self.connect() as conn:
            conn.execute(
                "UPDATE revisions SET approval_status = 'sent', sent_at = ?, payload_json = ? WHERE revision_id = ?",
                (now, rev.model_dump_json(), revision_id),
            )
            conn.execute(
                "INSERT INTO audit_log (id, project_id, revision_id, action, actor, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"aud-{uuid.uuid4().hex[:8]}",
                    rev.project_id,
                    revision_id,
                    "proposal_sent_to_client",
                    actor,
                    f"Sent approved v{rev.version_number} to client (simulated delivery).",
                    now,
                ),
            )
        return True, f"Approved revision v{rev.version_number} sent to client (simulated).", rev

    def list_audit_log(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE project_id = ? ORDER BY created_at DESC LIMIT 50",
                (project_id,),
            ).fetchall()
            return [dict(r) for r in rows]
