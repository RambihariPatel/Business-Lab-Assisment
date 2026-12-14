from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

import numpy as np

from app.database import KnowledgeDatabase
from retrieval.embeddings import Embedder


@dataclass
class RetrievedChunk:
    chunk_id: str
    article_id: str
    source_type: Literal["article", "image", "expert"]
    title: str
    section_heading: str
    url: str
    content: str
    image_urls: list[str]
    score: float


class HybridRetriever:
    """
    Hybrid retrieval engine combining:
    - Exact dense cosine similarity (NumPy matrix over SQLite-stored float32 vectors)
    - BM25 full-text search (SQLite FTS5)
    - Reciprocal Rank Fusion (RRF) for hybrid ranking

    Supports mode='vector' | 'keyword' | 'hybrid' so retrieval strategies can be directly benchmarked.
    """

    def __init__(self, db: KnowledgeDatabase, embedder: Embedder) -> None:
        self.db = db
        self.embedder = embedder

    def search(
        self,
        query: str,
        *,
        top_k: int = 6,
        mode: Literal["hybrid", "vector", "keyword"] = "hybrid",
        include_images: bool = True,
    ) -> list[RetrievedChunk]:
        active_rows = self.db.fetch_active_chunks()
        if not active_rows:
            return []

        if not include_images:
            active_rows = [r for r in active_rows if r["source_type"] != "image"]
            if not active_rows:
                return []

        row_by_id = {r["id"]: r for r in active_rows}

        # 1. Dense vector search
        vector_ranks: dict[str, tuple[int, float]] = {}
        if mode in {"vector", "hybrid"}:
            q_vec = self.embedder.embed_query(query)
            valid_rows = [
                r for r in active_rows if r["embedding_blob"] and r["embedding_dim"] == self.embedder.dim
            ]
            if valid_rows:
                mat = np.vstack(
                    [
                        np.frombuffer(r["embedding_blob"], dtype=np.float32)
                        for r in valid_rows
                    ]
                )
                sims = mat @ q_vec
                order = np.argsort(-sims)[: max(top_k * 4, 24)]
                for rank_idx, idx in enumerate(order, start=1):
                    sim = float(sims[int(idx)])
                    if sim > 0.12:
                        cid = valid_rows[int(idx)]["id"]
                        vector_ranks[cid] = (rank_idx, sim)

        # 2. BM25 keyword search via FTS5
        fts_ranks: dict[str, tuple[int, float]] = {}
        if mode in {"keyword", "hybrid"}:
            fts_hits = self.db.search_fts(query, limit=max(top_k * 4, 24))
            rank_idx = 1
            for cid, bm25_score in fts_hits:
                if cid in row_by_id:
                    fts_ranks[cid] = (rank_idx, bm25_score)
                    rank_idx += 1

        # 3. Combine scores based on requested retrieval mode
        candidate_ids = set(vector_ranks.keys()) | set(fts_ranks.keys())
        scored: list[tuple[str, float]] = []
        rrf_k = 40.0

        for cid in candidate_ids:
            row = row_by_id[cid]
            if mode == "vector":
                score = vector_ranks.get(cid, (999, 0.0))[1]
            elif mode == "keyword":
                score = fts_ranks.get(cid, (999, 0.0))[1]
            else:
                v_rank, v_sim = vector_ranks.get(cid, (0, 0.0))
                f_rank, f_score = fts_ranks.get(cid, (0, 0.0))
                rrf = (1.0 / (rrf_k + v_rank) if v_rank else 0.0) + (
                    1.0 / (rrf_k + f_rank) if f_rank else 0.0
                )
                # Gate RRF by real semantic/lexical signal so unrelated queries never score high
                max_rrf = 2.0 / (rrf_k + 1.0)
                rrf_norm = min(1.0, rrf / max_rrf)
                raw_signal = max(v_sim, f_score * 0.9)
                score = raw_signal * (0.55 + 0.45 * rrf_norm)

            # Slight boost for verified expert answers when relevant
            if row["source_type"] == "expert" and score > 0.25:
                score = min(1.0, score + 0.08)

            scored.append((cid, round(float(score), 4)))

        scored.sort(key=lambda item: item[1], reverse=True)
        results: list[RetrievedChunk] = []
        for cid, score in scored[:top_k]:
            row = row_by_id[cid]
            results.append(
                RetrievedChunk(
                    chunk_id=row["id"],
                    article_id=row["article_id"],
                    source_type=row["source_type"],
                    title=row["title"],
                    section_heading=row["section_heading"],
                    url=row["url"],
                    content=row["content"],
                    image_urls=json.loads(row["image_urls_json"] or "[]"),
                    score=score,
                )
            )
        return results
