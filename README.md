# AI Tech Consultant

**One shared Knowledge Brain powering an Inbox Support Agent and a Meeting-to-Scope Agent Team.**

Software delivery prices dropped ~90% with AI coding tools, so tech agencies must handle 10–20× more client work without growing headcount. Coding is now fast; the bottleneck is product knowledge, customer email support, and turning messy discovery calls into accurate proposals. This repository automates all three workflows behind one plug-and-play configuration (`business_config.yaml`).

---

## Architecture at a Glance

| Folder | Service | Language | Port | Consumes |
|---|---|---|---|---|
| `task1-knowledge-brain/` | Multimodal RAG Knowledge Brain (sitemap crawl, screenshots, daily sync, citations, human escalations) | Python 3.13 (FastAPI) | `8001` | Public Help Center Sitemap |
| `task2-inbox-agent/` | Customer Email Agent (55-email dataset, drafts, human review, learning + 20-streak autonomy) | TypeScript (strict, Node.js) | `3000` | Task 1 HTTP API (`/api/v1/query`) |
| `task3-meeting-to-scope/` | 5-Agent Scope, Estimate, Proposal & Approved-Baseline Diff Pipeline | Python 3.13 (FastAPI) | `8003` | Task 1 HTTP API (`/api/v1/query`) |

---

## Prerequisites

- **Python 3.11+** (tested on `3.13.14`)
- **Node.js 22.5+** (tested on `v26.11.1`, uses built-in `node:sqlite`)
- **Anthropic API key** (`ANTHROPIC_API_KEY`) for Claude Haiku & Sonnet synthesis and Claude Vision screenshot analysis (the app also runs deterministic offline previews and unit tests without a key).

---

## Setup (First Time Only)

```bash
# 1. Configure environment variables
cp .env.example .env
# Edit .env and set ANTHROPIC_API_KEY=sk-ant-...

# 2. Install Task 1 (Knowledge Brain — Python)
python -m venv task1-knowledge-brain/.venv
task1-knowledge-brain/.venv/Scripts/pip install -r task1-knowledge-brain/requirements.txt

# 3. Install Task 2 (Inbox Agent — Strict TypeScript)
npm --prefix task2-inbox-agent install

# 4. Install Task 3 (Meeting to Scope — Python)
python -m venv task3-meeting-to-scope/.venv
task3-meeting-to-scope/.venv/Scripts/pip install -r task3-meeting-to-scope/requirements.txt
```

*(On macOS/Linux replace `.venv/Scripts/pip` with `.venv/bin/pip`.)*

---

## One-Command Run

```bash
python start.py
```

This starts Task 1 (`:8001`), waits for its health check, then starts Task 2 (`:3000`) and Task 3 (`:8003`):
- **Screen 1 — Knowledge Brain & API Docs:** `http://127.0.0.1:8001/` and `http://127.0.0.1:8001/docs`
- **Screen 2 — Inbox Review & Autonomy:** `http://127.0.0.1:3000/`
- **Screen 3 — Meeting to Scope Builder:** `http://127.0.0.1:8003/`

---

## Crawling, Tests & Evaluations

```bash
# Run all unit tests + strict TypeScript typecheck across all 3 tasks
python start.py --test

# Run live 3-service end-to-end integration smoke test
python smoke_test_e2e.py

# Crawl Brilliant Directories Solution Center (start with 20-page sample, then incremental/full)
task1-knowledge-brain/.venv/Scripts/python -m ingestion.cli --mode sample --limit 20

# Run 25-case evaluation benchmarks per task (75 total)
task1-knowledge-brain/.venv/Scripts/python -m evaluation.run_eval --modes hybrid vector keyword
npm --prefix task2-inbox-agent run eval
task3-meeting-to-scope/.venv/Scripts/python -m evaluation.run_eval --modes fast routed strong
```

See [DESIGN.md](DESIGN.md), [EVALS.md](EVALS.md), and [AI_LOG.md](AI_LOG.md) for architecture trade-offs, measured numbers, and engineering notes.
