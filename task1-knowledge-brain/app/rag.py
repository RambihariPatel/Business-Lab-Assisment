from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import anthropic
import httpx
import yaml

from app.config import TASK_ROOT, Settings, estimate_cost_usd
from app.database import KnowledgeDatabase
from app.schemas import ImageReference, QueryRequest, QueryResponse, SourceCitation
from retrieval.store import HybridRetriever, RetrievedChunk


def _load_rag_prompt(product_name: str) -> tuple[str, str]:
    prompt_path = TASK_ROOT / "prompts" / "v1.yaml"
    with prompt_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    version = str(data.get("version", "v1"))
    template = str(data["rag_system_prompt"]).format(product_name=product_name)
    return version, template


_RAG_TOOL = {
    "name": "deliver_grounded_answer",
    "description": "Return a grounded answer strictly backed by retrieved evidence, or abstain if evidence is insufficient.",
    "input_schema": {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": ["answered", "insufficient_evidence"],
                "description": "Set to insufficient_evidence if the provided evidence does not answer the question.",
            },
            "answer": {
                "type": "string",
                "description": "Clear, grounded answer based only on the evidence, or a polite explanation of what information is missing.",
            },
            "cited_urls": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Exact article URLs from <evidence> that directly support the answer.",
            },
            "confidence": {
                "type": "number",
                "minimum": 0.0,
                "maximum": 1.0,
                "description": "Calibrated confidence in [0, 1] based on how directly the evidence answers the question.",
            },
            "reasoning": {
                "type": "string",
                "description": "Short 1-2 sentence explanation of how the evidence supports the answer or why human help is needed.",
            },
        },
        "required": ["status", "answer", "cited_urls", "confidence", "reasoning"],
    },
}


class GroundedRAGPipeline:
    """Retrieves hybrid text + screenshot + expert chunks and answers via Claude with strict citations & escalation."""

    def __init__(
        self,
        settings: Settings,
        db: KnowledgeDatabase,
        retriever: HybridRetriever,
    ) -> None:
        self.settings = settings
        self.db = db
        self.retriever = retriever
        self.prompt_version, self.system_prompt = _load_rag_prompt(settings.business.product_name)
        self._client = (
            anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
            if settings.anthropic_api_key
            else None
        )

    def _build_evidence_xml(self, chunks: list[RetrievedChunk]) -> str:
        blocks: list[str] = []
        for idx, ch in enumerate(chunks[:4], start=1):
            blocks.append(
                f"<chunk id='{idx}'>\n"
                f"  <source_type>{ch.source_type}</source_type>\n"
                f"  <title>{ch.title}</title>\n"
                f"  <section>{ch.section_heading}</section>\n"
                f"  <url>{ch.url}</url>\n"
                f"  <relevance>{ch.score:.3f}</relevance>\n"
                f"  <content>{ch.content[:750]}</content>\n"
                f"</chunk>"
            )
        return "<evidence>\n" + "\n".join(blocks) + "\n</evidence>"

    def _collect_image_refs(self, chunks: list[RetrievedChunk]) -> list[ImageReference]:
        urls: list[str] = []
        for ch in chunks:
            for u in ch.image_urls:
                if u not in urls:
                    urls.append(u)
        rows = self.db.get_images_for_urls(urls[:6])
        refs: list[ImageReference] = []
        for row in rows:
            refs.append(
                ImageReference(
                    image_url=row["image_url"],
                    article_url=row["article_url"],
                    article_title=row["article_title"],
                    description=row["vision_description"],
                    ui_labels=json.loads(row["ui_labels_json"] or "[]"),
                )
            )
        return refs

    async def _call_claude_with_retries(
        self, model: str, user_payload: str, max_retries: int = 3
    ) -> anthropic.types.Message:
        assert self._client is not None
        delay = 1.0
        last_exc: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                return await self._client.messages.create(
                    model=model,
                    max_tokens=900,
                    temperature=0.0,
                    system=self.system_prompt,
                    tools=[_RAG_TOOL],  # type: ignore[list-item]
                    tool_choice={"type": "tool", "name": "deliver_grounded_answer"},  # type: ignore[arg-type]
                    messages=[{"role": "user", "content": user_payload}],
                )
            except (anthropic.APITimeoutError, anthropic.RateLimitError, anthropic.InternalServerError) as exc:
                last_exc = exc
                if attempt < max_retries:
                    await asyncio.sleep(delay)
                    delay *= 2.0
        assert last_exc is not None
        raise last_exc

    async def _call_groq_with_retries(
        self, model: str, user_payload: str, max_retries: int = 6
    ) -> tuple[dict[str, Any], int, int]:
        json_instruction = (
            "\n\nRespond ONLY with valid JSON matching this exact schema:\n"
            '{"status": "answered" | "insufficient_evidence", '
            '"answer": "string", '
            '"cited_urls": ["exact url from <evidence>"], '
            '"confidence": 0.0_to_1.0, '
            '"reasoning": "short 1-2 sentence justification"}'
        )
        delay = 5.0
        last_exc: Exception | None = None
        use_json_mode = True
        for attempt in range(1, max_retries + 1):
            try:
                req_body: dict[str, Any] = {
                    "model": model,
                    "temperature": 0.0,
                    "max_tokens": 1200,
                    "messages": [
                        {"role": "system", "content": self.system_prompt + json_instruction},
                        {"role": "user", "content": user_payload},
                    ],
                }
                if "gpt-oss" in model:
                    req_body["reasoning_effort"] = "low"
                if use_json_mode:
                    req_body["response_format"] = {"type": "json_object"}
                async with httpx.AsyncClient(timeout=45.0) as client:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {self.settings.groq_api_key}",
                            "Content-Type": "application/json",
                        },
                        json=req_body,
                    )
                if resp.status_code == 400 and use_json_mode and "json_validate_failed" in resp.text:
                    use_json_mode = False
                    continue
                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("retry-after", "0") or 0)
                    wait_s = max(retry_after + 1.0, delay)
                    if attempt < max_retries:
                        await asyncio.sleep(min(wait_s, 35.0))
                        delay = min(delay * 1.6, 25.0)
                        continue
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise httpx.HTTPStatusError(
                        f"Groq transient HTTP {resp.status_code}: {resp.text[:200]}",
                        request=resp.request,
                        response=resp,
                    )
                resp.raise_for_status()
                body = resp.json()
                raw_text = body["choices"][0]["message"]["content"] or "{}"
                match = re.search(r"\{.*\}", raw_text, flags=re.DOTALL)
                parsed_json = json.loads(match.group(0) if match else raw_text)
                usage = body.get("usage", {})
                return (
                    parsed_json,
                    int(usage.get("prompt_tokens", 0)),
                    int(usage.get("completion_tokens", 0)),
                )
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries:
                    await asyncio.sleep(min(delay, 25.0))
                    delay = min(delay * 1.6, 25.0)
        assert last_exc is not None
        raise last_exc

    async def answer(self, req: QueryRequest) -> QueryResponse:
        t0 = time.perf_counter()
        self.db._expire_old_expert_answers()

        chunks = self.retriever.search(
            req.question,
            top_k=req.top_k,
            mode=req.retrieval_mode,
            include_images=req.include_images,
        )

        # Immediate abstention if retrieval found nothing relevant
        if not chunks or chunks[0].score < 0.12:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            esc_id = None
            if req.auto_escalate:
                esc = self.db.create_escalation(
                    question=req.question,
                    context=req.context,
                    reason="No relevant help-center articles or screenshots matched the question.",
                    retrieved_sources=[],
                )
                esc_id = esc["id"]
            return QueryResponse(
                answer=(
                    "I don't have enough documented evidence in the Knowledge Brain to answer this accurately. "
                    "I've escalated this question to a human expert so they can provide a verified answer."
                ),
                status="insufficient_evidence",
                sources=[],
                image_references=[],
                confidence=0.0,
                needs_human=True,
                escalation_id=esc_id,
                reasoning="Top retrieval score below minimum relevance threshold.",
                model_used=req.model or self.settings.claude_fast_model,
                prompt_version=self.prompt_version,
                retrieval_mode=req.retrieval_mode,
                latency_ms=latency_ms,
            )

        selected_model = req.model or self.settings.active_fast_model
        chunk_by_url = {ch.url: ch for ch in chunks}
        all_citations = [
            SourceCitation(
                article_id=ch.article_id,
                title=ch.title,
                url=ch.url,
                section=ch.section_heading,
                snippet=ch.content[:280],
                source_type=ch.source_type,
                relevance=ch.score,
            )
            for ch in chunks
        ]

        # Deterministic offline fallback when neither ANTHROPIC_API_KEY nor GROQ_API_KEY is configured
        if self._client is None and not self.settings.groq_api_key:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            top = chunks[0]
            return QueryResponse(
                answer=(
                    f"[Offline Retrieval Preview — configure ANTHROPIC_API_KEY or GROQ_API_KEY for LLM synthesis]\n\n"
                    f"Most relevant section from '{top.title}':\n{top.content[:650]}"
                ),
                status="answered",
                sources=all_citations[:3],
                image_references=self._collect_image_refs(chunks[:3]) if req.include_images else [],
                confidence=round(min(0.95, top.score), 2),
                needs_human=False,
                reasoning="Returned top hybrid retrieval match in offline mode.",
                model_used="offline-retrieval-only",
                prompt_version=self.prompt_version,
                retrieval_mode=req.retrieval_mode,
                latency_ms=latency_ms,
            )

        evidence_xml = self._build_evidence_xml(chunks)
        context_block = f"\n<additional_context>{req.context}</additional_context>" if req.context else ""
        user_payload = (
            f"{evidence_xml}\n"
            f"<user_question>{req.question}</user_question>"
            f"{context_block}\n\n"
            "Use ONLY facts from <evidence>. If evidence does not clearly answer the question, set status='insufficient_evidence'."
        )

        payload: dict[str, Any] = {}
        if self._client is not None:
            msg = await self._call_claude_with_retries(selected_model, user_payload)
            for block in msg.content:
                if block.type == "tool_use" and block.name == "deliver_grounded_answer":
                    payload = dict(block.input)  # type: ignore[arg-type]
                    break
            in_tok = int(msg.usage.input_tokens)
            out_tok = int(msg.usage.output_tokens)
        else:
            payload, in_tok, out_tok = await self._call_groq_with_retries(selected_model, user_payload)

        status = str(payload.get("status", "insufficient_evidence"))
        if status not in {"answered", "insufficient_evidence"}:
            status = "insufficient_evidence"
        answer_text = str(payload.get("answer", "")).strip() or "Insufficient evidence to answer safely."
        confidence = float(payload.get("confidence", 0.0))
        confidence = max(0.0, min(1.0, round(confidence, 3)))
        reasoning = str(payload.get("reasoning", "")).strip()

        # Verify cited URLs actually exist in retrieved evidence (prevent hallucinated citations)
        cited_urls = [
            str(u).strip() for u in payload.get("cited_urls", []) if str(u).strip() in chunk_by_url
        ]
        if status == "answered" and not cited_urls:
            # Grounding safeguard: if model answered without citing any retrieved source, downgrade
            status = "insufficient_evidence"
            confidence = min(confidence, 0.35)
            reasoning = f"{reasoning} (Auto-downgraded: no valid retrieved citation attached.)".strip()

        final_sources: list[SourceCitation] = []
        seen_urls: set[str] = set()
        for url in cited_urls:
            if url not in seen_urls:
                seen_urls.add(url)
                ch = chunk_by_url[url]
                final_sources.append(
                    SourceCitation(
                        article_id=ch.article_id,
                        title=ch.title,
                        url=ch.url,
                        section=ch.section_heading,
                        snippet=ch.content[:280],
                        source_type=ch.source_type,
                        relevance=ch.score,
                    )
                )

        needs_human = status == "insufficient_evidence" or confidence < 0.45
        esc_id: str | None = None
        if needs_human and req.auto_escalate:
            esc = self.db.create_escalation(
                question=req.question,
                context=req.context,
                reason=reasoning or "Model determined retrieved evidence was insufficient.",
                retrieved_sources=[s.model_dump() for s in all_citations[:4]],
            )
            esc_id = esc["id"]

        cost_usd = estimate_cost_usd(selected_model, in_tok, out_tok)
        cost_inr = round(cost_usd * self.settings.usd_to_inr, 4)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        cited_chunks = [chunk_by_url[u] for u in cited_urls] if cited_urls else chunks[:2]
        img_refs = self._collect_image_refs(cited_chunks) if req.include_images else []

        return QueryResponse(
            answer=answer_text,
            status="answered" if status == "answered" and not needs_human else "insufficient_evidence",
            sources=final_sources if final_sources else all_citations[:2],
            image_references=img_refs,
            confidence=confidence,
            needs_human=needs_human,
            escalation_id=esc_id,
            reasoning=reasoning,
            model_used=selected_model,
            prompt_version=self.prompt_version,
            retrieval_mode=req.retrieval_mode,
            latency_ms=latency_ms,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost_usd,
            cost_inr=cost_inr,
        )
