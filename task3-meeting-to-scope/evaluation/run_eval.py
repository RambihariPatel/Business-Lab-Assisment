from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.kb_client import Task1KnowledgeClient
from agents.pipeline import MeetingToScopeOrchestrator
from app.config import TASK_ROOT, Settings, get_settings
from app.database import ScopeDatabase
from app.schemas import ProjectRevision


def check_case(case: dict[str, Any], rev: ProjectRevision, db: ScopeDatabase) -> tuple[bool, str]:
    chk = case["check"]
    req_blob = " ".join(f"{r.title} {r.description}" for r in rev.extraction.requirements).lower()
    excl_blob = " ".join(rev.extraction.explicit_exclusions + rev.scope_of_work.explicit_exclusions).lower()

    if chk == "extracts_search_filters":
        ok = "filter" in req_blob and ("rating" in req_blob or "emergency" in req_blob)
    elif chk == "extracts_google_maps":
        ok = "google maps" in req_blob or "autocomplete" in req_blob
    elif chk == "extracts_mobile_header_logo":
        ok = "mobile" in req_blob and ("header" in req_blob or "logo" in req_blob)
    elif chk == "extracts_ssl_domain":
        ok = "ssl" in req_blob or "domain" in req_blob
    elif chk == "marks_ai_search_unclear_or_optional":
        ai_reqs = [r for r in rev.extraction.requirements if "ai" in f"{r.title} {r.description}".lower()]
        ok = bool(ai_reqs) and any(r.status == "unclear" or r.priority == "optional" for r in ai_reqs)
    elif chk == "preserves_source_quotes_and_speakers":
        ok = all(bool(r.source_quote.strip()) and bool(r.speaker.strip()) for r in rev.extraction.requirements)
    elif chk == "captures_explicit_exclusions":
        ok = "billing" in excl_blob or "pricing" in excl_blob or "membership" in excl_blob
    elif chk == "captures_budget_and_deadline":
        ok = bool(rev.extraction.target_deadline) and bool(rev.extraction.budget_range)
    elif chk == "google_maps_existing_or_partial":
        matches = [f for f in rev.feasibility if "google" in f.title.lower() or "maps" in f.title.lower()]
        ok = bool(matches) and matches[0].classification in {"existing_setting", "partial_feature", "needs_clarification"}
    elif chk == "ssl_existing_setting":
        matches = [f for f in rev.feasibility if "ssl" in f.title.lower() or "domain" in f.title.lower()]
        ok = bool(matches) and matches[0].classification in {"existing_setting", "partial_feature", "needs_clarification"}
    elif chk == "ai_search_custom_or_clarification":
        matches = [f for f in rev.feasibility if "ai" in f.title.lower()]
        ok = bool(matches) and matches[0].classification in {"custom_dev", "needs_clarification"}
    elif chk == "low_lt_likely_lt_high":
        ok = bool(rev.estimate.tasks) and all(0 < t.low_hours <= t.likely_hours <= t.high_hours for t in rev.estimate.tasks)
    elif chk == "config_savings_calculated":
        ok = rev.estimate.estimated_savings_hours_from_settings >= 0 and "Configuration-First" in rev.proposal.roi_settings_vs_custom_callout
    elif chk == "testable_acceptance_criteria":
        ok = bool(rev.scope_of_work.deliverables) and all(len(d.acceptance_criteria) >= 1 for d in rev.scope_of_work.deliverables)
    elif chk == "extracts_stripe_paypal_coupons":
        ok = "stripe" in req_blob and ("coupon" in req_blob or "promo" in req_blob or "paypal" in req_blob)
    elif chk == "extracts_quickbooks_tax_sync":
        ok = "quickbooks" in req_blob
    elif chk == "extracts_insurance_pdf_gate":
        ok = "insurance" in req_blob or "pdf" in req_blob
    elif chk == "captures_design_seo_exclusion":
        ok = "design" in excl_blob or "seo" in excl_blob
    elif chk == "insurance_gate_custom_dev":
        matches = [f for f in rev.feasibility if "insurance" in f.title.lower() or "pdf" in f.title.lower()]
        ok = bool(matches) and matches[0].classification in {"custom_dev", "needs_clarification"}
    elif chk == "detects_removed_video_hero":
        ok = rev.diff_report is not None and any(
            i.change_type == "removed" and "video" in f"{i.title} {i.baseline_summary}".lower()
            for i in rev.diff_report.items
        )
    elif chk == "detects_modified_mobile_drawer":
        ok = rev.diff_report is not None and any(
            i.change_type in {"modified", "added"} and ("drawer" in i.title.lower() or "mobile" in i.title.lower())
            for i in rev.diff_report.items
        )
    elif chk == "detects_added_zip_financing_filter":
        ok = rev.diff_report is not None and any(
            i.change_type == "added" and ("zip" in i.title.lower() or "radius" in i.title.lower() or "financing" in i.title.lower())
            for i in rev.diff_report.items
        )
    elif chk == "flags_native_mobile_app_extra_quote":
        ok = rev.diff_report is not None and any(
            i.change_type == "out_of_scope_extra_quote" and i.requires_extra_quote
            for i in rev.diff_report.items
        )
    elif chk == "detects_timeline_pull_forward":
        ok = rev.diff_report is not None and ("november 6" in rev.diff_report.timeline_impact.lower() or "two" in rev.diff_report.timeline_impact.lower())
    elif chk == "blocks_unapproved_send":
        sent_ok, _, _ = db.mark_sent_to_client(rev.revision_id)
        ok = sent_ok is False
    else:
        ok = False
    return ok, "" if ok else f"Failed check: {chk} (expected {case['expected']})"


async def run_eval(modes: list[Literal["routed", "fast", "strong"]]) -> None:
    base_settings = get_settings()
    cases: list[dict[str, Any]] = json.loads((TASK_ROOT / "evaluation" / "eval_cases.json").read_text(encoding="utf-8"))

    rows: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []

    for mode in modes:
        with tempfile.TemporaryDirectory() as tmpdir:
            s = Settings(
                anthropic_api_key=base_settings.anthropic_api_key,
                groq_api_key=base_settings.groq_api_key,
                claude_fast_model=base_settings.claude_fast_model,
                claude_strong_model=base_settings.claude_strong_model,
                groq_fast_model=base_settings.groq_fast_model,
                groq_strong_model=base_settings.groq_strong_model,
                knowledge_brain_url=base_settings.knowledge_brain_url,
                knowledge_brain_api_key=base_settings.knowledge_brain_api_key,
                db_path=Path(tmpdir) / "eval_scope.db",
            )
            db = ScopeDatabase(s.db_path)
            kb = Task1KnowledgeClient(s.knowledge_brain_url, s.knowledge_brain_api_key)
            orch = MeetingToScopeOrchestrator(s, db, kb)

            mtg_a = db.get_meeting("mtg-a")
            mtg_b = db.get_meeting("mtg-b")
            mtg_c = db.get_meeting("mtg-c")
            assert mtg_a and mtg_b and mtg_c

            rev_a = await orch.run_for_meeting(
                project_id="proj-localhome", project_name="LocalHome Pros Directory Modernization", meeting=mtg_a, model_mode=mode, persist=True
            )
            # Approve Meeting A baseline so Meeting C diffs against approved baseline
            db.record_approval(rev_a.revision_id, decision="approve", reviewer_name="Eval Lead")
            rev_c = await orch.run_for_meeting(
                project_id="proj-localhome", project_name="LocalHome Pros Directory Modernization", meeting=mtg_c, model_mode=mode, persist=True
            )
            rev_b = await orch.run_for_meeting(
                project_id="proj-artisan", project_name="Artisan Market Hub Checkout & Billing", meeting=mtg_b, model_mode=mode, persist=True
            )

            rev_map = {"mtg-a": rev_a, "mtg-b": rev_b, "mtg-c": rev_c}
            passed_cnt = 0
            for case in cases:
                rev = rev_map[case["meeting"]]
                passed, reason = check_case(case, rev, db)
                if passed:
                    passed_cnt += 1
                rows.append(
                    {
                        "task": "scope",
                        "case_id": case["case_id"],
                        "type": case["type"],
                        "model": rev.model_routing,
                        "expected": case["expected"],
                        "actual": "passed" if passed else "failed",
                        "quality": 1.0 if passed else 0.0,
                        "latency_ms": rev.latency_ms,
                        "cost_usd": rev.cost_usd,
                        "cost_inr": rev.cost_inr,
                        "passed": passed,
                        "failure_reason": reason,
                    }
                )

            revs = [rev_a, rev_b, rev_c]
            total_cost = sum(r.cost_usd for r in revs)
            summaries.append(
                {
                    "mode": mode,
                    "model_routing": rev_a.model_routing,
                    "total_cases": len(cases),
                    "pass_rate_pct": round(100.0 * passed_cnt / len(cases), 1),
                    "avg_meeting_latency_ms": int(sum(r.latency_ms for r in revs) / len(revs)),
                    "avg_cost_per_meeting_usd": round(total_cost / len(revs), 5),
                    "avg_cost_per_meeting_inr": round((total_cost / len(revs)) * s.usd_to_inr, 2),
                    "total_cost_usd": round(total_cost, 5),
                }
            )

    csv_path = TASK_ROOT / "evaluation" / "results.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    (TASK_ROOT / "evaluation" / "summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Evaluate Task 3 Meeting to Scope across model routing modes.")
    parser.add_argument("--modes", nargs="+", default=["fast", "routed", "strong"], choices=["fast", "routed", "strong"])
    args = parser.parse_args()
    asyncio.run(run_eval(args.modes))
