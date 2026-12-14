# AI Coding Assistant Log (`AI_LOG.md`)

**Tool Used:** Antigravity (single assistant across the entire build, full conversation thread retained).

---

## Five Most Useful Prompts / Engineering Instructions

1. **Architecture & Single-Source-of-Truth Contract First**
   > *"Design a 3-service architecture where Task 1 (Knowledge Brain, Python) exposes a versioned REST API and Tasks 2 (strict TypeScript) and 3 (Python) consume it strictly over HTTP with zero duplicated retrieval code. Include plug-and-play `business_config.yaml` and explicit dropped features."*
   **Why it worked:** Locking the `/api/v1/query` Pydantic/Zod contract before writing downstream code prevented schema drift and kept all three folders cleanly separated by language.

2. **ACID Single-File Hybrid Store for Windows/Python 3.13 Reliability**
   > *"Build Task 1's crawl manifest, screenshot metadata, chunks, SQLite FTS5 BM25 index, and L2-normalized Float32 embeddings inside one transactional SQLite database so article updates and deletions are atomic and `python start.py` runs with zero Docker setup."*
   **Why it worked:** Eliminated sync bugs between SQL and an external vector store and guaranteed idempotent re-indexing and instant removal of deleted help articles.

3. **Auditable 20-Streak Autonomy with Permanent High-Risk Safety Locks**
   > *"Implement the 20-consecutive-unedited-draft rule in strict TypeScript by programmatically comparing normalized `generated_draft` vs. `final_sent_reply`. Reset streak to 0 and auto-revoke autonomy on any single edit or rejection, and permanently lock refunds, complaints, quotes, and project requests."*
   **Why it worked:** Turned a loose requirement ("same kind", "without changing") into deterministic, unit-tested state-machine logic that cannot accidentally auto-send a financial commitment.

4. **Approved-Baseline Scope Diff + Hard HTTP 403 Gate (Task 3)**
   > *"Ensure follow-up Meeting C diffs strictly against the latest human-APPROVED baseline (never an unapproved AI draft), flags out-of-scope requests for extra quotation, and blocks `/send` with HTTP 403 until a human reviewer approves."*
   **Why it worked:** Prevented unapproved AI suggestions from silently becoming commercial commitments and separated Phase 1 scope from Phase 2 extra quotes cleanly.

5. **End-to-End 3-Service Live Smoke Test & Evaluation Harnesses**
   > *"Write `smoke_test_e2e.py` to boot all three services, verify Task 2 and Task 3 connect to Task 1 over HTTP, confirm Meeting C diffs against approved Meeting A, verify HTTP 403 on unapproved send, and build 25-case eval runners for each task."*
   **Why it worked:** Caught real cross-service and edge-case bugs automatically instead of relying on manual spot-checks.

---

## One Case Where AI-Generated Code Was Rejected & Replaced

**What was generated:** The initial `HybridRetriever.search()` in `task1-knowledge-brain/retrieval/store.py` combined Reciprocal Rank Fusion (RRF) and raw similarity linearly:
```python
score = 0.55 * rrf_norm + 0.45 * raw_signal
```
**Why we rejected it:** When our test suite asked an unrelated question (*"What is the quantum teleportation protocol on Mars?"*), the single chunk in the test database ranked `#1` by default, giving `rrf_norm = 0.50` and a fake floor score of `0.275`—even with near-zero semantic overlap. That bypassed our `0.12` abstention threshold and caused a **false answer instead of escalating to a human expert**.

**What we replaced it with:** Signal-gated RRF (`score = raw_signal * (0.55 + 0.45 * rrf_norm)`), minimum vector similarity cutoff (`> 0.12`), and stopword filtering in both FTS5 and the embedder. Unrelated queries now drop cleanly to `0.0`, trigger `insufficient_evidence`, and open a human escalation ticket. (A second bug caught by the same test—inserting `article_images` before checkpointing the parent `articles` row, violating SQLite foreign keys—was also fixed immediately.)
