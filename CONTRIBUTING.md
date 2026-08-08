# Contributing to Quorum AI

## Project layout

- `backend/app/agents/` — the 5 specialist agents (Bug, Security,
  Performance, Code Quality, Test Coverage), the Conflict Resolver, and the
  Celery task that ties them together.
- `backend/app/orchestrator/` — the LangGraph `StateGraph` (Weekend 9-11)
  that runs the agents in parallel and fans them into conflict
  detection/resolution and synthesis.
- `backend/app/services/` — static-analysis tool wrappers (Semgrep, Bandit,
  pylint, radon, jscpd, pytest collection), the diff/AST/context pipeline,
  conflict detection, synthesis, and cost-control (cache, token budget,
  priority) logic.
- `backend/app/core/` — config, DB session, the GitHub/LLM/NVD API clients,
  embeddings, and structured logging setup.
- `backend/app/models/` — SQLAlchemy models mirroring `scripts/init.sql`.
- `backend/tests/` — the test suite (mirrors `app/`'s structure by
  filename, e.g. `test_security_agent_static.py` for
  `app/agents/security_agent.py`).
- `backend/benchmarks/` — benchmark datasets/results (Weekend 8),
  `backend/eval.py` (precision/recall harness), `backend/benchmarks/ablation.py`
  (Weekend 16's A→B→C→D ablation chain, reuses `eval.py`'s matching logic),
  and `backend/benchmarks/user_study_protocol.md` (written, not run — no
  real participants/deployment available; see ARCHITECTURE.md §5o).
- `scripts/init.sql` — the full DB schema (6 tables); see ARCHITECTURE.md §3.
- `frontend/src/pages/` — the 4 dashboard screens (Repository Overview, PR
  Review Detail, Analytics, Team Preferences); `frontend/src/components/`
  — shared UI (charts, chips, `Layout`/`RepoTabs` nav, `FindingCard`,
  `ConflictBanner`/`DebateModal`); `frontend/src/lib/` — the API client,
  `useAuth`, and the diff line-mapper Monaco decorations use.
- `nginx/`, `docker-compose.prod.yml`, `scripts/init-letsencrypt.sh` —
  production deployment (Weekend 15); see ARCHITECTURE.md §5n.
- `DEMO.md` — a timed (<4 min) walkthrough script (Weekend 16).
- `TASKS.md` — the weekend-by-weekend build log with what's actually
  implemented, what's deferred and why, and real measured results, ending
  with a "Project status" section summarizing what's genuinely still
  undone and why. ARCHITECTURE.md is the living design doc; read both
  before making a structural change.

## Setup

See [README.md](README.md)'s Setup section for `docker compose up` and
running the test suite on the host. The short version:

```bash
cp .env.example .env
docker compose up -d
cd backend && python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest
```

## Environment variables

See [.env.example](.env.example) for the full list with inline comments on
what each one does and when you need to set it. Nothing needs to be filled
in to run the test suite — every external dependency (GitHub, OpenAI, NVD)
degrades gracefully or is stubbed in tests when a credential/network path
isn't available. You only need real values to exercise a real end-to-end
run: `GITHUB_WEBHOOK_SECRET` + `GITHUB_TOKEN` (a real repo/webhook) and
`OPENAI_API_KEY` (a real LLM stage).

## Running tests

```bash
cd backend
pytest              # full suite
pytest -q tests/test_security_agent_static.py   # one file
pytest -k dedup     # by keyword
```

Tests talk to the same Postgres/Redis the Docker stack uses
(`localhost:5433` / `localhost:6379`), so `docker compose up -d postgres
redis` must be running first. A few tests (`test_conflict_detection.py`,
`test_synthesis.py`, the embeddings-backed ones) download the MiniLM model
on first run if it isn't already cached — expect the first local run to be
slower than subsequent ones.

**Do not** commit or push credentials. `.env` is gitignored; if you ever see
a real secret in a diff you're about to commit, stop and remove it first.

### Frontend tests

```bash
cd frontend
npm install
npm run test        # Vitest + React Testing Library
npx tsc -b           # typecheck
```

No backend needs to be running for these — every page-level test mocks
`frontend/src/lib/api.ts`'s `apiFetch`/`apiPut` rather than hitting a real server.
Chart components (Recharts) only get a shallow "mounts without crashing"
check under jsdom, not real rendered output — see ARCHITECTURE.md §5n for
why (jsdom has no layout engine or `ResizeObserver`).

## Adding or changing an agent

Every agent follows the same shape (see `app/agents/base.py`'s
`FindingsObject` and any existing agent for the pattern):

1. A deterministic static stage (`run_static_stage()`), no network/API key
   needed, that either emits complete findings directly (Security,
   Performance, Quality, Test Coverage) or only feeds the LLM prompt
   (Bug — see ARCHITECTURE.md §5b for why that one's different).
2. A static-first filter: `analyze()` skips the LLM call entirely when the
   static stage found nothing.
3. A cache check (`app/core/cache.py`) before any real LLM call, keyed by
   `MD5(agent_name, code_chunk)`.
4. Graceful degradation: if the LLM call raises `LLMError` after its own
   retries, catch it and return the static findings plus
   `llm_unavailable_finding(...)` (see `app/agents/base.py`) instead of
   propagating — Weekend 12 isolates this per-agent so one agent's failure
   doesn't fail the whole review job, but each agent should still degrade
   on its own rather than rely solely on that outer safety net.

If you add a genuinely new specialist agent, wire it into
`app/orchestrator/graph.py`'s `AGENT_NODE_FACTORIES` so it runs as a
parallel graph node like the other five.

## Design decisions without an upstream spec

This project's only source document was a weekend-by-weekend task board;
the DB schema, `FindingsObject` shape, and prompt templates were designed
from scratch to fill that gap. Anywhere you see **[designed]** in
ARCHITECTURE.md, treat it as this project's own considered choice, not
ground truth from a spec — if you're changing one of those areas, it's fine
to revisit the choice, just update the doc alongside the code.

## CI

`.github/workflows/ci.yml` runs the full backend test suite (with real
Postgres/TimescaleDB/pgvector + Redis service containers), then the
frontend test suite + typecheck, on every push/PR to `main`. It installs
Semgrep into its own isolated venv and jscpd via npm, matching what
`backend/Dockerfile` does for the real containers. A failing test (either
suite) blocks the merge.
