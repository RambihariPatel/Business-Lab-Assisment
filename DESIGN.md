# System Design — AI Tech Consultant

## 1. The Business Problem in Plain English

A small software agency that used to charge $2,000 for a website customization now competes with founders who can generate code for $200/month using AI coding assistants. To pay the same engineering salaries, the agency must handle **10–20× more client engagements**.

Writing code is no longer the bottleneck. Three non-coding workflows are:
1. **Product lookup:** Support staff waste hours hunting through hundreds of changing help-center articles and UI screenshots.
2. **Inbox support:** Every email requires reading context, checking product facts, writing a safe reply in the company voice, and remembering follow-ups.
3. **Scoping & proposals:** Converting a 45-minute client call into a Scope of Work (SOW), developer hour estimate, and proposal takes days—and scope quietly creeps after follow-up calls.

**Core design rule:** Build **one shared Knowledge Brain API (Task 1)** and make both the **Inbox Agent (Task 2)** and **Meeting-to-Scope Team (Task 3)** consume it strictly over HTTP. Neither downstream app duplicates crawling, chunking, or vector storage. When a help article updates or a human expert resolves an escalation, both downstream systems reflect the new truth immediately.

---

## 2. Architecture Diagram

```mermaid
flowchart LR
    CFG["business_config.yaml\n(Sitemap, Tone, Policies, Rate)"] -.-> T1
    CFG -.-> T2
    CFG -.-> T3

    subgraph T1["Task 1: Knowledge Brain (Python · FastAPI :8001)"]
        SM["Sitemap XML & Diff"] --> CR["Polite Resumable Crawler\n(Semaphore, Backoff, robots.txt)"]
        CR --> PA["HTML Parser + Claude Vision\n(Screenshots + UI Labels)"]
        PA --> DB1["SQLite ACID Store\n(Manifest, FTS5 BM25, Float32 Vectors)"]
        DB1 --> RAG["Hybrid RRF Retriever + Claude RAG\n(XML Delimiters, Verified Citations)"]
        RAG --> ESC["Escalation Queue & Expiring Expert Memory"]
        SCH["Daily APScheduler Job"] --> SM
    end

    subgraph T2["Task 2: Inbox Agent (Strict TypeScript · Node.js :3000)"]
        INB["55-Email Dataset & Queue\n(30 Inbox / 25 Held-Out Eval)"] --> AGT["Claude Tool-Calling Agent\n(Zod Schemas + Policy Guardrails)"]
        AGT --> KC2["Typed KnowledgeBrainClient"]
        AGT --> REV["Human Review UI\n(Approve / Edit / Reject / Escalate)"]
        REV --> AUT["20-Streak Autonomy State Machine\n+ Hard High-Risk Locks"]
        REV --> LRN["Versioned Prompt Reflection\n& 1-Click Rollback"]
    end

    subgraph T3["Task 3: Meeting to Scope (Python · FastAPI :8003)"]
        MTG["3 Role-Played Transcripts\n(A, B, Follow-up C)"] --> AN["1. Transcript Analyst\n(Map-Reduce Long Context)"]
        AN --> FE["2. Feasibility Agent"]
        FE --> SC["3. Scope Architect + 4. Estimator\n(Low/Likely/High + Config ROI)"]
        SC --> PR["5. Proposal + Approved-Baseline Diff Agent"]
        PR --> GATE["Hard Human Approval Gate\n(Blocks Unapproved Send: HTTP 403)"]
    end

    KC2 -- "HTTP POST /api/v1/query" --> RAG
    FE -- "HTTP POST /api/v1/query" --> RAG
```

---

## 3. Features We Built — and Why

### Plug-and-Play Multi-Business Configuration (`business_config.yaml`)
- **Why:** The brief requires a system any software/service business can adopt, not a one-off Brilliant Directories bot.
- **What:** Sitemap URL, brand voice, permanently human-gated email categories, escalation keywords, consulting hourly rate, currency, and contingency percentage all live in one YAML config read by all three services.

### Task 1: Knowledge Brain (Python, FastAPI)
- **Polite, resumable sitemap crawler:** Parses `<urlset>` and nested `<sitemapindex>`, deduplicates URLs, respects `robots.txt`, bounds concurrency (`asyncio.Semaphore(4)`), delays `0.5s` between requests, retries only transient `429/5xx` errors with exponential backoff, and checkpoints each page in SQLite (`fetched` → `indexed` or `failed`) so an interrupted crawl resumes without losing work or duplicating chunks.
- **Multimodal screenshot understanding:** Extracts relevant screenshots alongside their surrounding paragraph and section heading. Claude Vision extracts visible UI labels, menus, and buttons while explicitly recording blurry/cropped areas in `uncertainty_notes` instead of hallucinating labels.
- **Single-file ACID Hybrid Store (SQLite + FTS5 + NumPy Float32 Vectors):** Stores manifest, chunks, BM25 full-text index, and L2-normalized dense embeddings in one transactional SQLite file. Updating or removing an article atomically updates both lexical and vector search—eliminating sync drift between a relational DB and an external vector store.
- **Grounding, abstention & expiring expert memory:** Evidence is wrapped in XML tags (`<evidence>`) to neutralize prompt injection embedded in web pages. Cited URLs are verified programmatically against retrieved chunks. When evidence is missing, Task 1 abstains (`insufficient_evidence`) and opens a human escalation ticket. Resolved answers carry a `scope` (`global` vs. `customer_specific`) and optional `expires_in_days` so temporary workarounds do not corrupt product truth permanently.

### Task 2: Inbox Agent (Strict TypeScript, Node.js)
- **Zero-native-build persistence (`node:sqlite`):** Uses Node's built-in `DatabaseSync` with strict TypeScript (`"strict": true`, `"noUncheckedIndexedAccess": true`, Zod end-to-end) so startup works reliably on Windows/macOS/Linux without C++ addon compilation.
- **Tool-calling Task 1 client with safe degradation:** Calls `POST /api/v1/query` with timeout and exponential retries. If Task 1 is unreachable, Task 2 surfaces a clear red banner, logs a policy warning, blocks auto-sending, and drafts a safe specialist-handoff message instead of inventing product steps.
- **Auditable 20-consecutive-unedited rule + hard safety locks:** "Same kind" is the email category; "without changing" is verified programmatically by comparing normalized `generated_draft` against `final_sent_reply`. Reaching 20 exact unedited approvals unlocks autonomy for `how_to`, `troubleshooting`, or `follow_up`. Any single edit, rejection, or policy flag resets the streak to `0` and immediately **revokes autonomy** with an audit trail. High-risk categories (`refund_cancellation`, `complaint`, `quote_request`, `project_request`) remain **permanently human-gated** even after 20+ approvals.
- **Measurable, reversible self-improvement:** Human edits and correction reasons feed a Reflection workflow that drafts a versioned guideline candidate (`v2`, `v3`, ...). Teams test it before activating and can roll back to any prior version in one click.
- **Idempotent send protection:** `sent_log` keys on `email_id`, preventing duplicate customer emails if a retry occurs.

### Task 3: Meeting to Scope of Work (Python, FastAPI)
- **5 focused agents with strict Pydantic handoffs:** Each stage does one job (`TranscriptAnalyst` → `FeasibilityAgent` → `ScopeArchitect` → `EstimationAgent` → `Proposal & Diff Agent`), keeping outputs inspectable and easy to debug.
- **Long-transcript map-reduce chunking:** Splits long meetings into overlapping speaker-preserving windows so exact speaker names, timestamps, and verbatim quotes survive into every requirement record.
- **Configuration-first ROI callout:** Before estimating custom engineering, `FeasibilityAgent` asks Task 1 whether Brilliant Directories already supports the request. Built-in settings (`existing_setting`) are estimated as low-hour configuration tasks, and the proposal explicitly quantifies custom engineering hours saved—a feature consulting founders immediately pay for.
- **Deterministic commercial arithmetic:** Claude estimates task hours (`low`, `likely`, `high`), while Python computes totals, contingency (15%), and dollar/INR pricing so the LLM never makes math errors.
- **Approved-baseline diff & hard HTTP 403 approval gate:** Follow-up meetings (Meeting C) can ONLY diff against the latest **human-approved baseline** (never an unapproved AI draft). Unapproved revisions return `HTTP 403` if someone attempts to send them to the client.

---

## 4. Features We Deliberately Dropped — and Why

| Dropped Feature | Why We Dropped It |
|---|---|
| **Live Gmail/IMAP OAuth & live Zoom bot** | OAuth credentials break offline evaluation and hidden test runs. A deterministic simulated inbox (55 emails) + verbatim transcript library makes testing 100% reproducible. |
| **PostgreSQL + pgvector / Docker Compose** | Requires Docker daemon setup before first run. Single-file SQLite + FTS5 + NumPy handles 10,000+ chunks in <2ms locally with zero infrastructure and true one-command startup (`python start.py`). |
| **Knowledge Graph DB (Neo4j)** | Help-center articles have a clean 3-level hierarchy (`category > folder > article`). Storing hierarchy in SQLite metadata + hybrid BM25/vector search delivers high recall without graph-maintenance overhead. |
| **Automatic LLM fine-tuning on every email** | Expensive, slow, opaque, and impossible to roll back cleanly. Versioned prompt guidelines (`v1`, `v2`, ...) with regression checks and 1-click rollback give transparent, auditable improvement. |
| **Automated email sending without guardrails** | Auto-sending refunds, legal threats, or quotes creates severe liability even after 20 good drafts. Permanent category locks eliminate catastrophic commercial mistakes. |

---

## 5. Model Routing Strategy

Claude sits at the center of all three tasks, with **role-based model routing** designed to balance quality, speed, and cost:
- **Fast tier (`claude-haiku-4-5-20251001`):** High-volume, well-bounded tasks — Task 1 screenshot extraction & standard RAG synthesis, Task 2 email classification & how-to drafting, and Task 3 map-reduce transcript extraction & per-requirement feasibility classification.
- **Strong tier (`claude-sonnet-4-5-20250929`):** Complex multi-constraint reasoning — Task 2 prompt-reflection synthesis from human edits, and Task 3 Scope of Work synthesis, Low/Likely/High hour estimation, and approved-baseline scope diffing.

Every model choice is benchmarked head-to-head across 25 evaluation cases per task (see `EVALS.md`).

---

## 6. What Breaks Today & What We Would Build Next

### Known Limitations (Honest Assessment)
1. **Hash/FTS5 lexical sensitivity without neural embeddings:** Our zero-network `SubwordHashEmbedder` + SQLite FTS5 hybrid retriever is sub-millisecond and catches exact UI terms and typos well, but purely conceptual paraphrases with zero shared stems (e.g., asking *"stop recurring billing"* when an article only says *"cancel subscription"*) have lower recall than a neural embedding model like Voyage or BGE.
2. **Full sitemap vision cost:** Running Claude Vision on every screenshot across 700+ Brilliant Directories articles in one pass incurs noticeable API cost and latency, so ingestion defaults to `max_images_per_article=2–3` and incremental daily diffs.
3. **Offline heuristic fallback limitations:** When `ANTHROPIC_API_KEY` is unset, Tasks 2 and 3 fall back to deterministic keyword heuristics so tests run without keys; real unseen phrasing requires Claude enabled.
4. **Single-machine SQLite concurrency:** Works great for an agency of 5–20 consultants, but high-concurrency multi-tenant SaaS deployment would migrate SQLite to PostgreSQL + `pgvector`.

### Next Steps (Post-Capstone Roadmap)
1. Plug in `BAAI/bge-small-en-v1.5` (via `fastembed`) or Voyage AI embeddings behind the existing `Embedder` protocol for stronger semantic paraphrase recall.
2. Add Gmail/HelpScout webhook adapters and Zoom/Fireflies transcript webhooks on top of the existing Task 2 and Task 3 REST APIs.
3. Add automated post-send quality sampling (spot-checking 10% of autonomously sent emails) to detect silent drift after a category unlocks autonomy.
