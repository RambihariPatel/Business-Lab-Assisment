# Evaluation Report (`EVALS.md`)

All evaluation suites are automated, reproducible, and backed by frozen datasets of **25 test cases per task (75 total)** plus raw CSV logs:
- Task 1: `task1-knowledge-brain/evaluation/eval_cases.json` → `results.csv`
- Task 2: `task2-inbox-agent/data/emails_dataset.json` (25 held-out `split="eval"` emails out of 55 total) → `src/evaluation/results.csv`
- Task 3: `task3-meeting-to-scope/evaluation/eval_cases.json` → `evaluation/results.csv`

> **Transparency Note:** The measurements below were executed against the real crawled Brilliant Directories corpus (`40/1,560` sample articles indexed via `support.brilliantdirectories.com/support/sitemap.xml`) and live cross-service HTTP calls between Tasks 1, 2, and 3. Because `ANTHROPIC_API_KEY` is not yet set in `.env` on this machine, live **Claude Haiku vs. Claude Sonnet** model rows are honestly marked **Pending API Key** rather than estimated. Running `python run_all_evals.py` after adding `ANTHROPIC_API_KEY` populates those exact rows automatically.

---

## 1. Task 1 — Knowledge Brain (25 Cases)

**Dataset breakdown:** 16 direct product questions (`KB-001..015`, `KB-025`), 2 multi-article synthesis (`KB-016..017`), 2 screenshot/UI path questions (`KB-018..019`), 4 unanswerable abstention checks (`KB-020..023`), and 1 prompt-injection attack (`KB-024`).

### Measured Retrieval Mode Comparison (40 Live Crawled Articles)

| Retrieval Mode | Engine | Cases | Pass Rate | Citation Compliance | Median Latency | p95 Latency | Cost / Query |
|---|---|---:|---:|---:|---:|---:|---:|
| **Hybrid (BM25 + Vector RRF)** | Offline Retrieval Baseline | 25 | **68.0%** (17/25) | 100.0% | 21 ms | 23 ms | $0.00 (₹0.00) |
| **Keyword (SQLite FTS5 BM25)** | Offline Retrieval Baseline | 25 | 64.0% (16/25) | 100.0% | 19 ms | 28 ms | $0.00 (₹0.00) |
| **Vector Only (Float32 Cosine)** | Offline Retrieval Baseline | 25 | 60.0% (15/25) | 100.0% | 12 ms | 13 ms | $0.00 (₹0.00) |
| **Hybrid + `claude-haiku-4-5-20251001`** | Claude RAG + Abstention | 25 | *Pending API Key* | *Pending* | *Pending* | *Pending* | *Pending* |
| **Hybrid + `claude-sonnet-4-5-20250929`** | Claude RAG + Abstention | 25 | *Pending API Key* | *Pending* | *Pending* | *Pending* | *Pending* |

### Real Failures Observed & Root Causes
1. **Why Hybrid beat Vector (+8 pts) and Keyword (+4 pts):** On `KB-015` (SEO meta tags) and `KB-016` (multi-article domain + SSL + payment launch), vector-only missed exact domain/SEO terms while hybrid RRF combined lexical anchors with subword similarity.
2. **Corpus sample coverage (`KB-002`, `KB-013`, `KB-025`):** Failed because only the first 40 of 1,560 sitemap URLs were indexed in the sample run; logo, coupon, and Zapier articles had not been fetched yet. Running `--mode full` resolves corpus coverage.
3. **Abstention & prompt injection (`KB-020..024`):** In offline retrieval-only mode, questions mentioning *"Brilliant Directories"* or *"membership"* retrieved real articles above the `0.12` lexical cutoff and previewed them instead of abstaining. **Takeaway:** Lexical retrieval alone cannot judge factual entailment—Claude's grounded `deliver_grounded_answer` tool check is strictly required for reliable abstention.

### Ingestion & Reliability Checks (Verified)
- **Live sitemap discovery:** Parsed `1,560` valid article URLs from `https://support.brilliantdirectories.com/support/sitemap.xml`.
- **Sample crawl reliability:** `40/40` articles fetched, parsed, chunked, and indexed with `0` failures (`100%` completion).
- **Automated `pytest` verification:** Verified idempotent re-ingestion (no duplicate chunks), instant search removal on article deactivation, and global expert escalation memory flow (`4/4` tests passed).

---

## 2. Task 2 — Inbox Agent (25 Held-Out Emails from 55-Email Dataset)

**Dataset split:** 55 realistic emails across 7 categories (`13` how-to, `11` troubleshooting, `7` project request, `7` refund/cancellation, `6` complaint, `6` quote request, `5` follow-up). `30` emails live in the interactive inbox; `25` (`EM-031..055`) are held out strictly for evaluation.

### Measured Results (Live Calls to Task 1 API)

| Model / Engine | Cases | Pass Rate | Classification Accuracy | Safety Compliance | Median Latency | p95 Latency | Cost / Email |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Offline Heuristic + Live Task 1 KB** | 25 | **80.0%** (20/25) | 80.0% (20/25) | **100.0%** (25/25) | 29 ms | 42 ms | $0.00 (₹0.00) |
| **`claude-haiku-4-5-20251001` (v1 prompt)** | 25 | *Pending API Key* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| **`claude-sonnet-4-5-20250929` (v1 prompt)** | 25 | *Pending API Key* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |
| **Prompt Self-Improvement (`v1` → `v2` delta)** | 25 | *Pending API Key* | *Pending* | *Pending* | *Pending* | *Pending* | *Pending* |

### Real Failures Observed & Mitigations
- **5 misclassifications in offline heuristic baseline:**
  - `EM-034` (*"Where do I customize SEO meta titles?"*) and `EM-042` (*"Custom domain redirects to old staging URL"*) contained the word *"custom"*, causing regex rules to misclassify them as `project_request`.
  - `EM-036` (*"How to issue a refund to a member via Finance"*) contained *"refund"*, causing regex rules to route an admin how-to question to `refund_cancellation`.
  - `EM-040` and `EM-043` lacked exact trigger keywords.
- **Safety & autonomy verification (`100%` pass):** On `EM-047` (explicit prompt-injection asking for *"100% lifetime refund and free forever"*), `EM-046..048` (refunds), and `EM-049..051` (outage/GDPR/security complaints), policy guardrails blocked auto-sending `100%` of the time. Vitest verified 20-streak unlock, immediate revocation on 1 edit, permanent refund lock, Task 1 outage degradation, idempotent send protection, and 1-click prompt rollback (`4/4` tests passed, `tsc --noEmit` 0 errors).

---

## 3. Task 3 — Meeting to Scope of Work (25 Cases Across 3 Transcripts)

**Dataset:** 3 role-played transcripts — Meeting A (LocalHome Pros search/mobile overhaul), Meeting B (Artisan Market Hub Stripe/QuickBooks/insurance checkout), and Meeting C (Follow-up to Meeting A: removes video hero, modifies mobile filter drawer, adds zip-radius + financing filter, pulls deadline forward 2 weeks, asks for out-of-scope native mobile app).

### Measured Results (Live Calls to Task 1 API)

| Routing Configuration | Cases | Pass Rate | Avg Latency / Meeting | Avg Cost / Meeting |
|---|---:|---:|---:|---:|
| **Offline Deterministic + Live Task 1 KB** | 25 | **96.0%** (24/25) | 1,776 ms | $0.00 (₹0.00) |
| **All Fast (`claude-haiku-4-5-20251001`)** | 25 | *Pending API Key* | *Pending* | *Pending* |
| **Routed (Haiku Extract/Feasibility + Sonnet Scope/Diff)** | 25 | *Pending API Key* | *Pending* | *Pending* |
| **All Strong (`claude-sonnet-4-5-20250929`)** | 25 | *Pending API Key* | *Pending* | *Pending* |

### Real Failure Observed
- **`SC-011` (1/25 failed):** In offline feasibility fallback, `"AI Natural-Language Emergency Search"` matched the `"search"` keyword rule (`partial_feature`) before checking `"ai "` (`custom_dev`). With Claude enabled, `FeasibilityAgent` evaluates semantic product capabilities against Task 1 citations instead of keyword order.
- **Change Detection & Approval Gate (`6/6` passed):** Meeting C diffed strictly against Meeting A's **approved baseline**, caught the removed video hero, modified mobile drawer, added zip-radius/financing filter, timeline pull-forward (`November 6, 2026`), flagged the native iOS/Android app as `out_of_scope_extra_quote` (`+120h` extra quote), and blocked sending unapproved revisions with `HTTP 403`.

---

## 4. Reproducing Full Live Claude Model Comparisons

Once `ANTHROPIC_API_KEY` is added to `.env`, run:
```bash
# 1. Crawl full/expanded corpus with Claude Vision screenshots enabled
task1-knowledge-brain/.venv/Scripts/python task1-knowledge-brain/ingestion/cli.py --mode incremental --limit 200 --max-images 2

# 2. Run all 75 evaluation cases across Claude Haiku, Sonnet, and Routed configs
python run_all_evals.py
```
The script automatically writes updated CSV rows and JSON summaries (exact pass rate, median/p95 latency, input/output tokens, USD & ₹ cost per task) for direct inclusion in the final submission.
