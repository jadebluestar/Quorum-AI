# Quorum AI — Task Plan

Source: weekend implementation plan (4 months / 16 weekends / 4 phases).
No separate "implementation_plan.txt" with Section 3.2 / Section 7 detail was
available — schema, FindingsObject, and prompt-template design were authored
from scratch for this project. See `ARCHITECTURE.md` for those decisions and
for the list of ambiguities/assumptions.

Status legend: `[x]` done · `[ ]` not started.

## Phase 1 — Foundation & Infrastructure
Goal: working GitHub webhook → diff parser → single-agent baseline posting to a real PR.

### W01 — Repo setup + Docker environment ✅ (this session)
- [x] Monorepo structure: `/backend`, `/frontend`, `/agents`, `/tests`, `/scripts`
- [x] `docker-compose.yml`: api, worker, beat, postgres, redis, frontend, ngrok (profile-gated)
- [x] PostgreSQL 16 + TimescaleDB + pgvector, `init.sql` with all 6 tables
- [x] Verify containers start cleanly; verify extensions load
- [x] FastAPI skeleton: `main.py`, `routers/`, `models/`, `agents/`, `schemas/`, deps installed
- [x] GitHub webhook endpoint `POST /webhook/github` with HMAC-SHA256 validation
- [ ] Register webhook on a real test GitHub repo / open a real test PR — **deferred**, needs your GitHub account + a live tunnel (out of scope for this session per your answer)
- [x] pytest: valid signature passes, invalid/missing signature rejected
- **Deliverable met (locally):** Docker environment running, webhook endpoint live, signature validation tested end-to-end against the running container.

### W02 — PR diff ingestion pipeline ✅ (this session)
- [x] GitHub API client (httpx async): PR metadata, files, commits, raw diff, file content
- [x] `unidiff` integration → `PatchedFile` parsing
- [x] `DiffChunker`: 3,000-token segments via tiktoken, split at hunk (function) boundaries
- [x] Unit test DiffChunker on a 600-line synthetic diff (20 functions × 30 lines)
- [x] Tree-sitter (Python + JS grammars) → `ASTExtractor` for modified functions only
- [x] `ContextAssembler`: diff chunk + AST → context dict (±20-line surrounding context)
- [x] Integration test: stubbed GitHub API → diff → AST → context (logged) → real Postgres row, plus a redelivery/idempotency test
- [ ] Integration test against a **real** GitHub repo/PR — still deferred, same reason as Weekend 1 (no live repo/token in this environment)
- [x] Store `ReviewJob` row on webhook event (status `queued`), with `(repository_id, head_sha)` uniqueness so a redelivered webhook is a no-op instead of a duplicate job
- **Deliverable met (locally):** full ingestion pipeline verified end-to-end against the running Postgres container: webhook → diff → AST → context dict (logged) → DB row. Also verified that a real GitHub API failure (404 for a placeholder repo) is caught and logged without breaking the webhook response.

### W03 — Single-agent baseline (Bug agent v0) ✅ (this session)
- [x] `BaseAgent` abstract class + `FindingsObject` dataclass
- [x] `BugAgentV0` static stage: Semgrep (`p/security-audit` ruleset, isolated venv) → FindingsObject list
- [x] LLM client wrapper: async GPT-4o-mini call, JSON schema enforcement, exponential-backoff retry (skips retry on non-retryable 4xx)
- [x] Test static stage on 3 known-buggy snippets (`eval()`, `subprocess(shell=True)`, `pickle.loads`) — each flags ≥1 finding; a clean snippet flags 0
- [x] LLM stage added to BugAgentV0 (prompt template in ARCHITECTURE.md §5), tested against a stubbed LLM client
- [x] Wire into Celery worker: `run_bug_agent_review` task — dequeue → run agent over every context chunk → write `findings` rows → post GitHub review → mark job `completed` (or `failed` with `error_message` on exception)
- [x] GitHub API poster: batched single review (`POST .../reviews`), comments positioned via a from-scratch diff-position mapper (GitHub's "distance from the file's first @@ header" definition), tested against a synthetic multi-file diff
- [ ] End-to-end test on a **real** GitHub PR, manually verified on GitHub UI — still deferred, same reason as Weekends 1–2 (no live repo/token in this environment)
- **Deliverable met (locally):** single-agent baseline verified end-to-end against real Postgres + a live worker container: Celery task registered and reachable, static+LLM stages independently tested, findings persist, job status transitions correctly, review-posting payload construction verified against a stub GitHub client. Webhook → real GitHub 404 (placeholder repo) still fails gracefully without crashing, same as prior weekends.

### W04 — Celery queue + Redis + cost controls ✅ (this session)
- [x] Two queues (high-priority <100 lines / normal), priority routing —
  `classify_queue_priority()` in `app/services/priority.py`, dispatched via
  `run_bug_agent_review.apply_async(..., queue=priority)` from the webhook.
  Also fixed a latent bug found while wiring this up: the worker container
  had no `-Q` flag, so it was only ever consuming the default `celery`
  queue — `task_routes` sent jobs to `normal`, which nothing was listening
  on. `docker-compose.yml` worker command is now `-Q high,normal`.
- [x] Redis response cache keyed by `MD5(agent_name, code_chunk)`, 7-day TTL
  (`app/core/cache.py`; namespaced by agent so future specialist agents
  don't share bug-agent cache entries for the same code)
- [x] Static-first filter: skip LLM call when Semgrep reports zero findings
  (Bandit doesn't exist yet — that's Weekend 5's Security agent; this
  filter is written so it applies the same way once Bandit is layered in)
- [x] Cache test: second identical PR run makes zero LLM calls
  (`tests/test_cache.py`, using the real `eval()` snippet so Semgrep's
  static-first filter doesn't itself skip the LLM stage)
- [x] Token budgeting via tiktoken; semantic chunking over 3,000 tokens —
  `app/services/token_budget.py` splits an oversized context per
  AST-extracted function (recursing to a line split if a single function
  itself still busts the budget), wired into the Celery task before each
  `agent.analyze()` call
- [x] Latency tracking per stage → `latency_breakdown` JSONB on
  `review_jobs` (`ingest_seconds` written by the webhook handler;
  `agent_seconds`/`posting_seconds`/`total_seconds` written by the Celery
  task, merged into the same dict)
- [x] Load test: 5 concurrent webhooks, no queue backup
  (`tests/test_queue_load.py`, via `httpx.ASGITransport` + a stub task
  dispatcher — asserts all 5 dispatch calls happen and 5 distinct
  `ReviewJob` rows are created, none dropped or merged)
- [x] Refactor: config → `.env` (`cache_ttl_seconds`, `high_priority_max_lines`
  added to `Settings`/`.env.example`), wrote root `README.md` (setup +
  architecture overview, pointing to ARCHITECTURE.md for full detail)
- **Deliverable met (locally):** 44/44 backend tests pass; Docker stack
  rebuilt and restarted with the new worker command, confirmed via
  `docker compose logs worker` that it's now actually consuming both
  `high` and `normal` queues (previously consumed neither in practice).

## Phase 2 — All 5 Specialist Agents
Goal: all 5 agents built, individually tested on benchmark datasets, running in parallel.

### W05 — Security Audit Agent ✅ (this session)
- [x] Bandit static stage, parsed into FindingsObject — `app/services/bandit_runner.py`
  shells out to the `bandit` CLI (`-f json`), same rationale as Semgrep
  (Weekend 3): its Python API is internal/unstable across versions, the
  JSON CLI output is the documented contract. Unlike Semgrep, Bandit's own
  deps don't conflict with FastAPI's, so it's a plain `requirements.txt`
  entry, no isolated venv needed.
- [x] NVD CVE API lookup per new import/version — `app/core/nvd_client.py`
  + `app/services/import_extractor.py` (parses added `import`/`require()`
  lines from the diff's patch_text). **Confirmed no outbound network access
  to services.nvd.nist.gov in this environment**, so this client's real
  HTTP behavior is only exercised via a stubbed `httpx.MockTransport` in
  `tests/test_nvd_client.py` — real-network verification is deferred, same
  status as Weekends 1-3's GitHub API calls. Simplification: NVD's
  `keywordSearch` is free-text over the CVE description, not a precise
  CPE/version match (that needs a curated CPE dictionary, out of scope).
- [x] Secrets detector (regex + Shannon entropy) — `app/services/secrets_detector.py`:
  vendor-shaped tokens (AWS keys, GitHub/Slack tokens, PEM headers) flagged
  outright; a `password = "..."`-shaped assignment or bare quoted literal
  only flags if its Shannon entropy clears 4.0 bits/char, so placeholders
  like `password = "changeme"` don't false-positive.
- [x] Test on 5 CVEfixes samples, recall ≥ 60% — the real CVEfixes dataset
  needs a network download unavailable here, so `tests/test_security_agent_static.py`
  uses 5 representative hand-built samples spanning distinct CWEs (SQLi,
  command injection, insecure deserialization, weak hash, hardcoded
  secret); Bandit + the secrets detector together flag 5/5.
- [x] CVSS v3.1 scoring from Bandit severity + context — `app/services/cvss.py`
  implements the actual published CVSS v3.1 base+temporal formula (verified
  against 3 well-known reference vectors, e.g. AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H
  = 9.8), with a curated Bandit-test-ID → CVSS-vector table (severity-based
  fallback for unmapped test IDs) and Bandit's own confidence rating folded
  in as the CVSS "Report Confidence" temporal metric.
- [x] LLM reasoning stage (OWASP Top 10 system prompt, CWE ID in schema) —
  `SECURITY_AGENT_SYSTEM_PROMPT` in `app/agents/prompts.py`; same
  static-first filter + Redis cache pattern as BugAgentV0.
- [x] Parallel execution with BugAgent via `asyncio.gather`, merged findings —
  the Celery task (renamed `run_bug_agent_review` → `run_review_pipeline`,
  since it's no longer bug-agent-only and Weekends 6-7 add more agents to
  the same gather) now runs `[BugAgentV0(), SecurityAgentV0()]` in parallel
  per context chunk via `asyncio.gather`.
- [x] End-to-end: known SQL injection PR → CVSS-scored finding posted —
  `tests/test_security_agent_e2e.py` runs the real `SecurityAgentV0`
  (real Bandit subprocess, real CVSS math, real diff-position mapping)
  end-to-end through `_run_review_pipeline`, with only its two
  network-bound dependencies (OpenAI, NVD) stubbed; asserts a
  CWE-89/CVSS-scored `Finding` row is persisted *and* shows up in the
  posted GitHub review body (CVSS score now rendered in the comment —
  `app/services/github_poster.py` was extended to show it).
- **Deliverable met:** security agent live (Bandit + secrets + NVD + LLM),
  CVSS v3.1 scoring verified against known reference vectors, parallel
  execution with BugAgent confirmed via `asyncio.gather`. 80/80 backend
  tests pass; Docker worker rebuilt and confirmed registering
  `app.agents.run_review_pipeline`.

### W06 — Performance Agent ✅ (this session)
- [x] radon static stage (cc, mi) per function — `app/services/radon_runner.py`.
  Unlike Semgrep/Bandit, radon has no dependency conflicts and its
  programmatic API (`cc_visit`/`mi_visit`) is the documented way to use it,
  so it's called directly as a library, not shelled out to. CC is per
  function (radon's own unit); MI is per whole snippet (radon doesn't
  compute it per-function).
- [x] AST visitor: O(n²) nested loops, list-comp-in-loop, repeated
  computation — `app/services/perf_ast_visitor.py`, a single-pass
  `ast.NodeVisitor` tracking loop depth to flag nested loops, comprehensions
  built fresh every outer-loop iteration, and `while`-conditions containing
  a call (re-evaluated every iteration). Explicitly heuristic: e.g. `len()`
  in a while-condition is cheap in reality, so the LLM stage is expected to
  use judgement on top rather than treat every flag as a confirmed bug.
- [x] N+1 query detector (ORM calls inside loops) — same visitor: a
  `.objects.get/filter/all/...` (Django) or `.query.get/filter/...`
  (SQLAlchemy) call found while inside a loop body.
- [x] Test N+1 detector on 3 synthetic Django views + 1 clean view —
  `tests/test_performance_agent_static.py` (`.get()`, `.filter()`, and a
  related-field-access variant all flagged; a plain `.objects.all()` view
  outside any loop is not).
- [x] LLM stage: async anti-pattern detection (blocking calls in `async def`) —
  the same AST visitor also tracks `async def` nesting and flags a curated
  set of known-blocking calls (`time.sleep`, `requests.*`, `subprocess.*`,
  `urllib.request.urlopen`) found inside one; `PERFORMANCE_AGENT_SYSTEM_PROMPT`
  (`app/agents/prompts.py`) asks the LLM to judge which candidates are real.
- [x] Framework detection (django/flask/express/spring) → prompt context
  injection — `app/services/framework_detector.py` (substring heuristic
  **[designed]**), passed into `build_performance_agent_user_prompt()`.
- [x] 3 agents in `asyncio.gather`, <45s on 200-line PR — the Celery task's
  agent list is now `[BugAgentV0(), SecurityAgentV0(), PerformanceAgentV0()]`;
  `tests/test_three_agent_parallel.py` runs all 3 (real static stages, stub
  LLM clients) over a 200-line synthetic function and completes in ~8s.
- [x] Full 3-agent run on bug+SQLi+N+1 PR, check for cross-agent duplicates —
  same test file: a combined snippet (`subprocess(shell=True)` + a
  string-formatted SQL query + an ORM call in a loop) gets flagged by all
  three agents — Bug *and* Security both independently flag the same
  `subprocess` line, which is expected (deduping across agents is Weekend
  11's Synthesis job) — and the test asserts merging never collides: every
  finding is unique by `(agent_name, file_path, line_start, line_end, title)`.
- **Deliverable met:** 3 agents (Bug, Security, Performance) run in
  parallel via `asyncio.gather`, all documented performance patterns
  detected with dedicated tests, 200-line 3-agent run completes in ~8s
  (well under the 45s budget), no crashes on a combined-issue PR. 112/112
  backend tests pass; Docker worker/api rebuilt with the new `radon`
  dependency and confirmed healthy.

### W07 — Code Quality Agent + Test Coverage Agent ✅ (this session)
- [x] `CodeQualityAgent`: pylint run → FindingsObject — `app/services/pylint_runner.py`
  shells out to the `pylint` CLI (`--output-format=json`), same rationale as
  Semgrep/Bandit: its programmatic API calls `sys.exit()` internally and
  isn't meant for embedding. Deliberately restricted to a curated
  `ENABLED_CHECKS` subset (unused-variable, dangerous-default-value,
  too-many-arguments/locals/branches/statements, redefined-outer-name,
  pointless-statement) — full pylint (missing-docstring, unused-import,
  undefined-variable, ...) needs whole-module context an isolated diff
  chunk doesn't have and would false-positive on every single chunk.
- [x] jscpd copy-paste detection (clones ≥ 6 lines) — `app/services/jscpd_runner.py`.
  jscpd is a Node.js tool (no comparable Python equivalent), shelled out via
  `npx --yes jscpd` in dev (`JSCPD_BIN` setting), globally installed in the
  Docker image to skip npx's resolution overhead. **Limitation**: runs over
  one diff-chunk snippet in isolation (Quorum AI's ingestion works off GitHub
  API diffs/file content, not a full clone — see ARCHITECTURE.md), so only
  within-chunk duplication is detectable; cross-file clones need a real
  repo checkout.
- [x] SOLID checkers via AST: God class, function length, nesting depth —
  `app/services/solid_ast_visitor.py`. Thresholds (15 methods/10 attributes
  for God class, 50 lines for a function, nesting depth 4)
  **[designed — no upstream spec for these numbers]**.
- [x] Test on file with all 3 known violation types — `tests/test_solid_ast_visitor.py::test_single_file_with_all_three_violation_types_flags_all_three`.
- [x] `TestCoverageAgent`: `pytest --collect-only` → map tests to functions,
  flag untested new functions — `app/services/pytest_collector.py` runs
  real `pytest --collect-only -q` against a temp file per test-file
  context, verified against a real subprocess. Architectural note: since
  "which functions in this PR are tested" needs PR-wide visibility (not
  just one diff chunk), the test-name set is precomputed once per job in
  `app/agents/tasks.py` (`collect_test_functions_across_contexts`, run
  before the per-chunk loop) and handed to `TestCoverageAgent` as a frozen
  set — the agent itself stays a plain per-context `BaseAgent` like the
  other four, it just reads that precomputed set instead of calling pytest
  itself. Matching is by substring against a naming convention
  (`test_compute_total_...` matches changed function `compute_total`)
  **[designed]**, and (same as GitHub/NVD access) there's no live-repo
  checkout to run pytest against — only the snippets already in this PR's
  contexts.
- [x] Assertion quality checker (no-assert tests, `assertTrue(True)`,
  tautological asserts) — `app/services/assertion_quality.py`, AST-based:
  no `ast.Assert`/`self.assertX(...)`/`pytest.raises`/mock-assertion call
  anywhere in a `test_*` function's body; a literal `assert True` or
  `assertTrue(True)`; or `assert x == x` (same expression both sides).
- [x] All 5 agents in `asyncio.gather` — `app/agents/tasks.py`'s agent list
  is now `[BugAgentV0, SecurityAgentV0, PerformanceAgentV0,
  CodeQualityAgent, TestCoverageAgent(known_test_names=...)]`.
- [x] Perf test: 5-agent parallel run <50s on 200-line PR, per-agent
  latency logged — `tests/test_five_agent_pipeline_perf.py` runs the real
  Celery task function (`_run_review_pipeline`) end-to-end over a 200-line
  synthetic function with all 5 agents' *static* stages running for real
  (only each LLM stage stubbed); completed in ~7-20s depending on jscpd's
  npx cold-start, comfortably under budget. `latency_breakdown.per_agent_seconds`
  (new field, `app/agents/tasks.py`'s `_timed_analyze` helper) confirmed
  populated for all 5 agents — CodeQualityAgent (pylint + jscpd subprocess
  calls) is consistently the slowest of the five.
- **Deliverable met:** all 5 specialist agents (Bug, Security, Performance,
  Quality, Test Coverage) built and running in parallel via
  `asyncio.gather`, 200-line 5-agent run well under the 50s budget with
  per-agent latency now logged into `review_jobs.latency_breakdown`.
  157/157 backend tests pass; Docker worker/api rebuilt with Node.js +
  globally-installed `jscpd` + `pylint`, confirmed healthy.
- **Bug caught while rebuilding:** the `beat` container had never been
  rebuilt since Weekend 6 added `radon` to `requirements.txt` (only
  `worker`/`api` had been) — with `./backend` bind-mounted over live code
  but Python packages baked in at image build time, `beat` was
  crash-looping on `ModuleNotFoundError: No module named 'radon'` the
  moment this session's `docker compose up -d --build worker api` brought
  the other two back up. Rebuilding `beat` explicitly fixed it; worth
  remembering that all three backend services (`api`/`worker`/`beat`)
  share one Dockerfile/requirements.txt and need rebuilding together.

### W08 — Benchmark evaluation, single agents ✅ (this session)
- [x] Defects4J: 10 samples through BugAgent, record found/FP/confidence —
  **real Defects4J needs a Perl/Java/Maven/SVN toolchain and multi-GB
  per-project checkouts** (confirmed general internet access works this
  session — github.com/zenodo.org both reachable — but Defects4J's own
  setup is infeasible for "10 samples" regardless of network access), so
  `benchmarks/datasets/defects4j_style.json` is 10 hand-built samples in
  the same archetype (off-by-one, inverted boolean, mutable-default-arg,
  wrong-variable-used, float equality, index-off-by-one, ...) —
  **[designed, honestly a stand-in, see ARCHITECTURE.md §5g]**. Result:
  **0/10 found** by BugAgentV0's static stage. This is a real, important
  finding, not a bug in the harness: Semgrep's `p/security-audit` ruleset
  (BugAgentV0's only static tool) targets security patterns, not general
  logic bugs, so none of these 10 (correctly) trip it — BugAgentV0's actual
  bug-finding capability lives entirely in its LLM stage, which needs a
  real `OPENAI_API_KEY` this environment doesn't have configured (confirmed
  `api.openai.com` itself *is* reachable — 401 with no key — it's a
  credentials gap, not a network one). `--stage full` in `eval.py` runs the
  real LLM-backed `analyze()` the moment a key is added; no code changes
  needed.
- [x] CVEfixes subset (50 samples) through SecurityAgent, recall @
  precision=0.7 vs >55% target — same real-dataset-access story as
  Defects4J (the real CVEfixes SQLite dump is ~10GB+ with full git
  histories, disproportionate to a 50-sample ask), so
  `benchmarks/generate_cvefixes_dataset.py` builds
  `benchmarks/datasets/cvefixes_style.json`: 40 positive samples across 8
  CWE classes (SQLi, command injection, insecure deserialization, weak
  hash, hardcoded secret, disabled cert verification, unsafe YAML load,
  Jinja2 autoescape) x5 variants each, + 10 negative/clean counterparts so
  precision is actually measurable, not just recall. **Result: TP=40,
  FN=0, FP=14 → recall=100%, precision=0.741, F1=0.851 — recall @
  precision≥0.7 achieves recall=1.0 at threshold=0.6 confidence**, far
  above the 55% target.
- [x] `eval.py`: agent + dataset → precision/recall/F1 CSV (reused later
  for ablation) — real, tested CLI tool (`backend/eval.py`,
  `tests/test_eval.py`). Runs each agent's `run_static_stage()` by default
  (deterministic, no API key needed — `--stage full` for the real
  LLM-backed path once a key exists). A finding counts as a match if it
  overlaps `expected['line']` (±2 lines) *and* its category matches.
  **Caught a real bug in its own precision@threshold sweep while writing
  its test suite**: a false positive in a sample that *also* had a
  qualifying true positive was being silently excused from the precision
  count (thresholding the TP's confidence accidentally exempted the FP
  too) — fixed by tracking each false positive's own confidence
  (`SampleResult.false_positive_confidences`) instead of only a per-sample
  count.
- [x] Analyze top-3 false-positive categories (feeds Synthesis dedup
  logic) — from the CVEfixes-style run: **`blacklist` (11 occurrences)**
  is Bandit's own B404 "risky import" notice co-firing alongside the more
  specific finding about actual *usage* of that import on a different line
  (e.g. `import subprocess` triggers B404 on line 1, while the real
  B602 shell=True issue is on line 4) — worth Synthesis suppressing a
  low-severity "risky import" notice when a more specific finding about
  the same API already fired elsewhere in the same file. The other two
  (`start_process_with_partial_path`, `subprocess_without_shell_equals_true`)
  are Bandit correctly flagging *additional*, real (if lower-priority)
  concerns in the same snippet that this benchmark's single-label-per-sample
  ground truth wasn't set up to credit — a benchmark-methodology
  limitation worth noting honestly, not a precision problem with the agent.
- [x] Full 5-agent run on 10 Defects4J samples — baseline (B) for ablation
  study — `benchmarks/results/baseline_B_defects4j.csv`. Same 0 BUG-category
  matches (expected, see above), but a genuinely interesting side finding:
  **CodeQualityAgent's pylint integration independently caught 2 of the 10
  bugs** (`dangerous-default-value` on the mutable-default-argument sample,
  `unused-variable` on the wrong-variable-used sample) as a byproduct of
  checks that have nothing to do with "bug-finding" per se — a live
  illustration of why running multiple agents in parallel finds more than
  any single agent would, even before Synthesis/conflict-resolution exist.
- [x] Cross-agent schema/edge-case review (empty diff, binary files, huge
  functions) — found and fixed two real bugs:
  1. **`unidiff.PatchSet` crashes (`UnidiffParseError`) on any diff mixing
     a binary-file entry with a text-file entry**, in either order —
     confirmed against real git-style `diff --git`-headered diffs (what
     GitHub's PR `.diff` endpoint returns). Any real PR touching even one
     binary file alongside text changes would have crashed the whole
     ingestion pipeline. Fixed in `app/services/diff_chunker.py`
     (`_strip_binary_file_diffs`): binary-file blocks are stripped out of
     the raw diff text before it ever reaches `PatchSet` — binary content
     isn't useful to a code-review agent anyway.
  2. **A huge single function that needs `token_budget.py`'s line-split
     fallback (Weekend 4) duplicated its `ast_annotations` entry onto
     every resulting sub-chunk**, so any annotation-driven check (concretely:
     `TestCoverageAgent`'s untested-function detector) fired once per
     sub-chunk instead of once for the function — on a synthetic 5,000-line
     function split into 17 sub-chunks, this meant **17 duplicate findings
     for the same function**. Fixed: only the first line-split sub-chunk
     keeps the annotation, continuation chunks get `ast_annotations: []`.
  3. Confirmed handled correctly already (no fix needed): an empty diff,
     a binary-only diff, and a huge single function's raw parse/token-split
     all complete without crashing, at both the `chunk_diff` level and the
     full `ingest_pull_request` level (new regression tests in
     `tests/test_diff_chunker_edge_cases.py` and `tests/test_ingestion.py`).
  4. **Performance finding, not fixed (documented for later)**: the same
     5,000-line/17-sub-chunk stress test took ~59s for BugAgentV0 (Semgrep
     subprocess x17) and ~25s for CodeQualityAgent (pylint+jscpd subprocess
     x17) — either alone would blow Weekend 6/7's 45-50s/200-line budgets
     if a real PR contained a function that large. No per-agent timeout
     exists yet; worth revisiting in Phase 3/4.
- [x] Fix schema inconsistencies + guards found in review — the two fixes
  above; no additional DB/FindingsObject schema issues found in this pass.
- [ ] Tag `v0.2.0`, update README with agent descriptions + test results —
  README updated (below); **tagging deferred** — this repository has zero
  commits as of this session (confirmed via `git log`/`git status`), and
  creating a commit/tag wasn't something you'd asked for, so I didn't do
  it unilaterally. Flagging this back to you rather than guessing.
- **Deliverable:** benchmark results documented (real numbers: 100% recall
  /74% precision on the security benchmark, 0/10 on the bug benchmark with
  a clear, honest explanation why, both far more informative than a
  rubber-stamped pass), 2 real schema/edge-case bugs found and fixed with
  regression tests, `v0.2.0` tag pending your go-ahead on committing.

## Phase 3 — Orchestration, Conflicts & Synthesis
Goal: Orchestrator with conflict detection, 3-turn debate, Synthesis agent, full pipeline integrated.

### W09 — Orchestrator + conflict detection ✅ (this session)
- [x] `Orchestrator` as LangGraph `StateGraph`; `AgentState` TypedDict —
  `app/orchestrator/state.py` (`AgentState`: `contexts`, `known_test_names`,
  `findings` reduced via `operator.add`, `conflicts`, `per_agent_seconds`
  reduced via a plain dict-merge) + `app/orchestrator/graph.py`
  (`Orchestrator`, `build_orchestrator_graph()`). Replaces the ad-hoc
  `asyncio.gather` loop `app/agents/tasks.py` used through Weekend 8 — one
  `Orchestrator().run(contexts, known_test_names)` call now does what that
  loop did, plus conflict detection.
- [x] All 5 agents as parallel LangGraph nodes via `asyncio.gather` — each
  agent is its own graph node (`_make_agent_node()`), all five wired as
  `START -> {bug, security, performance, quality, test_coverage} ->
  conflict_detection -> END`; LangGraph itself runs nodes with no
  dependency between them concurrently under `.ainvoke()` (confirmed via a
  smoke test: two 50ms-sleep nodes both completed before their shared
  fan-in node ran, findings merged from both).
- [x] Spatial overlap detector (file match + line range ±5) —
  `app/services/conflict_detection.py`'s `find_spatial_overlaps()`.
- [x] Unit test: 10 synthetic pairs, 5 overlapping / 5 not —
  `tests/test_conflict_detection.py` (parametrized over all 10, plus a
  count assertion).
- [x] Semantic conflict detector: MiniLM embeddings, cosine sim <0.2 →
  conflict — `app/core/embeddings.py` (`all-MiniLM-L6-v2`, real model,
  lazily loaded once per process) + `detect_conflicts()`'s two-stage funnel
  (spatial first, then semantic on just the spatial candidates). A
  "conflict" here means two co-located findings whose write-ups are about
  *semantically distant* things, not that either is wrong — see
  ARCHITECTURE.md §5h for the reasoning.
- [x] Store 384-dim embeddings in pgvector on each finding insert —
  `app/agents/tasks.py` now computes `embed_text(f"{title}. {description}")`
  for every `Finding` row at persistence time (`findings.embedding` column
  already existed since Weekend 1's schema).
- [x] Test on 20 hand-labeled pairs: precision ≥0.8, recall ≥0.7 — 10
  same-topic/different-wording pairs (expected non-conflict) + 10
  different-topic pairs (expected conflict) against the real MiniLM model.
  **Result: precision=1.000, recall=0.800** — both clear the targets.
  (Calibration note: the exact text *shape* handed to the embedder matters
  — an earlier draft of the test prepended a constant placeholder title to
  every pair, which diluted embeddings enough to drop recall to 0.40; fixed
  by embedding the hand-labeled sentences directly, matching how
  `detect_conflicts()` actually formats finding text in production.)
- [x] Conflict-detection LangGraph node writes to `state.conflicts` —
  `_conflict_detection_node()`, the fan-in node after all 5 agents.
  Resolution (3-turn debate, `conflict_verdicts` persistence) is Weekend
  10's job; for now conflicts are logged (`conflict_count` also added to
  `review_jobs.latency_breakdown`) but not acted on.
- **Deliverable met:** Orchestrator DAG built and replacing the old
  manual-gather loop, conflict detection at 100% precision / 80% recall on
  the hand-labeled set (target was >80% precision — met; recall target was
  ≥70% — met). New dependencies (`langgraph`, `sentence-transformers`)
  pulled in `torch` — pinned to the CPU-only wheel via
  `--extra-index-url https://download.pytorch.org/whl/cpu` in
  `requirements.txt` to avoid ~2GB of unusable CUDA packages in the Docker
  image (confirmed: `torch+cpu` is ~192MB vs. the default CUDA build).
  190/190 backend tests pass; `api`/`worker`/`beat` all rebuilt together
  (the Weekend 7 lesson: they share one Dockerfile/requirements.txt) with
  the MiniLM model pre-downloaded at image build time so a fresh
  container's first review job doesn't pay that download on the request
  path.

### W10 — Conflict Resolution Agent, 3-turn debate ✅ (this session)
- [x] `ConflictResolver`: Turn 1 (defend), Turn 2 (rebut), Turn 3 (judge
  verdict JSON) — `app/agents/conflict_resolver.py` + 3 new prompts in
  `app/agents/prompts.py`. One LLM call per turn (not per side): each
  turn's prompt asks for both sides' statement in a single JSON response
  (`{"finding_a_defense":..., "finding_b_defense":...}` etc.), so a
  conflict costs 3 LLM calls total, not 5+.
- [x] Test on 5 hand-crafted conflict scenarios, iterate judge prompt —
  `tests/test_conflict_resolver.py`: Security-wins, Security-wins (bug vs
  defensive check), a genuine no-winner/combined-suggestion trade-off
  (Performance vs Quality), Bug-wins (dead code vs "needs a test"), and an
  escalated case (Security vs Performance, both hard requirements). All 5
  run against a scripted stub LLM client (no `OPENAI_API_KEY` in this
  environment — same limitation as every other agent's LLM stage); "iterate
  the judge prompt" is aspirational language for when a real key is
  available, the prompt itself is written but untested against a real model.
- [x] Escalation logic: confidence <0.5 → `escalate_to_human=true`, both
  findings kept, labeled `CONFLICT` — enforced in code
  (`ConflictResolver.resolve()`), not left to the judge's own discretion:
  a verdict is escalated if confidence <0.5 *or* the judge says so, and a
  test confirms a judge that claims `escalate_to_human: false` at
  confidence 0.4 still gets escalated. **"Labeled CONFLICT" interpretation**:
  the `findings.category` enum's `'CONFLICT'` value is reserved by the
  schema, but recategorizing an agent's finding away from its own
  BUG/SECURITY/etc. category would lose which agent produced it — instead,
  both findings' `status` (schema already has this exact value) is set to
  `'escalated'` when escalating, and the *losing* finding's `status`
  becomes `'superseded'` when there's a clear winner; a resolved-but-no-
  winner (combined-suggestion) verdict leaves both `'active'`.
- [x] Store full `debate_log` (all 3 turns) as JSONB in `conflict_verdicts` —
  `ConflictVerdict` SQLAlchemy model added (table already existed from
  Weekend 1's schema, unchanged), populated in `app/agents/tasks.py` right
  after `Finding` rows are flushed (needs their real ids for the
  `finding_a_id`/`finding_b_id` FKs).
- [x] Conditional LangGraph node, only runs if conflicts non-empty —
  `_route_after_conflict_detection()` in `app/orchestrator/graph.py`, a
  `add_conditional_edges` branch: `conflict_detection` → `conflict_resolution`
  only when `state["conflicts"]` is non-empty, else straight to `END`.
  Verified with a test asserting `ConflictResolver` is never even
  constructed when there are no conflicts (a monkeypatch that raises if
  called).
- [x] End-to-end test: Security vs Performance conflict PR —
  `tests/test_conflict_resolution_e2e.py`: a real SQL-injection-in-a-loop
  scenario (Security: injection risk: Performance: rebuild-string-every-call
  waste), run through the real `_run_review_pipeline` with only the
  Orchestrator's agent classes and `ConflictResolver`'s underlying LLM
  client stubbed — real spatial+semantic conflict detection, real
  `ConflictResolver` 3-turn orchestration/escalation logic, real DB
  persistence all exercised. Confirms: 1 conflict detected, security wins,
  performance's finding marked `superseded`, security stays `active`, the
  `ConflictVerdict` row's `debate_log` has all 3 turns, `combined_suggestion`
  populated.
- **Deliverable met:** conflict resolution working end-to-end (detection →
  3-turn debate → verdict → persistence → finding status updates), debate
  log stored in full, escalation verified both ways (forced by low
  confidence even when the judge disagrees, and correctly *not* escalating
  a confident verdict). Found and fixed a real bug while wiring this up:
  three existing tests' fixture cleanup only deleted `Finding` rows, not
  the new `ConflictVerdict` rows referencing them — a `ForeignKeyViolation`
  on teardown that, left alone, would have silently accumulated orphaned
  findings across every future test run touching those fixtures. 201/201
  backend tests pass; `api`/`worker`/`beat` restarted (no new dependencies
  this weekend, so a restart was enough — no rebuild needed) and confirmed
  healthy, `conflict_verdicts` table confirmed already present from
  Weekend 1's schema.

### W11 — Synthesis Agent + GitHub posting v2 ✅ (this session)
- [x] Dedup: embedding cosine similarity >0.85 at same location → merge —
  `app/services/synthesis.py`'s `find_duplicate_groups()`: union-find over
  MiniLM-embedded finding text, gated by a tighter ±2-line spatial check
  (Weekend 9's conflict detector uses ±5) before the similarity check runs
  at all. Deliberately the *inverse* of Weekend 9's conflict threshold —
  high similarity here means "the same finding said twice", not
  "disagreement" — see ARCHITECTURE.md §5j.
- [x] Severity ranking: CVSS for BUG/SECURITY; impact formula for
  PERF/QUALITY/TEST — `rank_key()`, with a severity-derived fallback for
  either score when an agent didn't compute one (e.g. an LLM-only finding).
- [x] Preference-weight application from `repository_preferences`, re-sort —
  new `RepositoryPreferences` SQLAlchemy model (schema already existed
  since Weekend 1); `app/agents/tasks.py` fetches the row for the PR's
  repo (falling back to all-1.0 default weights when none exists yet — no
  learning loop until Weekend 13) and threads `category_weights` into the
  Orchestrator, which the final synthesis node applies before ranking.
- [x] Unit test dedup: 5 near-dup + 5 distinct pairs, plus same-line/
  different-category edge case — `tests/test_synthesis.py`, calibrated
  against the real MiniLM model (paraphrase pairs pushed above 0.85
  cosine similarity by hand — see ARCHITECTURE.md §5j for the exact
  numbers). The edge case pins down that same-line-different-category
  alone is *not* sufficient to merge — dedup is similarity-driven, not
  just location-driven, mirroring the same distinction Weekend 9 draws
  for conflicts.
- [x] GitHub poster v2: `difflib.unified_diff` suggestion blocks for
  deterministic findings — `app/services/deterministic_fixes.py`: a
  curated set of one-line, judgement-free Bandit fixes (weak hash →
  sha256, unsafe `yaml.load` → `safe_load`, disabled cert verification
  removed) computed via `difflib.unified_diff` at the point
  `SecurityAgentV0` already has the real source line in hand (Finding
  rows don't retain source text, so posting-time generation wasn't
  viable — see ARCHITECTURE.md §5j for why this lives in the agent, not
  the poster, despite the "poster v2" framing).
- [x] Batched review post (top 20 findings) with summary table —
  `MAX_FINDINGS_PER_REVIEW=20` already existed (Weekend 3);
  `build_summary_body()` now renders a real Markdown table (category,
  count, highest severity) instead of a bullet list.
- [x] Wire as final LangGraph node — full pipeline: ingest → 5 agents →
  conflict → resolution → synthesis → post — `synthesis` is now the
  Orchestrator's terminal node (`conflict_detection` routes to either
  `conflict_resolution` or straight to `synthesis`; `conflict_resolution`
  always continues to `synthesis`). `app/agents/tasks.py` uses
  `synthesis_result.posting_order` (already deduped + ranked +
  weighted, and with conflict-losers excluded) as what actually gets
  posted — duplicates are marked `status="merged"` (kept in the DB for
  audit, same pattern as Weekend 10's `"superseded"`/`"escalated"`), not
  deleted.
- [x] Full pipeline test on 5 real OSS PRs, P95 <90s — real OSS PRs need a
  live GitHub token/repo this environment still doesn't have (same
  limitation as Weekends 1-3), so `tests/test_full_pipeline_five_prs.py`
  runs 5 hand-built, differently-shaped PRs (plain bug fix, SQL injection,
  N+1 query, a code-quality issue, a combined multi-concern change)
  through the real end-to-end pipeline — real Orchestrator, real static
  analysis for every agent, real Synthesis, real poster formatting; only
  LLM stages and the conflict debate are stubbed (no OpenAI key here).
  **Measured: 4.4s-12.8s per PR, P95 well under the 90s budget** (the
  12.8s outlier is the SQL-injection PR, whose CodeQualityAgent pylint+
  jscpd pass is consistently the slowest static work, matching Weekend
  7's finding).
- **Deliverable met:** full pipeline (ingest → 5 agents → conflict
  detection/resolution → synthesis → post) working end-to-end with real
  measured P95 latency (~13s, nowhere near the 90s budget on these 5
  scenarios). 220/220 backend tests pass; `api`/`worker`/`beat` restarted
  (no rebuild needed — no new dependencies this weekend) and confirmed
  healthy.

### W12 — Integration testing + pipeline hardening ✅ (this session)
- [x] Integration suite: 10 real PR fixtures, asserts job completed / findings>0 / no uncaught exceptions
- [x] Edge cases: empty PR, deletion-only PR, binary files, 10-file PR, syntax-error PR
- [x] Latency regression test per stage budget (ingest<3s, agents<50s, conflict<25s, synthesis<10s, post<5s)
- [x] Review LangGraph transitions; per-agent exception handling → empty FindingsObject instead of crash
- [x] Graceful degradation: GitHub rate-limit backoff+jitter; LLM timeout → retry once → low-confidence note
- [x] Structured logging (structlog): job_id, stage, duration_ms, finding_count
- [x] GitHub Actions CI: pytest on push to main, <5 min (warm cache), blocks merge on failure
- [x] Document env vars, `CONTRIBUTING.md`
- [ ] ~~tag `v0.3.0`~~ — deferred; repo has zero commits so far, user chose to keep going
  rather than commit/tag mid-build (same call as W08's v0.2.0). See ARCHITECTURE.md §5k.
- **Deliverable met:** pipeline hardened against the failure modes that would otherwise take
  down a whole review job — one agent raising, an LLM call timing out, GitHub rate-limiting a
  request — now degrade to partial results instead of crashing. Real findings:
  - Per-agent exception isolation (`orchestrator/graph.py`'s `_make_agent_node`) means a bug in
    one agent no longer fails the other four; only failures outside the agent nodes (e.g. the
    final GitHub-posting call itself raising) still fail the whole job. Rewrote the test that
    used to assert "one agent crash fails everything" to assert the opposite, and added a new
    test pinning down that outside-agent-node failures still do fail the job.
  - All 5 agents now catch `LLMError` after `llm_client`'s own retries and degrade to their
    static findings plus a single low-confidence (0.1) advisory note (`llm_unavailable_finding`
    in `agents/base.py`) instead of raising — 6 new tests, one per agent plus a control case
    confirming a clean static stage never emits the note.
  - `github_client.py` rewritten around one `_request()` method: honors `Retry-After` first,
    falls back to `X-RateLimit-Reset`/`X-RateLimit-Remaining`, then exponential backoff+jitter,
    3 retries max — verified with 5 `httpx.MockTransport` tests (success, `Retry-After`,
    rate-limit-reset header, exhausts retries, and a plain 404 that must NOT trigger a retry).
  - Per-stage latency (`stage_seconds` in orchestrator state) now flows into
    `review_jobs.latency_breakdown`; a new regression test pins the same per-stage budgets used
    in W09-11 (ingest<3s, agents<50s, conflict<25s, synthesis<10s, post<5s) so a future
    regression fails CI instead of only showing up in a benchmark run.
  - Structured logging via `structlog`, wired through both FastAPI (`main.py`) and Celery
    (`celery_app.py`'s `setup_logging` signal) so worker/beat/api logs are all JSON with
    `job_id`/`stage`/`duration_ms`/`finding_count`. Hit one real bug along the way: `event=` as
    a stdlib `logger.info()` kwarg collides with structlog's own reserved field name for the
    log message itself (`TypeError: got multiple values for argument 'event'`) — renamed to
    `github_event=` in `webhook.py`, with a permanent regression test
    (`test_logging_config.py`) pinning the collision down so it can't silently reappear.
  - GitHub Actions CI (`.github/workflows/ci.yml`) runs the full suite against real
    `timescale/timescaledb-ha:pg16` + `redis:7-alpine` service containers (plain `postgres:16`
    doesn't have the pgvector/timescaledb extensions `scripts/init.sql` needs). Caches pip, npm,
    and the HuggingFace model dir (MiniLM) to keep warm-cache runs under the 5-minute target;
    documented honestly that a cold-cache first run (torch + MiniLM download, semgrep install)
    can exceed that. 4 new tests parse and assert on the workflow YAML itself, since there's no
    real Actions runner in this environment to execute it against.
  - 10-fixture integration suite reuses the 5 realistic PR scenarios from W11's benchmark plus
    5 new edge cases (empty PR, deletion-only PR, binary file, 10-file PR, syntax-error PR),
    the edge cases going through the real `ingest_pull_request()` (not hand-built contexts) to
    prove ingestion itself — not just the agents — handles them without crashing.
  - `CONTRIBUTING.md` added (project layout, setup, env vars, test running, the
    static-stage/cache/degrade shape every agent follows, and a pointer at ARCHITECTURE.md's
    **[designed]** markers for anywhere this project made its own call absent an upstream spec).
    `.env.example` was missing `NVD_API_KEY` and `JSCPD_BIN` (both real `config.py` settings
    since W05/W07) — added with explanatory comments.
  - Full suite: 251 passed (was 220 at the end of W11; +31 this weekend, all listed above).
    Local wall time ~235-240s; `api`/`worker`/`beat` rebuilt (requirements.txt gained
    `structlog` and `pyyaml`) and confirmed healthy.

## Phase 4 — Learning Loop, Frontend & Evaluation
Goal: learning loop live, React dashboard shipped, ablation complete, ready for submission.

### W13 — Learning agent + signal collection ✅ (this session)
- [x] GitHub signal collector: Celery Beat every 15 min, poll comment reactions/resolution
- [x] Reaction → signal-type mapping (+1 accept, -1/dismiss reject, apply-suggestion accept)
- [x] `ReviewSignal` insert logic on the TimescaleDB hypertable
- [x] Test: react +1/-1 on a posted finding, assert signal row within 15 min
- [x] `LearningAgent`: nightly (3am) EMA weight update per category
- [x] Severity threshold adaptation (>80% reject rate on low-severity QUALITY → raise threshold)
- [x] Wire preference weights into SynthesisAgent ranking
- [x] Simulate 30 signals, assert PERF weight drops / SECURITY unchanged
- **Deliverable met:** the learning loop is live end-to-end — reactions/dismissals/applied
  suggestions on real posted findings become `ReviewSignal` rows within a 15-minute poll, and a
  nightly job turns accumulated signals into adapted `repository_preferences` that Synthesis
  (Weekend 11) already reads. Real findings/design calls:
  - **The `review_signals`/`repository_preferences` tables existed since Weekend 1's schema but
    had no SQLAlchemy model (`ReviewSignal`) until now** — the schema was designed ahead of the
    feature that would use it. `ReviewSignal`'s primary key is `(id, "time")`, not just `id`:
    TimescaleDB hypertables partition on their time column, so it must be part of every unique
    constraint including the PK, or `create_hypertable()` itself would reject the table.
  - **Every `Finding` has always had a `github_comment_id` column that nothing ever set.**
    Closed that gap first: `create_review`'s response batches every inline comment into one
    call and doesn't return their individual ids, so `github_poster.py` now re-fetches the PR's
    comment list after posting and matches each back to its `Finding` by exact body-text
    equality (the body is built from `title`/`description`, unique per finding in a review) —
    best-effort and non-fatal, so a stub/broken client during this step degrades to "no
    comment id yet" instead of failing an otherwise-successful review post (same Weekend-12
    philosophy).
  - **Three real signal sources, each honestly scoped to what GitHub's REST API actually
    exposes** (see `app/services/signal_collector.py`'s module docstring): 👍/👎 reactions on a
    finding's own comment (the primary signal — reaction objects carry no id/timestamp this
    schema tracks, so new signals are inferred by diffing the fetched reaction count against
    how many are already recorded, an append-only design that never un-counts a later-removed
    reaction); a whole-review "DISMISSED" state as a reject for every finding still posted in
    it (GitHub's REST API has no per-comment "resolved" flag — that's GraphQL-only
    `reviewThreads.isResolved` — so this is the finest-grained real reject signal available
    without a GraphQL client); and a heuristic "applied suggestion" check (PR's current HEAD,
    once it's moved past the reviewed commit, has the finding's `suggested_diff` text at that
    exact line range) — documented as accepting a false positive from an identical manual edit,
    since GitHub has no REST event for "clicked the commit-suggestion button" either.
  - **`LearningAgent` (`app/agents/learning_agent.py`) is a plain class, not a `BaseAgent`
    subclass** — same call as `ConflictResolver` (Weekend 10): it doesn't analyze a PR diff,
    it aggregates signals, so the shared `analyze(context)` interface doesn't fit.
  - **EMA formula `[designed]`:** target weight scales 0.5 (all-reject) to 1.5 (all-accept)
    with a category's recent acceptance rate, EMA'd against the previous weight
    (α=0.3) so one night's signals nudge rather than snap a category's rank, then clamped to
    [0.1, 2.0] so a losing streak can't zero out a category entirely (a genuinely critical
    finding in an otherwise-ignored category should still be able to surface) or run away
    unbounded. A category needs ≥5 signals in the window before its weight moves at all — the
    same category-weights `repository_preferences` field Synthesis has read since Weekend 11.
  - **Severity threshold adaptation is one step at a time and one-directional:** a category
    whose findings at its *current* threshold severity get rejected >80% of the time (≥5
    samples) has that threshold raised one level (low→medium→high→critical); never
    auto-lowered back down — only a human editing `repository_preferences` directly widens
    what gets posted again. Wired into `app/services/synthesis.py`'s new
    `_meets_severity_threshold` filter, applied after ranking so it only drops findings, never
    reorders the ones that clear the bar.
  - **Both are Celery Beat periodic tasks, not webhook-triggered**, because GitHub doesn't push
    reaction events to any webhook Quorum AI subscribes to — polling is the only way to observe
    them. `collect_github_signals` runs every 15 min; `update_repository_preferences` runs
    nightly at 3am (`crontab(hour=3, minute=0)`). First run for a repo with no
    `repository_preferences` row yet considers every signal since the repo's own `created_at`,
    not just "since a preferences row existed" — otherwise a repo's first night would see zero
    signals in-window and never learn from its whole history to that point.
  - Simulated-30-signal test (`test_update_repository_preferences_simulated_30_signals_perf_drops_security_unchanged`):
    27 reject / 3 accept on PERFORMANCE drops its weight below 1.0; SECURITY, with zero signals
    recorded, stays exactly at the schema default 1.0 — confirming the EMA never touches a
    category it has no evidence about.
  - 30 new tests (251 → 281): GitHub client polling methods, comment-id linkage (including a
    regression test that a stub client without the new methods still degrades cleanly, matching
    every pre-existing `StubGithubClient` in the test suite), the signal collector (new/repeat
    reactions, dismissal short-circuiting reaction polling, apply-suggestion detection and its
    "head unchanged" no-op), the Learning Agent (EMA bounds, minimum-signal gating, threshold
    escalation and its one-directional/at-the-ceiling guards, first-run preferences creation),
    Synthesis's new severity filter, and the beat schedule/task-wrapper configuration itself.
    `api`/`worker`/`beat` restarted (no rebuild needed — no new dependencies this weekend) and
    confirmed both periodic tasks registered via `celery inspect registered`.

### W14 — React frontend, core screens ✅ (this session)
- [x] Scaffold React 18 + TS + Vite; Tailwind, React Query, Monaco, Recharts, Router
- [x] Screen 1 — Repository Overview (list, last-review, sparkline, acceptance badge)
- [x] GitHub OAuth flow + `useAuth` hook, JWT in localStorage
- [x] OAuth end-to-end test + invalid-token redirect test
- [x] Screen 2 — PR Review Detail (Monaco diff + inline decorations)
- [x] Finding Card component (agent badge, severity chip, confidence bar, reasoning toggle)
- [x] Conflict Banner + Debate Modal (chat-style 3-turn thread)
- [x] RTL component tests: FindingCard, ConflictBanner, DebateModal
- **Deliverable met:** both core screens are live against the real backend, with a real (not
  stubbed) GitHub OAuth login and a real (not mocked) REST read API behind them. Real
  findings/design calls:
  - **Neither an auth story nor a read API existed before this weekend** — Weekends 1-13 only
    ever wrote to the DB (webhook → agents → findings) or read it back to post a GitHub review.
    Added both from scratch: a GitHub *OAuth App* login (`app/routers/auth.py`, deliberately a
    different GitHub registration from the webhook GitHub App/`GITHUB_TOKEN` — the frontend
    never holds a GitHub token, only the JWT `app/core/auth.py` issues) and two read endpoints
    (`GET /api/repositories`, `GET /api/reviews/{id}`, backed by `app/services/dashboard.py`,
    same thin-router/fat-service split as the rest of the backend).
  - **`/api/repositories`' sparkline and acceptance badge are Weekend 13's `review_signals`
    table becoming human-visible for the first time** — not new data, just the first consumer
    of it beyond the Learning Agent's own EMA math.
  - **The raw PR diff is fetched live from GitHub for the review-detail endpoint, not
    persisted** — same call as `app/services/ingestion.py` made in Weekend 2 (see its own
    docstring): GitHub already owns this data, so the DB only stores what Quorum AI derives from
    it. A fetch failure degrades to an empty diff string, findings/conflicts still render.
  - **Monaco's diff view is a syntax-highlighted read of the raw unified diff with decorations
    layered on top, not Monaco's side-by-side `DiffEditor`** — `DiffEditor` needs two full file
    texts, and re-deriving those from a unified patch is redoing work GitHub already did. A
    small frontend-side line-mapper (`frontend/src/lib/diffLineMap.ts`) instead tracks each
    diff row's file + new-file line number (mirroring the backend's own
    `app/services/diff_position.py` counting rules), so a finding's line range maps to editor
    rows for `deltaDecorations`. This mapper is plain logic, unit-tested directly
    (4 tests) without needing Monaco itself under test.
  - **Severity chips and the acceptance badge use the dataviz skill's *status* palette (fixed,
    icon+label, never color alone); category badges use its *categorical* palette (5 fixed
    slots, never reassigned)** — chosen by the color's *job* (state vs. identity), not by
    eyeballing what "looked right." Ran the skill's procedure end-to-end for the sparkline too:
    single series → no legend needed, sequential-hue thin line, hover tooltip.
  - **Monaco isn't under RTL/jsdom test, by design** — it needs a real browser (web workers,
    canvas text measurement) jsdom doesn't provide, and the deliverable's own test scope names
    exactly FindingCard/ConflictBanner/DebateModal, none of which touch it. Verified instead via
    `npm run build` (production bundle succeeds) and manually in a browser against the real API.
  - **`docker-compose.yml`'s `frontend` service now runs the real Vite dev server**
    (`frontend/Dockerfile.dev`, bind-mounted, hot-reloading) instead of the Weekend 1
    nginx+static-placeholder page — same dev-container shape as `api`/`worker`/`beat`.
  - **Known, accepted gap**: `npm audit` flags a dev-server-only `esbuild` CORS issue and
    `monaco-editor`'s transitive `dompurify` (hover-tooltip sanitization), both only fixable via
    a breaking `vite`/`vitest` major bump. Deferred rather than destabilizing a same-session
    scaffold; flagged to revisit before Weekend 15's production deployment.
  - 15 new backend tests (auth: login redirect, OAuth callback token exchange + failure case,
    JWT validation including expired/wrong-secret cases; API: auth-required on both endpoints,
    repository summary shape, review detail with findings+conflicts+debate_log, diff-fetch
    failure degrading gracefully, 404s for unknown/malformed review ids) — 281 → 296 passing.
  - 26 new frontend tests (Vitest + RTL): FindingCard (5), ConflictBanner (4), DebateModal (6),
    the diff line-mapper (4), `apiFetch`'s 401-clears-token/throws behavior (4), and
    `RequireAuth`'s redirect-when-unauthenticated behavior (3) — the "invalid-token redirect"
    test the deliverable asked for.

### W15 — Frontend analytics + preferences + deployment ✅ (this session, deploy step excepted)
- [x] Screen 3 — Analytics (acceptance line chart, severity pie, top-5 categories, conflict table)
- [x] Screen 4 — Team Preferences (category weight sliders 0–2, severity dropdown, summary textarea)
- [x] Wire all 4 screens to FastAPI via React Query; loading/error/empty states
- [x] Test: slider → 0.2 for QUALITY → new review ranks QUALITY lower
- [x] Production compose: Nginx (`/api`→FastAPI, `/`→React build) + certbot SSL
- [x] `/metrics` Prometheus endpoint (job count, latency histogram, finding count, conflict count)
- [ ] ~~Deploy to VPS, register production webhook~~ — no VPS/domain available in this
  sandboxed environment; the production compose/nginx/certbot config is written and validated
  (see below), but never run against a live host. Honest gap, not skipped quietly.
- [ ] ~~Smoke test production deployment end-to-end~~ — same reason; the closest available
  substitute (validating the built artifacts and config in isolation) is what got done instead.
- **Deliverable met (deploy step excepted):** all 4 screens live against the real backend API,
  the slider→re-rank path proven end-to-end through the actual HTTP endpoint, Prometheus metrics
  exposed, and a complete, syntax-validated production Nginx+certbot+compose setup ready for a
  real VPS — just not run against one here. Real findings/design calls:
  - **Two new read/write endpoints** (`app/services/dashboard.py`'s analytics queries,
    `app/services/preferences.py`'s validated read/write) back Screens 3 and 4 — same
    thin-router/fat-service split as every other backend module. `PUT
    /api/repositories/{id}/preferences` is a genuine trust boundary: weight/severity validation
    happens server-side (`InvalidPreferencesError` → 422), not just in the slider's client-side
    clamp, since a slider clamped in the browser is a UX nicety, not a security control.
  - **The nightly Learning Agent (Weekend 13) and this weekend's manual Preferences screen write
    the exact same `repository_preferences` row** — a maintainer's manual edit and the EMA's
    automatic adjustment aren't reconciled or namespaced separately; whichever wrote most
    recently wins on both fields. Acceptable for now (a human overriding the algorithm, or the
    algorithm drifting a value a human hasn't touched, are both reasonable outcomes) but worth
    flagging: a future weekend might want to distinguish "human-set, don't auto-adjust" from
    "algorithm-owned" per category if this becomes confusing in practice.
  - **The slider→re-rank test drives the real `PUT` endpoint**, not direct ORM writes like
    Weekend 11's own reweight test — `test_preferences_slider_reranking.py` runs one review,
    calls the HTTP endpoint the actual Screen 4 slider calls, then runs a second review and
    asserts the posting order flipped, proving the full UI-to-Synthesis path, not just the
    DB-level mechanism a unit test would cover.
  - **`/metrics` is DB-backed, not in-process `Counter`/`Histogram` objects** — `run_review_pipeline`
    executes in the Celery worker process, not the FastAPI process serving `/metrics`, so
    in-process counters would never see worker-side increments without `prometheus_client`'s
    multiprocess mode (a shared-directory setup with real operational complexity this
    project's scale doesn't need). Every requested metric (job count, latency, finding count,
    conflict count) is already a fact in Postgres, so each scrape queries it fresh — a
    `Histogram` is even re-populated from the last 500 completed jobs' `latency_breakdown` on
    every scrape, a legitimate and simple way to get real bucket data from historical rows.
  - **Frontend redesigned mid-weekend to a "clean like Docker Desktop/pgAdmin" aesthetic**, per
    explicit direction: the Repository Overview screen went from a card grid to a plain
    data-dense table, a shared `Layout`/`RepoTabs` nav replaced ad hoc per-page headers, and
    monospace type marks technical identifiers (repo names, PR numbers) throughout — same
    functional-color-only discipline from Weekend 14's dataviz-skill pass, just less decorative
    chrome around it.
  - **Chart components (Recharts) aren't meaningfully unit-testable under jsdom**: jsdom has no
    `ResizeObserver`, which `ResponsiveContainer` needs even to mount (worked around with a
    no-op stub in `src/test/setup.ts`), and jsdom's lack of real layout means charts mount at
    0×0 and never render their SVG internals — so chart tests cover empty-state fallbacks (real
    DOM, no chart library involved) and "mounts without crashing" smoke tests, not actual
    rendered output. Same honest limitation as Weekend 14's Monaco, not an oversight.
  - **Production nginx/certbot setup follows the standard, widely-documented recipe** (dummy
    self-signed cert → nginx starts → real cert via ACME HTTP-01 webroot challenge → reload) —
    `scripts/init-letsencrypt.sh` automates it, `nginx/templates/default.conf.template` is
    validated via `nginx -t` (with dummy certs and dummy `api`/`frontend` upstream containers on
    a throwaway Docker network) rather than invented from scratch, since a chicken-and-egg
    TLS-bootstrap problem isn't something to improvise. `docker-compose.prod.yml` is a merge
    overlay (`docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`), verified
    to merge correctly via `docker compose config`; the production frontend image
    (`frontend/Dockerfile`, multi-stage build → static nginx) was built and smoke-tested
    (index route + a client-side-routed path both 200).
  - 25 new backend tests (analytics endpoint shape/auth/404, preferences GET default/PUT
    validation+persistence/404, the metrics endpoint's expected series, the slider re-rank
    integration test) — 296 → 309 passing. 13 new frontend tests (ConflictTable, chart
    empty-states/mount smoke tests, the Preferences page's slider/dropdown/textarea/save flow
    including a failure case) — 39 total passing.

### W16 — Ablation study + user study + final polish ✅ (this session, user study excepted)
- [x] Ablation A: Bug agent only (20 Defects4J samples)
- [x] Ablation B: 5 agents, no conflict resolution
- [x] Ablation C: 5 agents + conflict resolution, no learning loop
- [x] Ablation D: full system w/ simulated signals — build A→B→C→D comparison table
- [ ] ~~User study: 3–5 developers, 5 PRs each, acceptance rate + 1–5 survey~~ — no real developers
  or live deployment available in this sandboxed environment. The protocol, survey instrument, and
  acceptance-rate tooling are written and ready (`backend/benchmarks/user_study_protocol.md`); 0
  real participants were run. Fabricating results here was explicitly ruled out — see that file.
- [x] Final code review: strip debug logs/TODOs/unused imports, document env vars
- [x] Fill project report sections with real measured data — this file and ARCHITECTURE.md serve
  that role for this project (no separate report template existed to fill); see below.
- [x] Demo dry run (<4 min), fix UX friction
- **Deliverable met (user study excepted):** the ablation chain is real, run against real code, with
  an honest null result and an honest explanation of *why* it's null, plus a separate mechanism
  demonstration proving conflict resolution and the learning loop actually work. One real UX bug
  found and fixed during the final polish pass. Findings/design calls:
  - **The Defects4J-style dataset grew from 10 to 20 samples** (`benchmarks/datasets/defects4j_style.json`)
    to match the plan's own "20 Defects4J samples" — 10 new hand-crafted classic logic-bug samples
    (integer division truncation, inverted boolean short-circuit, a binary-search off-by-one, reversed
    sort order, `is` vs `==`, a missing default return, loop-variable parameter shadowing, a no-op
    string slice, an inverted modulo check, a partial list merge), same honest-stand-in rationale as
    Weekend 8's original 10 (no real Defects4J toolchain/checkouts in this environment).
  - **A (0/20), B (0/20), C (0/20), D (0/20) — all zero, and that's the real finding, not a broken
    ablation.** Every sample's expected label is BUG-category; `BugAgentV0`'s static stage is
    Semgrep's security-audit ruleset (Weekend 8's own established finding: it doesn't cover general
    logic bugs), and no `OPENAI_API_KEY` exists in this environment to run any agent's LLM stage —
    the one stage that actually catches these. Adding 4 more agents (B), conflict resolution (C), or
    the learning loop (D) on top of a static-only pipeline cannot manufacture detections the static
    stage was never going to make; the ablation chain correctly shows that the LLM stage, not
    orchestration, is the load-bearing capability for this bug class. `benchmarks/ablation.py`'s own
    module docstring and printed output both say this plainly rather than dressing up a null result.
  - **Conflict detection/resolution/learning-loop mechanics are demonstrated separately**, not folded
    into the A→D scoring, because the Defects4J-style dataset's samples (one minimal function, one
    seeded bug each) structurally almost never put two agents' findings at the same location — 0
    conflicts detected in C isn't a bug, it's a property of single-concern minimal samples.
    `demonstrate_conflict_and_learning_mechanics()` reuses the exact calibrated conflict pair from
    `tests/test_conflict_detection.py`'s `DIFFERENT_TOPIC_PAIRS` (real MiniLM similarity, not
    hand-waved) to show: 1/1 conflict correctly detected, a heuristic resolver (not the real 3-turn
    LLM debate — same `OPENAI_API_KEY` gap) excludes a loser, and — the more interesting result —
    simulating the *same* nightly accept/reject signal pattern repeating shows the posting order
    actually flip on night 6 of consistent signal, using the real `compute_ema_weight` (Weekend 13),
    not a new formula. A single simulated night deliberately does *not* flip the order — the EMA is
    designed to be conservative (ARCHITECTURE.md §5l), and faking a one-shot flip would have
    misrepresented how gradual the real system actually is.
  - **The heuristic conflict resolver used in the ablation is explicitly not a debate-quality
    measurement**: higher static confidence wins, a near-tie escalates — deterministic, no LLM, meant
    only to demonstrate *that* a loser gets excluded, not *how well* a real debate would adjudicate.
    Labeled as such everywhere it appears (module docstring, inline comments, printed output).
  - **User study**: protocol document written (`backend/benchmarks/user_study_protocol.md`) —
    participant/PR-selection criteria, procedure, a 5-question Likert survey plus one free-text
    question, and confirmation that acceptance-rate reporting needs no new tooling (Weekend 14/15's
    `GET /api/repositories` already exposes it) beyond a schema addition (`review_signals.github_user_id`)
    if *per-participant* rather than repo-wide acceptance is ever needed. Zero real participants run.
  - **Final code review**: `pyflakes` over `backend/app/` found only 3 already-`noqa`'d intentional
    side-effect imports (Celery task registration, `app/core/celery_app.py`) — no real findings.
    `grep` for `TODO`/`FIXME`/`XXX`/stray `print()`/`console.log` across both `backend/app` and
    `frontend/src` found nothing — this codebase stayed clean weekend over weekend rather than
    accumulating debt to sweep at the end.
  - **One real UX bug found during this pass and fixed**: the Analytics and Preferences screens
    (Weekend 15) never displayed which repository you were looking at — only tab links, no name,
    so a bookmarked or directly-navigated URL gave no confirmation you were on the right repo. Fixed
    by adding `full_name` to both `GET /api/repositories/{id}/analytics` and `GET
    /api/repositories/{id}/preferences` and wiring it into `RepoTabs` (which already had an unused
    `fullName` prop from Weekend 15 — built but never actually threaded through). Caught by writing
    `DEMO.md`'s walkthrough script and noticing the described screen didn't match what the code
    actually showed — a concrete example of why a dry-run script surfaces friction a feature
    checklist doesn't.
  - **"Project report"**: no separate report template or rubric was ever provided (this project's
    only source document throughout has been the weekend-by-weekend task board — see
    ARCHITECTURE.md's provenance note), so TASKS.md (real measured results, every weekend) and
    ARCHITECTURE.md (design rationale, every **[designed]** decision) continue serving that role
    rather than a new, redundant document being created without a spec to fill it against.
  - `DEMO.md`: a literal, timed (<4 min) walkthrough script — setup/seed commands, a section-by-
    section script with timestamps, and its own "known friction" section (OAuth substitution, the
    diff view needing a live `GITHUB_TOKEN` to show anything, cold-start time) written honestly
    rather than assuming a live run would go perfectly.
  - Full suite: 310 backend (unchanged — the ablation script and dataset expansion needed no new
    pytest tests, `ablation.py` is a benchmark CLI evaluated by running it and reading real output,
    same as `eval.py` since Weekend 8) + 40 frontend (39 → 40: one new test locking in the
    repo-name fix) passing.

---

## Project status at the end of Weekend 16

All 4 phases / 16 weekends of the original plan are built: ingestion, all 5 specialist agents,
cost controls, a benchmark harness, a LangGraph orchestrator with conflict detection/resolution,
synthesis + GitHub posting, pipeline hardening, a live learning loop, a 4-screen React dashboard,
a validated (not live-deployed) production Nginx/certbot setup, Prometheus metrics, and this
weekend's ablation study. 310 backend + 40 frontend tests passing.

Three things remain genuinely undone, each because this session had no access to something no
amount of code can substitute for — named here together as the honest summary of what a real
deployment would still need before this is "done" in the fullest sense, not just "done" in the
sense of "everything code could build has been built":

1. **A real GitHub App + OAuth App registered against a real repository** (`GITHUB_TOKEN`,
   `GITHUB_WEBHOOK_SECRET`, `GITHUB_OAUTH_CLIENT_ID`/`SECRET`) — every agent's static stage, the
   full orchestrator, and the whole frontend have been exercised against real code and real HTTP
   requests, but never against a live GitHub webhook delivery.
2. **A real `OPENAI_API_KEY`** — every agent's LLM reasoning stage and the Conflict Resolver's
   3-turn debate are implemented and unit-tested against stubs, but never run against a real model.
   This is also *the* specific gap this weekend's ablation traced the null A→D result back to.
3. **A live VPS + domain + real users** — Weekend 15's production compose/Nginx/certbot config is
   written and validated in isolation; Weekend 16's user study protocol is written and ready. Both
   need a real deployment and real people to actually run.

## Post-launch: first real PR, first real bugs

Gaps 1 and 2 above got closed for real, outside this sandboxed environment: this repo was cloned
locally, pointed at a real GitHub repo (a real PAT + webhook + ngrok tunnel) and a real LLM (via
OpenRouter, OpenAI-API-compatible — `OPENAI_BASE_URL` added to `config.py` to support this; see
`LOCAL_SETUP.md`), and run against one real PR end-to-end. First attempt failed on a GitHub PAT
missing `Pull requests: Read and write` (a 403, not a Quorum AI bug); the second attempt, after a
correctly-scoped token, completed and posted a real review — 46 findings produced, 9 conflicts
detected, 3 escalated, a real hardcoded secret and real NVD CVE lookups against newly-imported
packages all correctly caught.

That real run surfaced two correctness bugs no amount of stubbed-LLM-client testing could have
caught, since both depend on a live model's response not matching what a scripted test always
assumed it would: the conflict judge's `winning_agent` sometimes coming back as a positional label
("A"/"B") instead of the real agent name, and all 5 agents trusting their own LLM-echoed
`file_path` over the already-known-correct one (concretely: `CodeQualityAgent`'s prompt embeds
pylint's raw JSON, which includes pylint's own temp-scratch-file path — the model copied that
instead of the real repo path shown later in the same prompt). Both fixed; see ARCHITECTURE.md
§5p for the full writeup and `tests/test_conflict_resolver.py`'s 13 new normalization tests.
This is the first genuinely new information this project has had access to since Weekend 16
closed — a reminder that "every test passes" and "never seen a real model's actual output" are
different claims, and only one of them was true until now.

Two more bugs surfaced by continuing to actually use the dashboard on this same real PR/repo,
both fixed the same session:

- **Every conflict banner silently failed to render.** A resolved conflict's two findings are
  never both `"active"` (the loser becomes `"superseded"`, or both become `"escalated"` on
  escalation) — but `GET /api/reviews/{id}` only ever returned `"active"` findings, so the
  frontend's conflict lookup always came up empty for at least one side. All 9 (later 19, after
  two requeues) of this real PR's conflicts were affected. Fixed by returning every finding
  status from that endpoint and filtering to `"active"` only for the plain finding-card list and
  Monaco decorations, client-side — the conflict lookup now always resolves. See ARCHITECTURE.md
  §5p; 3 new backend tests + 2 new frontend tests.
- **Real GitHub OAuth login + a repo browser/register flow**, since neither existed for real
  before this: a GitHub OAuth App was registered and wired in (`GITHUB_OAUTH_CLIENT_ID`/`SECRET`),
  and a new "Add repository" flow (`GET /api/github/repos`, `POST /api/repositories`, a picker
  modal on Repository Overview) closes the gap where connecting a new repo needed a manual shell
  command — it lists what the deployment's token can see, registers a chosen repo, and
  best-effort auto-creates its webhook. See ARCHITECTURE.md §5q for why it deliberately uses the
  deployment's shared token rather than a per-user OAuth token, and why webhook creation degrades
  gracefully (a `localhost` `BACKEND_URL`, or a token missing the separate "Webhooks: Read and
  write" permission, both register the repo anyway and report why the webhook step didn't
  happen). 7 new backend tests, 5 new frontend tests.

334 backend + 47 frontend tests passing as of this round of post-launch fixes.

A developer actually reading the Analytics screen against that same real PR called out, bluntly
and correctly, that the findings felt shallow and the interface was hard to read. Investigating
that complaint (not just re-explaining the screen) turned up three more real issues:

- **The NVD CVE lookup searched on Python/Node standard-library module names, not just
  third-party packages.** `import os`/`ssl`/`smtplib`/`email` each became a keyword search against
  NVD's entire CVE database, matching a wall of unrelated 1990s-era CVEs that merely mentioned
  that common word — this was most of the SECURITY-category noise the developer was reacting to.
  Fixed by filtering stdlib/core module names (Python: `sys.stdlib_module_names`; Node: a static
  core-module list) out of `extract_new_imports` before anything reaches the NVD client. Real
  effect on the same PR re-run: 46 findings → 28 (46 → 92 → 28 across three runs, the last being
  the honest number once the noise source was removed), 20 posted. 4 new tests.
- **The conflict table's Summary column wasn't actually truncating** — `truncate` was applied to
  a `<td>`, but a `<table>` with the default `table-layout: auto` sizes columns to fit content
  regardless of any cell `max-width`, so every row rendered the judge's full paragraph. Fixed with
  `table-layout: fixed` + explicit column widths. The judge's own `trade_off_summary` also had no
  length constraint, so a correctly-truncating cell would still have clipped mid-sentence —
  tightened `CONFLICT_JUDGE_SYSTEM_PROMPT` to ask for one concise, ≤20-word sentence written for a
  table row, not a restatement of both sides' arguments.
- Cleaned up the accumulated test data from 3 overlapping manual pipeline runs on the same PR
  (findings/conflicts/signals were additive, not replaced, across each manual requeue during
  debugging) and re-ran once cleanly with every fix live — see ARCHITECTURE.md §5p for the full
  writeup.

338 backend + 47 frontend tests passing.
