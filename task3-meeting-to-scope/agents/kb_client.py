from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx

from app.schemas import KBCitation


@dataclass
class KBQueryResult:
    available: bool
    status: str = "insufficient_evidence"
    answer: str = ""
    needs_human: bool = True
    confidence: float = 0.0
    citations: list[KBCitation] = field(default_factory=list)
    error: str | None = None


class Task1KnowledgeClient:
    """
    Async HTTP client calling Task 1 (Knowledge Brain API).
    Task 3 FeasibilityAgent uses this client exclusively and never duplicates Task 1 logic.
    """

    def __init__(self, base_url: str, api_key: str, timeout_seconds: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    async def check_health(self) -> tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(f"{self.base_url}/api/v1/health")
                if resp.status_code == 200:
                    data = resp.json()
                    return True, f"{data.get('active_articles', 0)} articles / {data.get('active_chunks', 0)} chunks online"
                return False, f"HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)

    async def query(self, question: str, *, context: str | None = None) -> KBQueryResult:
        delay = 0.4
        last_err = "Knowledge Brain unreachable"
        for attempt in range(1, 4):
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    resp = await client.post(
                        f"{self.base_url}/api/v1/query",
                        headers={"X-API-Key": self.api_key},
                        json={
                            "question": question,
                            "context": context,
                            "top_k": 5,
                            "retrieval_mode": "hybrid",
                            "include_images": True,
                            "auto_escalate": False,
                        },
                    )
                if resp.status_code >= 500 and attempt < 3:
                    await asyncio.sleep(delay)
                    delay *= 2
                    continue
                if resp.status_code != 200:
                    return KBQueryResult(available=False, error=f"HTTP {resp.status_code}")

                data = resp.json()
                citations = [
                    KBCitation(
                        title=s.get("title", ""),
                        url=s.get("url", ""),
                        section=s.get("section", ""),
                        relevance=float(s.get("relevance", 0.0)),
                    )
                    for s in data.get("sources", [])
                ]
                return KBQueryResult(
                    available=True,
                    status=data.get("status", "insufficient_evidence"),
                    answer=data.get("answer", ""),
                    needs_human=bool(data.get("needs_human", False)),
                    confidence=float(data.get("confidence", 0.0)),
                    citations=citations,
                )
            except Exception as exc:
                last_err = str(exc)
                if attempt < 3:
                    await asyncio.sleep(delay)
                    delay *= 2

        return KBQueryResult(available=False, error=last_err)
