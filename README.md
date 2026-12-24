# ArXiv Literature Scout

Give it a research topic. It finds the papers, reads them, maps how they cite each other, and drafts a survey in which **every citation is checked in code, and the evidence behind it is matched against the paper text**. You approve each step before the next one runs.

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

## How it works

**Discovery.** Turns the topic into 3–4 search angles, queries Semantic Scholar for each, adds arXiv metadata, and has a model curate one shortlist. One failed search does not end the run. You can replace the selection or nudge the search in plain words ("focus on retrieval, skip surveys"); approvals survive a nudge.

**Analysis.** Reads up to 8 papers in parallel (LangGraph `Send`), using full text from arXiv HTML through Firecrawl, or title and abstract when there is none. Each result records which text was used, how much of it, and hashes of both the source and the excerpt. One failed paper does not stop the others.

**Citation graph.** Built by plain code from Semantic Scholar's one-hop references and citations. An `extends` edge needs a citation, compatible years, and a shared dataset, benchmark or at least three method terms. Links found through a third paper are marked `inferred`.

**Survey.** Groups the papers into themes, then writes and reviews the sections in parallel. A redraft edits the previous draft instead of starting over. The introduction and conclusion are written from the finished sections. Your revision notes change only the sections you name, after which the introduction and conclusion are written again.

**Checkpoints.** You confirm the topic, review the shortlist, choose papers to analyze if you approved more than 8, give or skip a brief, and approve or revise the survey.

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
- **Workflows own state changes.** Each phase claims the session atomically (check the action is on offer, mark it `running`, persist) before doing slow work, so a second submit during a run gets `409`. Results are replaced only when the new ones are ready. A failure or cancellation returns the session to where it was, with status `error`, so you can retry.
- **Restart recovery.** Sessions left `running` by a crashed or restarted process are marked `error` at startup and can be retried.
- **Errors map to HTTP in one place:** unknown session `404`, action not allowed now `409`, rate limit or daily budget reached `429`, an upstream step failed `502`. Error text sent to clients and events never includes provider messages.
- **Events** are stored with an increasing id and streamed over SSE; a client reconnecting with `Last-Event-ID` misses nothing.
- **Spend control.** LLM tokens are counted per UTC day in SQLite, so the budget survives restarts. State-changing requests are rate limited per client; `X-Forwarded-For` is ignored unless you say how many proxies to trust.
- **Untrusted input.** Paper text goes to the model inside a data block it cannot close, with instructions to ignore commands in it.
- **Model fallback.** If the primary model's provider fails, the call moves to a second provider. `uv run python scripts/check_models.py` checks the configured routes against the public listing, without a key.
- **Operations:** logs with a request id (`X-Request-ID`), `/health` that checks the database (`503` on failure), a concurrency cap on LLM calls, rate-limit aware retries for Semantic Scholar and arXiv.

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
| `POST /sessions/{id}/discovery/confirm` | Confirm the topic, fetch and curate |
| `PUT /sessions/{id}/discovery/approved-papers` | Replace the approved set |
| `POST /sessions/{id}/discovery/nudge` | Steer discovery |
| `POST /sessions/{id}/analysis/start` | Analyze approved papers |
| `POST /sessions/{id}/survey/start` | Ask for a brief, or generate the survey |
| `POST /sessions/{id}/survey/revise` | Revise sections |
| `POST /sessions/{id}/survey/approve` | Approve the survey |
| `GET /sessions/{id}/survey.md` | Download the Markdown |
| `GET /health` | Liveness and database check |

Sessions expire 7 days after their last update; expired ones are deleted at startup and hourly.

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

## Limitations

- The checks show that a statement is **traceable**, not that it is true. The reviewer is a model and can miss an unsupported claim. Read the cited paper before relying on a survey.
- Extraction and survey quality have not been measured. The tests replace the model and the paper sources with fakes.
- One process only: session locks, rate limits and live events are in memory. Long steps run inside the HTTP request, so a job queue is the next step for scale.
- No accounts. Anyone who has a session id can open that session.
- The citation graph sees one hop, as far as Semantic Scholar's data goes.

## Checks

CI runs these on pull requests and on pushes to `main`, then builds and starts the Docker image and audits the dependencies. The tests use fakes for the LLM, Semantic Scholar, arXiv and Firecrawl, so no API keys are needed.

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run mypy app evals graph integrations models persistence services workflows
uv run python -m unittest discover -s tests -t .

cd ../frontend
pnpm build
```

The main test drives the real FastAPI app, workflows, graphs and SQLite store from topic to approved survey over HTTP. Others inspect the prompts themselves: the writer gets its previous draft, the reviewer gets the evidence, invented citations and quotes are removed, and failed steps leave earlier results in place.
