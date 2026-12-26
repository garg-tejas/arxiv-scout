# ArXiv Literature Scout

Give it a research topic, or one arXiv paper to start from. It finds the papers, reads them, maps how they cite each other, and drafts a survey in which **every citation is checked in code, and the evidence behind it is matched against the paper text**. You approve each step before the next one runs.

A research pipeline that takes a free-text topic to a curated paper set and, optionally, a structured Markdown survey. A human-in-the-loop state machine with four review checkpoints drives discovery, parallel per-paper analysis, citation-graph construction and section-by-section survey drafting. Survey references come from the analyzed papers, not from model output.

Built with FastAPI, LangGraph, Pydantic, SQLite, React and TypeScript.

```text
topic ──> search ──> shortlist ──> read papers ──> citation graph ──> write ⇄ review ──> survey.md
      you confirm      you choose       (in parallel)        you brief it     you approve or revise
```

## Why it is interesting

**It does not take the model's word for it.** LLM literature tools fail by inventing: a dataset the paper never used, a citation that does not exist. Here the model proposes and code verifies:

| The model returns | The code checks | If it fails |
| --- | --- | --- |
| A quote supporting a claim | The same words appear in the text the model was given | Dropped and counted |
| Datasets, metrics, benchmarks | The paper text names them | Dropped and listed on the paper |
| `[P3]` citations in a section | The key is one of that section's papers, and every paper is cited | Sent back for a redraft; unknown keys are removed |
| A finished section | A reviewer model compares it with the same evidence the writer had | Two redrafts, then it is shown as "needs attention" with the open issues |
| The introduction and conclusion | The same citation check, and a reviewer model compares them with the evidence and the publication years | One redraft, then the open issues are shown |

The reference list is built from the paper records, never from model output.

**It spends its reading budget where it matters.** A paper rarely fits the prompt, and cutting it at 18,000 characters loses most of the results and limitations. The app splits the paper at its headings, drops references and appendices, and gives each kind of section a share. Measured on 28 arXiv papers:

| Mean share of the section text that reaches the model | Cut from the start | Section budget |
| --- | --- | --- |
| Introduction and abstract | 100% | 62% |
| Method and background | 67% | 52% |
| Results | 19% | **52%** |
| Discussion, limitations, conclusion | 6% | **95%** |

It gives up part of the introduction to get the results and limitations. The papers are the first 30 `cs.CL` submissions of one day, picked by query (28 had an HTML version; 25 of those had a closing section the app recognizes). See [Evaluation](#evaluation) for what this does and does not show.

**It behaves like a service, not a notebook.** Double submits get a `409`, a failed step keeps your earlier work, a restart recovers interrupted sessions, events replay after a reconnect, and a daily token budget caps what a public deployment can spend.

## What it does

### Discovery

- Turns a free-text topic into a normalized topic and 3–4 distinct search angles.
- Fetches candidates for each angle from **Semantic Scholar**, then enriches them with **arXiv** metadata in one batched request (falling back to Semantic Scholar metadata if arXiv is unavailable). One failed search does not end the run.
- Runs one batched LLM curation step that picks a shortlist and a preliminary method table (model type, dataset, metrics, benchmarks).
- Or starts from **one arXiv paper** (link or ID). The candidates are then the arXiv papers it cites and the arXiv papers that cite it, ranked in code by citations and shared title words (up to 40 of each) before the same curation step. The starting paper stays first in the shortlist, and you still approve every paper. A nudge ranks this neighbourhood again; it does not search wider.
  - Semantic Scholar returns only the 1,000 newest citing papers. For a paper with more, those from its first two years are fetched too (up to 5,000), so the years in between can be missing.
- Lets you confirm the interpreted topic, replace the approved set, and "nudge" the search with free-text steering (for example "focus on retrieval-augmented LLMs, skip survey papers"). Approvals survive a nudge.

### Analysis

- Fetches full text from `arxiv.org/html/{id}` through **Firecrawl**; falls back to title and abstract when the text is missing or not usable. Each analysis records which input it used, its size, whether it was truncated, and hashes of the source and the excerpt sent to the model (inputs are capped at 18,000 characters, shared between the sections of the paper).
- Analyzes up to 8 approved papers per run in parallel (LangGraph `Send` fan-out, bounded LLM concurrency). A paper that fails is reported in `failed_paper_ids` and does not stop the others; the run only fails if no paper could be analyzed.
- Extracts core claim, methodology, datasets, metrics, benchmarks, limitations and explicit citations per paper, with supporting quotes that are matched against the text.
- Builds a citation graph, in plain code, from Semantic Scholar one-hop context: `cites` / `cited_by` edges between your papers, retained context papers, `shared_foundation` links, and `extends` edges. An `extends` edge points from the citing paper to the cited one, needs the citer to be the same age or newer, and needs real overlap (a shared dataset or benchmark, or at least three shared method terms). Edges inferred through a context paper are marked `inferred`.
- Derives a method comparison table from the analyses.

### Survey (optional)

- Takes a survey brief from you or synthesizes one from the topic, your steering, the analyses and the citation graph.
- Clusters the analyzed papers into themes, then drafts and reviews one section per theme in parallel. The reviewer sees the same evidence as the writer and accepts or requests a redraft, at most twice per section. A redraft edits the previous draft instead of starting over.
- Assembles introduction, sections, comparison table, conclusion and a reference list into one Markdown document. The introduction and conclusion are written from the finished sections and the paper evidence, then reviewed against both, with at most one redraft.
- Marks every part that still has open review issues, in the app and in the downloaded Markdown, and asks again before you approve such a survey.
- At the review checkpoint you can approve it or send per-section revision feedback; only those sections are rewritten, and the introduction and conclusion are refreshed to match.

### Checkpoints

1. **Topic confirmation** (or confirming the starting paper)
2. **Shortlist review** (approve, nudge, or start analysis)
3. **Survey brief** (provide one or skip)
4. **Survey review** (approve or revise sections)

If you approve more than 8 papers, you also choose which ones to analyze.

If a step fails, the session returns to the checkpoint it started from with status `error`, so the same action can be retried. Earlier results stay in place.

## Architecture

```text
backend/
  app/           FastAPI app: routes, error handlers, logging, wiring (container.py)
  workflows/     One module per phase (discovery, analysis, survey) over shared
                 plumbing (context.py) and pure state changes (transitions.py)
  graph/         LangGraph pipelines for the two parallel phases (analysis, survey)
  services/      Discovery, analysis, citation graph, survey, streaming, session facade
  integrations/  Semantic Scholar, arXiv, Firecrawl, LLM router, shared HTTP retry
  persistence/   SQLite: sessions (snapshot JSON), events, daily token usage
  models/        Pydantic models and enums
  evals/         Offline evaluation scripts and results
frontend/        React 18 + TypeScript + Vite
```

- **The session snapshot is the single source of truth.** It is a JSON document in SQLite. LangGraph is used only for the two phases that fan out (per-paper analysis, per-section writing); those graphs are stateless and keep no checkpoints.
- **Workflows own state changes.** Each phase claims the session atomically (check the action is on offer, mark it `running`, persist) before doing slow work, so a second submit during a run gets `409`. Results are replaced only when the new ones are ready. Failures, including cancellation, are turned into a recoverable `error` state in one place, back where the session was.
- **Restart recovery.** Sessions left `running` by a crashed or restarted process are marked `error` at startup and can be retried.
- **Errors map to HTTP in one place:** unknown session `404`, action not allowed now `409`, an arXiv link or paper that cannot be used `422`, rate limit or daily budget reached `429`, an upstream step failed `502`. Error text sent to clients and events never includes provider messages.
- **Events** are stored with an increasing id and streamed over SSE; a client reconnecting with `Last-Event-ID` misses nothing.
- **Spend control.** LLM tokens are counted per UTC day in SQLite, so the budget survives restarts. State-changing requests are rate limited per client; `X-Forwarded-For` is ignored unless you say how many proxies to trust.
- **Untrusted input.** Paper text goes to the model inside a data block it cannot close, with instructions to ignore commands in it.
- **Model fallback.** If the primary model's provider fails, the call moves to a second provider. `uv run python scripts/check_models.py` checks the configured routes against the public listing, without a key.
- **Operations:** structured JSON logs with a request id (`X-Request-ID`), `/health` that checks the database (`503` on failure), a concurrency cap on LLM calls, rate-limit aware retries for Semantic Scholar and arXiv.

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

The backend warns at startup about missing keys; the steps that need them fail until they are set. Settings use the `ARXIV_SCOUT_` prefix and are listed in `backend/.env.example` (database path, models, retry and rate limits, token budget, LLM concurrency, log level, optional LangSmith tracing).

A `backend/Dockerfile` builds a runnable image (`docker build -t arxiv-scout-backend backend`); it keeps the database in the `/data` volume.

### API

| Method and path | Purpose |
| --- | --- |
| `POST /sessions` | Create a session |
| `GET /sessions/{id}` | Current snapshot |
| `GET /sessions/{id}/stream` | SSE event stream |
| `POST /sessions/{id}/topic` | Interpret a topic |
| `POST /sessions/{id}/paper` | Look up an arXiv paper to start from |
| `POST /sessions/{id}/discovery/confirm` | Confirm the topic or paper, fetch and curate |
| `PUT /sessions/{id}/discovery/approved-papers` | Replace the approved set |
| `POST /sessions/{id}/discovery/nudge` | Steer discovery |
| `POST /sessions/{id}/analysis/start` | Analyze approved papers |
| `POST /sessions/{id}/survey/start` | Ask for a brief, or generate the survey |
| `POST /sessions/{id}/survey/revise` | Revise sections |
| `POST /sessions/{id}/survey/approve` | Approve the survey |
| `GET /sessions/{id}/survey.md` | Download the Markdown |
| `GET /health` | Liveness and database check |

Sessions are kept for 7 days after their last update; expired ones are deleted at startup and hourly.

## Evaluation

```bash
cd backend
uv run python -m evals.source_coverage                  # no keys; reads arXiv politely, about 8 minutes the first time
uv run python -m evals.survey_report session.json       # no keys; grounding report for a saved session
uv run python -m evals.discovery_recall 2312.10997 "retrieval-augmented generation"   # needs the app's keys
```

- **Source coverage** produced the table above; the full output is in [`backend/evals/results/source_coverage.json`](backend/evals/results/source_coverage.json). Sections are sorted by their headings, with the same rules the app uses. It measures what the model gets to read, not how well it reads it.
- **Survey report** counts verified quotes, dropped terms, cited sentences, redrafts and open issues.
- **Discovery recall** compares a shortlist with the reference list of a published survey, so the ground truth is someone else's judgement and nothing is labelled by hand.

No results are published for the last two yet: they need runs with real API keys.

## Checks

CI runs these on every push and pull request, then builds and starts the Docker image and audits the dependencies. The tests use fakes for the LLM, Semantic Scholar, arXiv and Firecrawl, so no API keys are needed.

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app evals graph integrations models persistence services workflows
uv run python -m unittest discover -s tests -t .

cd ../frontend
pnpm build
```

The main test drives the real FastAPI app, workflows, graphs and SQLite store from topic to approved survey over HTTP, and also covers double submits, failure recovery, crash recovery, partial analysis failure, the citation rules, the arXiv feed parser and the retry helper. Others inspect the prompts themselves: the writer gets its previous draft, the reviewer gets the evidence, invented citations and quotes are removed, and failed steps leave earlier results in place.
