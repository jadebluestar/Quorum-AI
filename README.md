# Quorum AI

Quorum AI is an automated PR-review system: a GitHub webhook triggers a
pipeline of specialist LLM + static-analysis agents that run in parallel, an
orchestrator resolves conflicts between their findings, and a synthesis step
ranks/dedupes results and posts them back to the PR as one GitHub review.

Full design (data flow, DB schema, prompt templates, open questions) lives in
[ARCHITECTURE.md](ARCHITECTURE.md). Weekend-by-weekend build status lives in
[TASKS.md](TASKS.md).

**Status:** All 4 phases / 16 weekends of the plan are built — ingestion
pipeline, all 5 specialist agents, queuing/caching/cost controls, a
benchmark harness, a LangGraph Orchestrator with conflict detection, a
3-turn Conflict Resolution Agent, a Synthesis Agent + GitHub posting v2,
pipeline hardening, a live learning loop, a 4-screen React dashboard
(Repository Overview, PR Review Detail with a Monaco diff view, Analytics,
Team Preferences) wired end-to-end to a real REST API, a Prometheus
`/metrics` endpoint, a validated (not live-deployed) production
Nginx+certbot setup, and a real ablation study — 334 backend + 47 frontend
tests passing. Post-launch, this has also now been run for real outside
the original sandboxed environment (see LOCAL_SETUP.md): a real GitHub
repo, webhook, OAuth App login, and an OpenRouter-served LLM, which
surfaced and fixed several real bugs (ARCHITECTURE.md §5p/§5q). A live
VPS + real user study remain genuinely undone — see TASKS.md's closing
"Project status" section for the honest full account. See TASKS.md for
the weekend-by-weekend log, LOCAL_SETUP.md for cloning this and pointing
it at your own repo, and CONTRIBUTING.md for how to get set up.

## Setup

```bash
cp .env.example .env       # fill in GITHUB_WEBHOOK_SECRET / OPENAI_API_KEY as you get them
docker compose up -d       # api, worker, beat, postgres, redis, frontend
curl localhost:8000/health # {"status": "ok"}
```

Postgres is reachable from the host at `localhost:5433` (not 5432 — this
machine already runs a system Postgres on the default port). Redis has no
host port published; containers reach it as `redis:6379` over the compose
network.

To expose the webhook publicly for a real GitHub App/repo (not needed for
local development or the test suite):

```bash
docker compose --profile tunnel up ngrok   # needs NGROK_AUTHTOKEN in .env
```

### Running the backend test suite on the host

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# Semgrep is shelled out to, never imported — install it in its own venv:
#   python -m venv ~/.local/quorum-ai-tools/semgrep-venv
#   ~/.local/quorum-ai-tools/semgrep-venv/bin/pip install semgrep
# then point SEMGREP_BIN at it in backend/.env (see backend/.env.example-style comment).
# jscpd (Code Quality agent's clone detector) needs Node/npm on the host —
# the default JSCPD_BIN="npx --yes jscpd" resolves+caches it automatically.
pytest
```

Tests talk to the same Postgres/Redis the Docker stack uses (`localhost:5433`
/ `localhost:6379`), so `docker compose up -d postgres redis` must be running
first.

### Frontend (Weekend 14)

`docker compose up -d` already starts it (`localhost:5173`, hot-reloading
against the bind-mounted `./frontend`). To run it on the host instead:

```bash
cd frontend
npm install
npm run dev      # http://localhost:5173, expects the API at localhost:8000
npm run test     # Vitest + React Testing Library
```

Logging in needs a real GitHub OAuth App (`GITHUB_OAUTH_CLIENT_ID`/`SECRET`
in `.env`) — its "Authorization callback URL" must be
`${BACKEND_URL}/auth/github/callback` exactly. Without one configured,
every other screen still renders against `/api/*` as long as you have a
valid JWT (`app.core.auth.create_access_token` from a Python shell, or any
token from a real login) in `localStorage["quorum_ai_jwt"]`.

### Production deployment (Weekend 15)

Written and validated (see ARCHITECTURE.md §5n for exactly how, without a
live VPS) but never run against a real domain in this environment:

```bash
# DNS for $DOMAIN must already point at this host before either step.
DOMAIN=review.example.com CERTBOT_EMAIL=you@example.com ./scripts/init-letsencrypt.sh
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

This builds the production frontend bundle (`frontend/Dockerfile`, static,
nginx-served) instead of the dev server, and fronts everything with a
top-level `nginx` (TLS termination + `/api`, `/auth`, `/webhook`,
`/metrics` → `api:8000`, everything else → the frontend bundle) plus a
`certbot` container that renews the certificate twice a day. Prometheus
can scrape `https://$DOMAIN/metrics` directly.

## Architecture at a glance

```
GitHub webhook → ingest (diff/AST/context) → Celery (high/normal queue)
   → Orchestrator (LangGraph StateGraph):
        [BugAgentV0, SecurityAgentV0, PerformanceAgentV0,
         CodeQualityAgent, TestCoverageAgent] in parallel graph nodes
           each: static-first filter + cached LLM stage
        → conflict_detection fan-in node (spatial ±5 lines → MiniLM semantic similarity)
        → conflict_resolution (conditional: only if conflicts found) → 3-turn debate → verdict
        → synthesis (always runs): dedup (±2 lines, similarity >0.85) → severity/impact
             rank → repository_preferences weighting/threshold filter → exclude conflict-losers/duplicates
   → findings + embeddings + conflict_verdicts persisted → ranked, deduped review posted

Celery Beat (independent of the webhook-triggered flow above):
   signal collector (every 15 min): poll reactions/dismissals on posted findings → review_signals
   Learning Agent (nightly 3am): EMA category_weights + adapt severity_thresholds
      → repository_preferences (read by the synthesis step above on the next PR)
```

- **Cost controls (Weekend 4):** a Redis cache (7-day TTL, keyed by
  `MD5(agent_name, code_chunk)`) skips repeat LLM calls on identical diffs;
  a static-first filter skips the LLM call entirely when the static tool(s)
  find nothing; oversized contexts are split per-function (falling back to
  a line split) so no single LLM call exceeds a 3,000-token budget.
- **Priority queues:** diffs under `HIGH_PRIORITY_MAX_LINES` (default 100
  changed lines) are dispatched to Celery's `high` queue instead of
  `normal`, so a one-line fix isn't stuck behind a large PR's review. The
  worker must be started with `-Q high,normal` (already set in
  `docker-compose.yml`) or tasks routed to a queue it isn't listening on
  would never be consumed.
- **Latency tracking:** each `review_jobs` row accumulates an
  `ingest_seconds` / `agent_seconds` / `posting_seconds` / `total_seconds`
  breakdown in its `latency_breakdown` JSONB column.
- **Security agent (Weekend 5):** Bandit + a regex/entropy secrets detector
  + an NVD CVE lookup for newly-imported packages, each finding scored with
  a real CVSS v3.1 base+temporal calculation (`app/services/cvss.py`), plus
  an OWASP-Top-10-framed LLM stage.
- **Performance agent (Weekend 6):** radon (cyclomatic complexity +
  maintainability index) + an AST visitor for nested loops,
  comprehension-in-loop, N+1 ORM calls, and blocking calls inside `async
  def`, framework-aware (django/flask/express/spring) LLM stage on top.
- **Code Quality + Test Coverage agents (Weekend 7):** pylint (curated
  check subset) + jscpd (copy-paste clones, Node.js) + an AST-based SOLID
  checker (God class/long function/deep nesting) for Quality; real `pytest
  --collect-only` + an AST assertion-quality checker (no-assert tests,
  `assertTrue(True)`, tautological asserts) for Test Coverage, which flags
  changed functions with no matching test name found anywhere else in the
  same PR. All 5 agents run in parallel via `asyncio.gather` in the same
  Celery task (`run_review_pipeline`), with per-agent latency now logged
  into `review_jobs.latency_breakdown.per_agent_seconds`.
- **Orchestrator + conflict detection (Weekend 9):** the 5 agents are now
  LangGraph nodes (`app/orchestrator/graph.py`) fanning in to a
  `conflict_detection` node once all 5 finish. A "conflict" is two
  co-located findings (same file, lines within ±5) whose MiniLM-embedded
  text has cosine similarity <0.2 — i.e. they're about *substantively
  different concerns* at the same spot, a signal for the resolution agent
  below to adjudicate. Every finding's embedding is also stored in its
  `pgvector` column for Weekend 11's Synthesis dedup. Calibrated against 20
  hand-labeled pairs: precision 1.000, recall 0.800.
- **Conflict Resolution Agent (Weekend 10):** when conflicts exist, a
  conditional graph node runs a real 3-turn debate (`app/agents/conflict_resolver.py`)
  — Turn 1 both sides defend their finding, Turn 2 both rebut the other's
  defense, Turn 3 an impartial judge produces a verdict (winner, confidence,
  trade-off summary, conditions, combined suggestion). Confidence <0.5
  forces `escalate_to_human=true` regardless of what the judge itself
  claims. The losing finding's `status` becomes `superseded`; both become
  `escalated` on escalation; the full 3-turn `debate_log` is stored as
  JSONB in `conflict_verdicts`.
- **Synthesis Agent + GitHub posting v2 (Weekend 11):** the Orchestrator's
  final node, always run. Dedup (`app/services/synthesis.py`) is conflict
  detection's threshold *inverted* — same spatial-then-MiniLM-similarity
  shape, but co-located findings above 0.85 similarity (not below 0.2) are
  now "the same thing said twice" and get merged (`status="merged"`, kept
  for audit, not posted) rather than flagged as a disagreement. Surviving
  findings are ranked by CVSS (BUG/SECURITY) or impact score
  (PERFORMANCE/QUALITY/TEST), re-weighted by the repo's
  `repository_preferences.category_weights` (Weekend 13's Learning Agent
  adjusts these nightly from real reviewer feedback), filtered by its
  `severity_thresholds` (also Weekend 13), and conflict-losers are excluded
  from posting too — only `synthesis_result.posting_order`'s top 20 reach
  GitHub, in a real Markdown summary table instead of a bullet list.
  `SecurityAgentV0` also now attaches a `difflib`-generated suggestion diff
  for a curated set of mechanical Bandit fixes (weak hash, unsafe
  `yaml.load`, disabled cert verification).
- **Pipeline hardening (Weekend 12):** one agent raising no longer fails
  the whole review job — the Orchestrator isolates each agent node and
  continues with the other four's findings; a failed LLM call (after its
  own retries) degrades to that agent's static findings plus a
  low-confidence advisory note instead of raising; GitHub API calls retry
  through `Retry-After`/rate-limit headers then backoff+jitter before
  giving up; every stage's latency is asserted against a budget in CI, not
  just measured in a benchmark; logging is structured JSON (`structlog`)
  end-to-end; and GitHub Actions runs the full suite (real
  TimescaleDB+pgvector+Redis containers) on every push/PR, blocking merges
  on failure.
- **Learning loop (Weekend 13):** a Celery Beat task polls GitHub every 15
  min for 👍/👎 reactions and whole-review dismissals on posted findings
  (plus a heuristic "was the suggested fix actually applied" check), and
  writes each as a `ReviewSignal` row. A nightly (3am) `LearningAgent` then
  EMAs each repo's `category_weights` toward its recent accept/reject
  ratio (α=0.3, clamped to [0.1, 2.0], ≥5 signals before a category moves
  at all) and raises a category's `severity_thresholds` one level whenever
  its findings at the current floor get rejected >80% of the time — both
  of which Synthesis (Weekend 11) already reads when ranking and filtering
  what gets posted. GitHub's REST API has no per-comment "resolved" flag
  (that's GraphQL-only), so a whole-review dismissal is the finest-grained
  reject signal available without a GraphQL client — documented as a
  deliberate scope call in ARCHITECTURE.md §5l, not an oversight.
- **React frontend (Weekend 14):** GitHub OAuth App login (`app/routers/auth.py`)
  issues a JWT the frontend holds in `localStorage` — deliberately a
  separate GitHub registration from the webhook GitHub App/`GITHUB_TOKEN`,
  so the browser never sees a real GitHub token. Two new read endpoints
  (`GET /api/repositories`, `GET /api/reviews/{id}`, `app/services/dashboard.py`)
  back the two core screens: **Repository Overview** (last review, a
  14-day review-count sparkline, and an acceptance-rate badge sourced from
  Weekend 13's `review_signals`) and **PR Review Detail** (a Monaco-rendered
  diff with severity-colored inline decorations mapped from the raw unified
  diff via `frontend/src/lib/diffLineMap.ts`, a `FindingCard` per finding,
  and a `ConflictBanner` that opens a `DebateModal` rendering the full
  3-turn debate log chat-style).
- **Frontend analytics + preferences + deployment (Weekend 15):** two more
  screens — **Analytics** (30-day acceptance line chart, active-findings
  severity pie, top-5 categories bar chart, a conflict table, all from a
  new `GET /api/repositories/{id}/analytics`) and **Team Preferences**
  (per-category weight sliders `0–2` and minimum-severity dropdowns,
  writing to a new, server-validated `PUT /api/repositories/{id}/preferences`
  — the same `repository_preferences` row Weekend 13's nightly Learning
  Agent also writes, with no reconciliation between a manual edit and the
  next EMA update). The UI itself moved to a plain data-dense table + thin
  top nav (Docker Desktop/pgAdmin-style) instead of a card grid. A
  DB-backed `/metrics` Prometheus endpoint and a complete, syntax-validated
  production Nginx+certbot `docker-compose.prod.yml` round out the
  deliverable — see TASKS.md's W15 entry for exactly what was and wasn't
  possible to verify without a live VPS.
- **Ablation study + final polish (Weekend 16):** the Defects4J-style
  dataset grew to 20 samples and an A→B→C→D ablation chain
  (`benchmarks/ablation.py`) measured what each capability actually adds
  — bug agent alone, then all 5 agents, then + conflict resolution, then +
  the learning loop. All four score 0/20, an honest result traced to the
  same root cause as Weekend 8's original finding: general logic-bug
  detection lives in the LLM stage, which needs an `OPENAI_API_KEY` this
  environment doesn't have. A separate mechanism demonstration (real
  conflict detection, a heuristic resolver, and repeated-signal EMA
  simulation) proves conflict resolution and the learning loop work
  correctly on their own terms, since this dataset's samples are too
  minimal to naturally produce conflicts. The user study protocol is
  written but not run (no real participants/deployment available); a
  final code-review pass found the codebase already clean, but writing
  `DEMO.md`'s timed walkthrough surfaced one real UX bug (Analytics/
  Preferences never showed which repo you were viewing), fixed on the
  spot.
- **Post-launch, from real usage (see LOCAL_SETUP.md):** this repo run
  locally against a real GitHub repo and a real LLM (via OpenRouter)
  surfaced what no stubbed-LLM test could — a conflict judge's
  `winning_agent` sometimes echoing a positional label instead of the
  real agent name, and every agent trusting its own LLM-echoed
  `file_path` over the already-known-correct one. Both fixed (see
  ARCHITECTURE.md §5p). Continued real use also surfaced that every
  conflict banner silently failed to render (a resolved conflict's two
  findings are never both `"active"`, but the API only ever returned
  `"active"` findings — §5p) and that there was no way to connect a new
  repo without a manual shell command — closed with a real GitHub OAuth
  App for login and a new **Add repository** picker (`GET
  /api/github/repos`, `POST /api/repositories`) that lists what the
  deployment's token can see and best-effort auto-creates the webhook
  (§5q).

See ARCHITECTURE.md for the full component/schema/prompt design and the list
of decisions made without an upstream spec to check them against.

## Agents

Every agent shares the same shape: a deterministic static stage (no network,
no API key) whose findings are emitted directly, plus an LLM stage that adds
reasoning/suggested fixes and can catch what the static tools can't — skipped
entirely when the static stage finds nothing (the static-first filter).

| Agent | Category | Static tools | Notes |
|---|---|---|---|
| `BugAgentV0` | `BUG` | Semgrep (`p/security-audit`) | Static stage is security-pattern-only — general logic bugs need the LLM stage (see Benchmark results below). |
| `SecurityAgentV0` | `SECURITY` | Bandit + regex/entropy secrets detector + NVD CVE lookup | Findings scored with a real CVSS v3.1 base+temporal calculation, not a heuristic multiplier. |
| `PerformanceAgentV0` | `PERFORMANCE` | radon (complexity/maintainability) + AST visitor | Flags nested loops, N+1 ORM calls, blocking calls in `async def`; framework-aware (django/flask/express/spring). |
| `CodeQualityAgent` | `QUALITY` | pylint (curated subset) + jscpd + AST SOLID checker | Flags God classes, long functions, deep nesting, copy-paste clones. |
| `TestCoverageAgent` | `TEST` | real `pytest --collect-only` + AST assertion-quality checker | Flags changed functions with no matching test name anywhere in the same PR, and weak tests (no assertions, `assertTrue(True)`, tautological asserts). |

## Benchmark results (Weekend 8)

`eval.py` is a reusable CLI: agent(s) + a labeled JSON dataset →
precision/recall/F1 CSV (same tool the Weekend 16 ablation study reuses).

```bash
python eval.py --agent security --dataset benchmarks/datasets/cvefixes_style.json --output benchmarks/results/security_cvefixes.csv
```

Neither Defects4J nor CVEfixes' real dataset was used — Defects4J needs a
Perl/Java/Maven/SVN toolchain and multi-GB per-project checkouts; the real
CVEfixes release is a ~10GB+ SQLite dump. Both are disproportionate to a
10-50-sample ask, so `benchmarks/datasets/` has honestly-labeled stand-ins
instead: 20 hand-built classic logic-bug samples (Defects4J-style, 10
added Weekend 16 to reach the plan's own "20 Defects4J samples" target)
and 50 generated samples across 8 CWE classes + 10 clean negatives
(CVEfixes-style). See ARCHITECTURE.md §5g for the full rationale.

| Benchmark | Agent | Result |
|---|---|---|
| Defects4J-style (20 samples) | BugAgentV0 (static stage) | **0/20 found.** Semgrep's security-audit ruleset correctly doesn't cover general logic bugs (off-by-one, inverted boolean, ...) — BugAgentV0's real bug-finding lives in its LLM stage, which needs an `OPENAI_API_KEY` not configured in this environment. |
| CVEfixes-style (50 samples) | SecurityAgentV0 (static stage) | **Recall 100% (40/40), precision 0.741, F1 0.851.** Recall @ precision≥0.7 achieves recall=1.0 at confidence threshold 0.6 — well above the 55% recall target. |
| Same 20 Defects4J-style samples | all 5 agents (Weekend 16's Ablation B) | Same 0 BUG-category matches, but 2 false positives from other agents' static stages (e.g. pylint catches) — a concrete illustration of why running agents in parallel finds more than any one agent alone, even though none of it counts toward *this* dataset's strict BUG-category scoring. |

Top false-positive category from the security benchmark: Bandit's own
`blacklist` notice (risky import, e.g. `import subprocess`) co-firing
alongside a more specific finding about that import's actual risky *usage*
elsewhere in the same file — a real signal for Weekend 11's Synthesis dedup
logic to suppress the redundant low-severity notice.

The same edge-case review (empty diff / binary files / huge functions) found
and fixed two real bugs: `unidiff` crashing on any diff mixing a binary-file
entry with a text entry (any real PR touching a binary file would have
crashed ingestion), and a huge single function's line-split fallback
duplicating its AST annotation onto every sub-chunk (17x duplicate findings
on a 5,000-line stress-test function). See TASKS.md's W08 entry for the full
writeup, including an unfixed performance finding (BugAgent/CodeQualityAgent
latency scaling with sub-chunk count on very large functions).

### Full pipeline latency (Weekend 11)

`tests/test_full_pipeline_five_prs.py` runs 5 differently-shaped PRs (plain
bug fix, SQL injection, N+1 query, a code-quality issue, a combined
multi-concern change) through the real end-to-end pipeline — real
Orchestrator, real static analysis for every agent, real Synthesis, real
poster formatting; only LLM stages and the conflict debate are stubbed (no
`OPENAI_API_KEY` here). **Measured: 4.4s–12.8s per PR, P95 well under the
90s target** — the 12.8s outlier is the SQL-injection PR, whose
CodeQualityAgent (pylint + jscpd) pass is consistently the slowest static
work, matching the same finding from Weekend 7's benchmark.

### Ablation study (Weekend 16)

```bash
python benchmarks/ablation.py
```

A → B → C → D, each stage adding one more capability, all measured on the
same 20-sample Defects4J-style dataset:

| Config | Precision | Recall | F1 | Notes |
|---|---|---|---|---|
| A: Bug agent only | 0.0 | 0.0 | 0.0 | static-only, no LLM |
| B: 5 agents | 0.0 | 0.0 | 0.0 | raw findings, unfiltered |
| C: + conflict resolution | 0.0 | 0.0 | 0.0 | 0 conflicts detected — this dataset's one-bug-per-sample design rarely puts two agents on the same location |
| D: + learning loop | 0.0 | 0.0 | 0.0 | ranking only, identical detection to C by construction |

**All zero, and that's the real finding, not a broken ablation**: every
sample's expected label is BUG category, and no agent's LLM stage runs
without an `OPENAI_API_KEY` this environment doesn't have — the ablation
correctly isolates that the LLM stage, not orchestration, is what this bug
class needs. Adding more agents, conflict resolution, or the learning loop
on top of a static-only pipeline cannot manufacture detections the static
stage was never going to make.

Since this dataset structurally can't exercise conflicts, the script also
runs a separate mechanism demonstration (real conflict detection via
MiniLM, a heuristic — not LLM — resolver, and Weekend 13's real
`compute_ema_weight`): a calibrated conflict pair is correctly detected
1/1, and simulating the same nightly accept/reject signal repeating shows
the posting order actually flip on night 6 — deliberately not a one-shot
flip, since the EMA is intentionally conservative (ARCHITECTURE.md §5l).

See ARCHITECTURE.md §5o for the full writeup, `DEMO.md` for a timed
walkthrough script, and `benchmarks/user_study_protocol.md` for the user
study protocol (not run — no real participants/deployment available here).

## Testing & CI (Weekend 12, frontend coverage added Weekend 15)

`backend/tests/test_integration_suite.py` runs the same 5 pipeline
scenarios above plus 5 edge cases (empty PR, deletion-only PR, binary file,
10-file PR, syntax-error PR) end-to-end through the real
`ingest_pull_request()` — not hand-built contexts — asserting each job
completes with no uncaught exception. `test_latency_regression_budgets.py`
pins the same per-stage budgets (ingest<3s, agents<50s, conflict<25s,
synthesis<10s, post<5s) as a fast unit test rather than only a benchmark
run. `.github/workflows/ci.yml` runs the full 310-test backend suite
against real `timescale/timescaledb-ha:pg16` + `redis:7-alpine` service
containers, then the 40-test frontend suite (Vitest + RTL, plus a
`tsc -b` typecheck), on every push/PR to `main` — caching pip/npm/
HuggingFace's MiniLM download to keep a warm-cache run under 5 minutes.
`benchmarks/ablation.py` isn't part of this suite — like `eval.py`, it's a
CLI evaluated by running it and reading real output, not a pass/fail unit
test. See CONTRIBUTING.md for how to run both suites locally and
ARCHITECTURE.md §5k for the full hardening writeup.

## Environment variables

See [.env.example](.env.example) for the full list with defaults. The only
ones you need to fill in yourself: `GITHUB_WEBHOOK_SECRET` (must match what
you register on the GitHub webhook), `GITHUB_TOKEN`, and `OPENAI_API_KEY` —
plus, if you want real login rather than a hand-issued JWT,
`GITHUB_OAUTH_CLIENT_ID`/`SECRET` (Weekend 14) and a real `JWT_SECRET`
(Weekend 14). `DOMAIN`/`CERTBOT_EMAIL` (Weekend 15) are production-only,
unused by local dev.
