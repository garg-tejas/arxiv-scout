# ArXiv Literature Scout

A research assistant that takes you from a vague topic to a curated paper set and, optionally, a structured Markdown survey. You steer at four review checkpoints; the system does the discovery, per-paper analysis, citation mapping and drafting in between.

It does not replace reading. It automates the discovery and comparison work around it.

## What it does

### Discovery

- Turns a free-text topic into a normalized topic and 3–4 distinct search angles.
- Fetches candidates for each angle from **Semantic Scholar**, then enriches them with **arXiv** metadata in one batched request (falling back to Semantic Scholar metadata if arXiv is unavailable).
- Runs one batched LLM curation step that picks a shortlist and a preliminary method table (model type, dataset, metrics, benchmarks).
- Lets you confirm the interpreted topic, replace the approved set, and "nudge" the search with free-text steering (for example "focus on retrieval-augmented LLMs, skip survey papers"). Approvals survive a nudge.

### Analysis

- Fetches full text from `arxiv.org/html/{id}` through **Firecrawl**; falls back to title and abstract when the text is missing or not usable. Each analysis records which input it used, its size, whether it was truncated, and hashes of the source and the excerpt sent to the model (inputs are capped at 18,000 characters).
- Analyzes papers in parallel. A paper that fails is reported in `failed_paper_ids` and does not stop the others; the run only fails if no paper could be analyzed.
- Extracts core claim, methodology, datasets, metrics, benchmarks, limitations and explicit citations per paper.
- Builds a citation graph from Semantic Scholar one-hop context: `cites` / `cited_by` edges between your papers, retained context papers, `shared_foundation` links, and `extends` edges. An `extends` edge points from the citing paper to the cited one, needs the citer to be the same age or newer, and needs real overlap (a shared dataset or benchmark, or at least three shared method terms). Edges inferred through a context paper are marked `inferred`.
- Derives a method comparison table from the analyses.

### Survey (optional)

- Takes a survey brief from you or synthesizes one from the topic, your steering, the analyses and the citation graph.
- Clusters the analyzed papers into themes, then drafts and reviews one section per theme in parallel. The reviewer accepts or requests a redraft, at most twice per section.
- Assembles introduction, sections, comparison table, conclusion and a reference list into one Markdown document.
- At the review checkpoint you can approve it or send per-section revision feedback; only those sections are rewritten.

### Checkpoints

1. **Topic confirmation**
2. **Shortlist review** (approve, nudge, or start analysis)
3. **Survey brief** (provide one or skip)
4. **Survey review** (approve or revise sections)

If a step fails, the session returns to the checkpoint it started from with status `error`, so the same action can be retried.

## Architecture

```text
backend/
  app/           FastAPI app: routes, error handlers, logging, wiring (container.py)
  workflows/     One module per phase (discovery, analysis, survey) over shared
                 plumbing (context.py) and pure state changes (transitions.py)
  graph/         LangGraph pipelines for the two parallel phases (analysis, survey)
  services/      Discovery, analysis, citation graph, survey, streaming, session facade
  integrations/  Semantic Scholar, arXiv, Firecrawl, LLM router, shared HTTP retry
  persistence/   SQLite: sessions (snapshot JSON) and events
  models/        Pydantic models and enums
frontend/        React 18 + TypeScript + Vite
```

- **The session snapshot is the single source of truth.** It is a JSON document in SQLite. LangGraph is used only for the two phases that fan out (per-paper analysis, per-section writing); those graphs are stateless and keep no checkpoints.
- **Workflows own state changes.** Each phase claims the session atomically (check the action is allowed, mark it `running`, persist) before doing slow work, so a second submit during a run gets `409`. Failures, including cancellation, are turned into a recoverable `error` state in one place.
- **Restart recovery.** Sessions left `running` by a crashed or restarted process are marked `error` at startup and can be retried.
- **Errors map to HTTP in one place:** unknown session `404`, action not allowed now `409`, an upstream step failed `502`. Error text sent to clients and events never includes provider messages.
- **Events** are stored with an increasing id and streamed over SSE; a client reconnecting with `Last-Event-ID` misses nothing.
- **Operations:** structured logs with a request id (`X-Request-ID`), `/health` that checks the database (`503` on failure), a concurrency cap on LLM calls, rate-limit aware retries for Semantic Scholar and arXiv.

## Getting started

Prerequisites: Python 3.11+, [`uv`](https://github.com/astral-sh/uv), Node 24 (see `frontend/.node-version`) with pnpm, and API keys for Semantic Scholar, Firecrawl and Hugging Face.

```bash
git clone https://github.com/garg-tejas/arxiv-scout
cd arxiv-scout

# backend
cd backend
cp .env.example .env        # add your keys
uv sync
uv run uvicorn app.main:app --reload    # http://127.0.0.1:8000

# frontend (second terminal)
cd frontend
pnpm install
pnpm run dev
```

The backend warns at startup about missing keys; the steps that need them fail until they are set. Settings use the `ARXIV_SCOUT_` prefix and are listed in `backend/.env.example` (database path, models, retry and rate limits, LLM concurrency, log level, optional LangSmith tracing).

A `backend/Dockerfile` builds a runnable image (`docker build -t arxiv-scout-backend backend`); it keeps the database in the `/data` volume.

### API

| Method and path | Purpose |
| --- | --- |
| `POST /sessions` | Create a session |
| `GET /sessions/{id}` | Current snapshot |
| `GET /sessions/{id}/stream` | SSE event stream |
| `POST /sessions/{id}/topic` | Interpret a topic |
| `POST /sessions/{id}/discovery/confirm` | Confirm the topic, fetch and curate |
| `PUT /sessions/{id}/discovery/approved-papers` | Replace the approved set |
| `POST /sessions/{id}/discovery/nudge` | Steer discovery |
| `POST /sessions/{id}/analysis/start` | Analyze approved papers |
| `POST /sessions/{id}/survey/start` | Ask for a brief, or generate the survey |
| `POST /sessions/{id}/survey/revise` | Revise sections |
| `POST /sessions/{id}/survey/approve` | Approve the survey |
| `GET /sessions/{id}/survey.md` | Download the Markdown |
| `GET /health` | Liveness and database check |

Sessions are kept for 7 days after their last update.

## Limitations

This is a single-user tool, not a hosted service.

- **No authentication, rate limiting or spend limits.** Anyone who can reach the API can start LLM and scraping work with your keys. Run it locally or behind your own access control.
- **Long steps are synchronous requests.** Discovery, analysis and survey generation hold the HTTP request open until they finish (typically tens of seconds to a few minutes); progress is visible over SSE. A restart during a step marks the session `error` and the step must be retried.
- **One process.** Session locks and SSE fan-out live in memory, and storage is a single SQLite file.
- Analysis is capped at 8 papers per run (approve more, then pick which to analyze).
- Firecrawl can struggle on math-heavy pages; analysis then falls back to the abstract and says so.
- Citation graph quality depends on Semantic Scholar coverage, and `extends` edges are heuristic, not a judgement of the papers.
- Survey wording comes from the model; the reference list comes from your papers, not the model. Export is Markdown only.

## Checks

CI runs these on every push and pull request. The tests use fakes for the LLM, Semantic Scholar, arXiv and Firecrawl, so no API keys are needed.

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app graph integrations models persistence services workflows
uv run python -m unittest discover -s tests -t .

cd ../frontend
pnpm build
```

The main test drives the real FastAPI app, workflows, graphs and SQLite store from topic to approved survey over HTTP, and also covers double submits, failure recovery, crash recovery, partial analysis failure, the citation rules, the arXiv feed parser and the retry helper.
