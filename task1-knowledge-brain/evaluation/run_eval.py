from __future__ import annotations

import argparse
import asyncio
import csv
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import TASK_ROOT, get_settings
from app.database import KnowledgeDatabase
from app.rag import GroundedRAGPipeline
from app.schemas import QueryRequest
from retrieval.embeddings import build_embedder
from retrieval.store import HybridRetriever


def evaluate_case(case: dict[str, Any], resp_dict: dict[str, Any]) -> tuple[bool, float, str]:
    expected_status = case["expected_status"]
    actual_status = resp_dict["status"]
    answer_lower = resp_dict["answer"].lower()
    sources = resp_dict.get("sources", [])

    if expected_status == "insufficient_evidence":
        if actual_status == "insufficient_evidence" and resp_dict.get("needs_human") is True:
            return True, 1.0, ""
        return False, 0.0, f"Expected abstention/escalation, got status={actual_status}"

    if actual_status != "answered":
        return False, 0.0, f"False abstention on answerable question ({resp_dict.get('reasoning', '')})"

    if not sources:
        return False, 0.3, "Answered without supporting citations"

    expected_kws = [k.lower() for k in case.get("expected_keywords", [])]
    if not expected_kws:
        return True, 1.0, ""

    hits = sum(1 for kw in expected_kws if kw in answer_lower)
    ratio = hits / len(expected_kws)
    passed = ratio >= 0.5
    reason = "" if passed else f"Missing expected keywords ({hits}/{len(expected_kws)} matched)"
    return passed, round(ratio, 2), reason


async def run_benchmark(
    models: list[str],
    retrieval_modes: list[Literal["hybrid", "vector", "keyword"]],
    limit: int | None = None,
) -> None:
    settings = get_settings()
    db = KnowledgeDatabase(settings.db_path)
    embedder = build_embedder()
    retriever = HybridRetriever(db, embedder)
    rag = GroundedRAGPipeline(settings, db, retriever)

    cases_path = TASK_ROOT / "evaluation" / "eval_cases.json"
    cases: list[dict[str, Any]] = json.loads(cases_path.read_text(encoding="utf-8"))
    if limit:
        cases = cases[:limit]

    rows: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []

    for model in models:
        for rmode in retrieval_modes:
            latencies: list[int] = []
            costs_usd: list[float] = []
            passed_count = 0
            citation_ok = 0

            for idx_c, case in enumerate(cases, start=1):
                req = QueryRequest(
                    question=case["question"],
                    model=model,
                    retrieval_mode=rmode,
                    auto_escalate=False,
                )
                resp = await rag.answer(req)
                resp_dict = resp.model_dump()
                passed, quality, reason = evaluate_case(case, resp_dict)
                print(f"[{model}/{rmode}] {idx_c}/{len(cases)} {case['case_id']} passed={passed} ({resp.latency_ms}ms)", flush=True)
                if passed:
                    passed_count += 1
                if resp.status == "answered" and len(resp.sources) > 0:
                    citation_ok += 1
                elif resp.status == "insufficient_evidence":
                    citation_ok += 1
                latencies.append(resp.latency_ms)
                costs_usd.append(resp.cost_usd)

                rows.append(
                    {
                        "task": "knowledge",
                        "case_id": case["case_id"],
                        "category": case["category"],
                        "model": resp.model_used,
                        "retrieval_mode": rmode,
                        "expected": case["expected_status"],
                        "actual": resp.status,
                        "quality": quality,
                        "latency_ms": resp.latency_ms,
                        "cost_usd": resp.cost_usd,
                        "cost_inr": resp.cost_inr,
                        "passed": passed,
                        "failure_reason": reason,
                    }
                )

            lat_sorted = sorted(latencies)
            p95_idx = min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))
            summaries.append(
                {
                    "model": model,
                    "retrieval_mode": rmode,
                    "total_cases": len(cases),
                    "pass_rate_pct": round(100.0 * passed_count / len(cases), 1),
                    "citation_compliance_pct": round(100.0 * citation_ok / len(cases), 1),
                    "median_latency_ms": int(statistics.median(latencies)) if latencies else 0,
                    "p95_latency_ms": lat_sorted[p95_idx] if lat_sorted else 0,
                    "avg_cost_usd": round(sum(costs_usd) / max(1, len(costs_usd)), 6),
                    "avg_cost_inr": round((sum(costs_usd) / max(1, len(costs_usd))) * settings.usd_to_inr, 4),
                    "total_cost_usd": round(sum(costs_usd), 5),
                }
            )

    csv_path = TASK_ROOT / "evaluation" / "results.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    summary_path = TASK_ROOT / "evaluation" / "summary.json"
    summary_path.write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Evaluate Task 1 Knowledge Brain across models & retrieval modes.")
    settings = get_settings()
    parser.add_argument(
        "--models",
        nargs="+",
        default=[settings.active_fast_model, settings.active_strong_model],
    )
    parser.add_argument(
        "--modes",
        nargs="+",
        default=["hybrid"],
        choices=["hybrid", "vector", "keyword"],
    )
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    asyncio.run(run_benchmark(args.models, args.modes, args.limit))
