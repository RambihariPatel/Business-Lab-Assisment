from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class KnowledgeDatabase:
    """ACID SQLite store for crawl manifest, articles, screenshots, chunks, FTS5, vectors, and escalations."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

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
                CREATE TABLE IF NOT EXISTS articles (
                    id TEXT PRIMARY KEY,
                    url TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    folder TEXT NOT NULL DEFAULT '',
                    lastmod TEXT,
                    content_hash TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    raw_text TEXT NOT NULL DEFAULT '',
                    sections_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    indexed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS article_images (
                    id TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    image_url TEXT NOT NULL,
                    alt_text TEXT NOT NULL DEFAULT '',
                    surrounding_text TEXT NOT NULL DEFAULT '',
                    vision_description TEXT NOT NULL DEFAULT '',
                    ui_labels_json TEXT NOT NULL DEFAULT '[]',
                    uncertainty_notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    updated_at TEXT NOT NULL,
                    UNIQUE(article_id, image_url),
                    FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    source_type TEXT NOT NULL DEFAULT 'article',
                    title TEXT NOT NULL,
                    section_heading TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL,
                    content TEXT NOT NULL,
                    image_urls_json TEXT NOT NULL DEFAULT '[]',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    embedding_blob BLOB,
                    embedding_dim INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_chunks_active ON chunks(is_active);
                CREATE INDEX IF NOT EXISTS idx_chunks_article ON chunks(article_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    title,
                    section_heading,
                    content,
                    tokenize='porter unicode61'
                );

                CREATE TABLE IF NOT EXISTS ingestion_runs (
                    run_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    discovered INTEGER NOT NULL DEFAULT 0,
                    added INTEGER NOT NULL DEFAULT 0,
                    updated INTEGER NOT NULL DEFAULT 0,
                    unchanged INTEGER NOT NULL DEFAULT 0,
                    removed INTEGER NOT NULL DEFAULT 0,
                    failed INTEGER NOT NULL DEFAULT 0,
                    images_processed INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS escalations (
                    id TEXT PRIMARY KEY,
                    question TEXT NOT NULL,
                    context TEXT,
                    reason TEXT NOT NULL,
                    retrieved_sources_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'open',
                    expert_answer TEXT,
                    expert_name TEXT,
                    supporting_url TEXT,
                    scope TEXT NOT NULL DEFAULT 'global',
                    expires_at TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE TABLE IF NOT EXISTS knowledge_snapshots (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    active_articles INTEGER NOT NULL,
                    active_chunks INTEGER NOT NULL,
                    notes TEXT NOT NULL DEFAULT ''
                );
                """
            )

    # ------------------------------------------------------------------
    # Manifest & Articles
    # ------------------------------------------------------------------
    def get_manifest(self) -> dict[str, dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, url, lastmod, content_hash, status, attempts FROM articles"
            ).fetchall()
            return {row["url"]: dict(row) for row in rows}

    def upsert_article_record(
        self,
        *,
        article_id: str,
        url: str,
        title: str,
        category: str,
        folder: str,
        lastmod: str | None,
        content_hash: str,
        status: str,
        raw_text: str,
        sections: list[dict[str, Any]],
        attempts: int = 1,
        last_error: str | None = None,
    ) -> None:
        now = utc_now_iso()
        indexed_at = now if status == "indexed" else None
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO articles (
                    id, url, title, category, folder, lastmod, content_hash, status,
                    attempts, last_error, raw_text, sections_json, updated_at, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    title = excluded.title,
                    category = excluded.category,
                    folder = excluded.folder,
                    lastmod = excluded.lastmod,
                    content_hash = excluded.content_hash,
                    status = excluded.status,
                    attempts = excluded.attempts,
                    last_error = excluded.last_error,
                    raw_text = excluded.raw_text,
                    sections_json = excluded.sections_json,
                    updated_at = excluded.updated_at,
                    indexed_at = COALESCE(excluded.indexed_at, articles.indexed_at)
                """,
                (
                    article_id,
                    url,
                    title,
                    category,
                    folder,
                    lastmod,
                    content_hash,
                    status,
                    attempts,
                    last_error,
                    raw_text,
                    json.dumps(sections),
                    now,
                    indexed_at,
                ),
            )

    def mark_article_failed(self, article_id: str, url: str, lastmod: str | None, error: str) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            existing = conn.execute("SELECT attempts FROM articles WHERE url = ?", (url,)).fetchone()
            attempts = (existing["attempts"] + 1) if existing else 1
            conn.execute(
                """
                INSERT INTO articles (id, url, lastmod, status, attempts, last_error, updated_at)
                VALUES (?, ?, ?, 'failed', ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    status = 'failed',
                    attempts = excluded.attempts,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (article_id, url, lastmod, attempts, error[:500], now),
            )

    def deactivate_article(self, url: str) -> bool:
        """Soft-delete a removed article and purge its chunks from active search & FTS5."""
        now = utc_now_iso()
        with self.connect() as conn:
            row = conn.execute("SELECT id, status FROM articles WHERE url = ?", (url,)).fetchone()
            if not row or row["status"] == "removed":
                return False
            article_id = row["id"]
            conn.execute(
                "UPDATE articles SET status = 'removed', updated_at = ? WHERE id = ?",
                (now, article_id),
            )
            chunk_ids = [
                r["id"]
                for r in conn.execute("SELECT id FROM chunks WHERE article_id = ?", (article_id,)).fetchall()
            ]
            conn.execute("UPDATE chunks SET is_active = 0 WHERE article_id = ?", (article_id,))
            for cid in chunk_ids:
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))
            return True

    def list_articles(self, limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT a.id, a.url, a.title, a.category, a.folder, a.status, a.lastmod, a.updated_at,
                   (SELECT COUNT(*) FROM article_images i WHERE i.article_id = a.id) AS image_count,
                   (SELECT COUNT(*) FROM chunks c WHERE c.article_id = a.id AND c.is_active = 1) AS chunk_count
            FROM articles a
        """
        params: list[Any] = []
        if status:
            query += " WHERE a.status = ?"
            params.append(status)
        query += " ORDER BY a.updated_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    # ------------------------------------------------------------------
    # Images
    # ------------------------------------------------------------------
    def upsert_article_image(
        self,
        *,
        article_id: str,
        image_url: str,
        alt_text: str,
        surrounding_text: str,
        vision_description: str,
        ui_labels: list[str],
        uncertainty_notes: str,
        status: str,
    ) -> str:
        now = utc_now_iso()
        image_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{article_id}::{image_url}"))
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO article_images (
                    id, article_id, image_url, alt_text, surrounding_text,
                    vision_description, ui_labels_json, uncertainty_notes, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(article_id, image_url) DO UPDATE SET
                    alt_text = excluded.alt_text,
                    surrounding_text = excluded.surrounding_text,
                    vision_description = excluded.vision_description,
                    ui_labels_json = excluded.ui_labels_json,
                    uncertainty_notes = excluded.uncertainty_notes,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    image_id,
                    article_id,
                    image_url,
                    alt_text,
                    surrounding_text,
                    vision_description,
                    json.dumps(ui_labels),
                    uncertainty_notes,
                    status,
                    now,
                ),
            )
        return image_id

    def get_images_for_urls(self, image_urls: list[str]) -> list[dict[str, Any]]:
        if not image_urls:
            return []
        placeholders = ",".join("?" for _ in image_urls)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT i.image_url, i.vision_description, i.ui_labels_json,
                       a.url AS article_url, a.title AS article_title
                FROM article_images i
                JOIN articles a ON a.id = i.article_id
                WHERE i.image_url IN ({placeholders}) AND a.status = 'indexed'
                """,
                image_urls,
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Chunks (Idempotent Replacement + FTS5 Sync)
    # ------------------------------------------------------------------
    def replace_chunks_for_article(
        self,
        article_id: str,
        chunks: list[dict[str, Any]],
        embeddings: list[np.ndarray],
    ) -> None:
        """Atomically replace all chunks for an article so re-indexing never duplicates chunks."""
        now = utc_now_iso()
        with self.connect() as conn:
            old_ids = [
                r["id"]
                for r in conn.execute("SELECT id FROM chunks WHERE article_id = ?", (article_id,)).fetchall()
            ]
            for cid in old_ids:
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (cid,))
            conn.execute("DELETE FROM chunks WHERE article_id = ?", (article_id,))

            for idx, (chunk, emb) in enumerate(zip(chunks, embeddings)):
                chunk_id = chunk["id"]
                emb_arr = np.asarray(emb, dtype=np.float32)
                conn.execute(
                    """
                    INSERT INTO chunks (
                        id, article_id, chunk_index, source_type, title, section_heading,
                        url, content, image_urls_json, is_active, embedding_blob, embedding_dim, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        article_id,
                        idx,
                        chunk.get("source_type", "article"),
                        chunk["title"],
                        chunk.get("section_heading", ""),
                        chunk["url"],
                        chunk["content"],
                        json.dumps(chunk.get("image_urls", [])),
                        emb_arr.tobytes(),
                        int(emb_arr.shape[0]),
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO chunks_fts (chunk_id, title, section_heading, content)
                    VALUES (?, ?, ?, ?)
                    """,
                    (chunk_id, chunk["title"], chunk.get("section_heading", ""), chunk["content"]),
                )

    def fetch_active_chunks(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, article_id, chunk_index, source_type, title, section_heading,
                       url, content, image_urls_json, embedding_blob, embedding_dim
                FROM chunks
                WHERE is_active = 1
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def search_fts(self, query: str, limit: int = 20) -> list[tuple[str, float]]:
        """BM25 full-text search via SQLite FTS5. Returns list of (chunk_id, positive_score)."""
        stopwords = {
            "the", "and", "for", "with", "how", "what", "where", "when", "can", "does",
            "are", "this", "that", "from", "your", "our", "into", "about",
        }
        tokens = [
            "".join(ch for ch in word.lower() if ch.isalnum())
            for word in query.split()
        ]
        clean_tokens = [t for t in tokens if len(t) >= 3 and t not in stopwords]
        if not clean_tokens:
            return []
        fts_expr = " OR ".join(f'"{t}"' for t in clean_tokens[:16])
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT f.chunk_id, bm25(chunks_fts) AS rank
                FROM chunks_fts f
                JOIN chunks c ON c.id = f.chunk_id
                WHERE chunks_fts MATCH ? AND c.is_active = 1
                ORDER BY rank
                LIMIT ?
                """,
                (fts_expr, limit),
            ).fetchall()
            # SQLite bm25() returns more-negative numbers for better matches; convert to positive score
            results: list[tuple[str, float]] = []
            for row in rows:
                score = 1.0 / (1.0 + max(0.0, float(row["rank"]) + 10.0) / 10.0)
                results.append((row["chunk_id"], float(score)))
            return results

    # ------------------------------------------------------------------
    # Ingestion Run Tracking
    # ------------------------------------------------------------------
    def start_ingestion_run(self, mode: str, notes: str = "") -> str:
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO ingestion_runs (run_id, mode, status, started_at, notes)
                VALUES (?, ?, 'running', ?, ?)
                """,
                (run_id, mode, utc_now_iso(), notes),
            )
        return run_id

    def finish_ingestion_run(
        self,
        run_id: str,
        *,
        status: str,
        discovered: int,
        added: int,
        updated: int,
        unchanged: int,
        removed: int,
        failed: int,
        images_processed: int,
        notes: str = "",
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE ingestion_runs
                SET status = ?, finished_at = ?, discovered = ?, added = ?, updated = ?,
                    unchanged = ?, removed = ?, failed = ?, images_processed = ?, notes = ?
                WHERE run_id = ?
                """,
                (
                    status,
                    now,
                    discovered,
                    added,
                    updated,
                    unchanged,
                    removed,
                    failed,
                    images_processed,
                    notes,
                    run_id,
                ),
            )
            active_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'indexed'"
            ).fetchone()[0]
            active_chunks = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE is_active = 1"
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO knowledge_snapshots (id, created_at, active_articles, active_chunks, notes)
                VALUES (?, ?, ?, ?, ?)
                """,
                (f"snap-{uuid.uuid4().hex[:8]}", now, active_articles, active_chunks, f"After {run_id}"),
            )

    def get_status_counts(self) -> dict[str, Any]:
        with self.connect() as conn:
            total_articles = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            active_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'indexed'"
            ).fetchone()[0]
            removed_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'removed'"
            ).fetchone()[0]
            failed_articles = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE status = 'failed'"
            ).fetchone()[0]
            active_chunks = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE is_active = 1"
            ).fetchone()[0]
            processed_images = conn.execute(
                "SELECT COUNT(*) FROM article_images WHERE status = 'processed'"
            ).fetchone()[0]
            active_expert_records = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE is_active = 1 AND source_type = 'expert'"
            ).fetchone()[0]
            open_escalations = conn.execute(
                "SELECT COUNT(*) FROM escalations WHERE status = 'open'"
            ).fetchone()[0]
            latest_run_row = conn.execute(
                "SELECT * FROM ingestion_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            return {
                "total_articles": total_articles,
                "active_articles": active_articles,
                "removed_articles": removed_articles,
                "failed_articles": failed_articles,
                "active_chunks": active_chunks,
                "processed_images": processed_images,
                "active_expert_records": active_expert_records,
                "open_escalations": open_escalations,
                "latest_run": dict(latest_run_row) if latest_run_row else None,
            }

    # ------------------------------------------------------------------
    # Escalations & Expert Memory
    # ------------------------------------------------------------------
    def create_escalation(
        self,
        *,
        question: str,
        context: str | None,
        reason: str,
        retrieved_sources: list[dict[str, Any]],
    ) -> dict[str, Any]:
        esc_id = f"esc-{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO escalations (
                    id, question, context, reason, retrieved_sources_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'open', ?)
                """,
                (esc_id, question, context, reason, json.dumps(retrieved_sources), now),
            )
            row = conn.execute("SELECT * FROM escalations WHERE id = ?", (esc_id,)).fetchone()
            return dict(row)

    def list_escalations(self, status: str | None = None) -> list[dict[str, Any]]:
        self._expire_old_expert_answers()
        with self.connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM escalations WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM escalations ORDER BY created_at DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_escalation(self, escalation_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (escalation_id,)
            ).fetchone()
            return dict(row) if row else None

    def resolve_escalation(
        self,
        escalation_id: str,
        *,
        expert_answer: str,
        expert_name: str,
        supporting_url: str | None,
        scope: str,
        expires_in_days: int | None,
        embedding: np.ndarray | None,
    ) -> dict[str, Any] | None:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        expires_at = (
            (now + timedelta(days=expires_in_days)).isoformat()
            if expires_in_days is not None
            else None
        )
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (escalation_id,)
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE escalations
                SET status = 'resolved', expert_answer = ?, expert_name = ?,
                    supporting_url = ?, scope = ?, expires_at = ?, resolved_at = ?
                WHERE id = ?
                """,
                (
                    expert_answer,
                    expert_name,
                    supporting_url,
                    scope,
                    expires_at,
                    now_iso,
                    escalation_id,
                ),
            )
            # Only global expert answers flow back into shared retrieval memory
            if scope == "global" and embedding is not None:
                chunk_id = f"expert-{escalation_id}"
                emb_arr = np.asarray(embedding, dtype=np.float32)
                content = (
                    f"Verified Expert Q&A (by {expert_name}):\n"
                    f"Question: {row['question']}\n"
                    f"Approved Answer: {expert_answer}"
                )
                url = supporting_url or f"expert://escalations/{escalation_id}"
                conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (chunk_id,))
                conn.execute(
                    """
                    INSERT INTO chunks (
                        id, article_id, chunk_index, source_type, title, section_heading,
                        url, content, image_urls_json, is_active, embedding_blob, embedding_dim, created_at
                    ) VALUES (?, ?, 0, 'expert', ?, 'Expert Approved Answer', ?, ?, '[]', 1, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        f"expert-{escalation_id}",
                        f"Expert Answer: {row['question'][:90]}",
                        url,
                        content,
                        emb_arr.tobytes(),
                        int(emb_arr.shape[0]),
                        now_iso,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO chunks_fts (chunk_id, title, section_heading, content)
                    VALUES (?, ?, 'Expert Approved Answer', ?)
                    """,
                    (chunk_id, f"Expert Answer: {row['question'][:90]}", content),
                )
            updated = conn.execute(
                "SELECT * FROM escalations WHERE id = ?", (escalation_id,)
            ).fetchone()
            return dict(updated)

    def _expire_old_expert_answers(self) -> None:
        now_iso = utc_now_iso()
        with self.connect() as conn:
            expired = conn.execute(
                """
                SELECT id FROM escalations
                WHERE status = 'resolved' AND expires_at IS NOT NULL AND expires_at < ?
                """,
                (now_iso,),
            ).fetchall()
            for row in expired:
                esc_id = row["id"]
                chunk_id = f"expert-{esc_id}"
                conn.execute("UPDATE escalations SET status = 'expired' WHERE id = ?", (esc_id,))
                conn.execute("UPDATE chunks SET is_active = 0 WHERE id = ?", (chunk_id,))
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id = ?", (chunk_id,))
