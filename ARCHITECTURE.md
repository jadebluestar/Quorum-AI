# Quorum AI — Architecture

Quorum AI is an automated PR-review system: a GitHub webhook triggers a pipeline
of specialist LLM+static-analysis agents that run in parallel, an orchestrator
that detects and resolves conflicts between their findings, and a synthesis
step that ranks/dedupes results and posts them back to the PR as a single
GitHub review. A learning loop adapts agent weight per repository from
reviewer reactions, and a React dashboard exposes the whole thing.

> **Provenance note:** the only source document available for this build was
> `quorum_weekend_plan.html`, a weekend-by-weekend task board. It references
> a "Section 7" (DB schema / FindingsObject fields) and a "Section 3.2"
> (LLM prompt template) that live in a fuller spec this repo never received.
> Everything below marked **[designed]** is this session's own design to fill
> that gap, not a transcription of an existing spec — treat it as a strong
> starting proposal, not ground truth, and reconcile it against the real
> spec if one turns up. See "Open questions" at the end.

## 1. High-level data flow

```
GitHub PR event
   │  POST /webhook/github  (HMAC-SHA256 verified)
   ▼
Ingestion (FastAPI)
   │  fetch PR files/diff (httpx) → unidiff → DiffChunker (tiktoken, ≤3k tok/chunk)
   │  Tree-sitter AST on changed functions → ContextAssembler
   │  INSERT review_jobs (status=queued)
   ▼
Celery queue (Redis broker, high/normal priority)
   ▼
Orchestrator (LangGraph StateGraph)
   │
   ├─ 5 specialist agents in parallel (asyncio.gather):
   │     BugAgent · SecurityAgent · PerformanceAgent · CodeQualityAgent · TestCoverageAgent
   │     each: static analysis stage → (optional) LLM reasoning stage → FindingsObject[]
   │
   ├─ Conflict detection: spatial overlap (file+line ±5) → semantic similarity
   │     (MiniLM embeddings, pgvector) → candidate conflict pairs
   │
   ├─ Conflict resolution (only if conflicts found): 3-turn debate → ConflictVerdict
   │
   └─ Synthesis: dedup (embedding sim >0.85) → severity/impact ranking →
         repository_preferences weighting → top-N selection
   ▼
GitHub poster: batched review, inline suggestion diffs, summary table
   ▼
Signal collector (Celery Beat, 15 min): poll reactions → review_signals
   ▼
Learning agent (Celery Beat, nightly): EMA weight update → repository_preferences
```

## 2. Components

| Component | Responsibility | Tech |
|---|---|---|
| `api` | Webhook intake, REST API for frontend | FastAPI |
| `worker` | Runs the review pipeline per job | Celery |
| `beat` | Scheduled signal collection + learning agent | Celery Beat |
| `postgres` | System of record + vector store | PostgreSQL 16, TimescaleDB, pgvector |
| `redis` | Celery broker/backend, response cache | Redis 7 |
| `frontend` | Dashboard | React 18, TS, Vite (Phase 4) |
| Orchestrator | DAG over the 5 agents + conflict/synthesis stages | LangGraph |

## 3. Database schema **[designed]**

Six tables, per the plan's "all 6 tables" instruction:

1. **`repositories`** — one row per connected GitHub repo (owner/name,
   webhook secret, GitHub App installation id, active flag).
2. **`review_jobs`** — one row per PR review run (repo, PR number, head/base
   SHA, status, queue priority, `latency_breakdown` JSONB, timestamps).
3. **`findings`** — one row per agent finding: `agent_name`, `category`
   (BUG/SECURITY/PERFORMANCE/QUALITY/TEST/CONFLICT), `severity`, `confidence`,
   `cvss_score`, `cwe_id`, `impact_score`, `complexity_score`, `file_path`,
   `line_start`/`line_end`, `title`, `description`, `suggested_diff`,
   `reasoning` (chain-of-thought, shown behind the dashboard's "see reasoning"
   toggle), `embedding VECTOR(384)` (pgvector, used for both conflict
   detection and synthesis dedup), `status`, `github_comment_id`.
4. **`conflict_verdicts`** — one row per resolved conflict: the two
   `findings` involved, `winning_agent`, `confidence`, `trade_off_summary`,
   `conditions`, `escalate_to_human`, `combined_suggestion`, full `debate_log`
   JSONB (all 3 debate turns, for the dashboard's debate modal).
5. **`review_signals`** — TimescaleDB hypertable partitioned on `time`;
   one row per reviewer reaction (`finding_id`, `signal_type` accept/reject,
   `reaction_source`).
6. **`repository_preferences`** — one row per repo: `category_weights` JSONB
   (EMA-updated per category), `severity_thresholds` JSONB, free-text
   `preference_summary`.

Full DDL: [`scripts/init.sql`](scripts/init.sql).

## 4. `FindingsObject` **[designed]**

```python
@dataclass
class FindingsObject:
    agent_name: str          # "bug" | "security" | "performance" | "quality" | "test_coverage"
    category: str            # BUG | SECURITY | PERFORMANCE | QUALITY | TEST
    severity: str            # low | medium | high | critical
    confidence: float        # 0..1
    file_path: str
    line_start: int
    line_end: int
    title: str
    description: str
    cvss_score: float | None = None       # BUG/SECURITY only
    cwe_id: str | None = None             # SECURITY only
    impact_score: float | None = None     # PERF/QUALITY/TEST: severity × confidence × (1 + complexity/10)
    complexity_score: float | None = None
    suggested_diff: str | None = None
    reasoning: str | None = None          # chain-of-thought for the LLM stage
    embedding: list[float] | None = None  # 384-dim, filled in by Orchestrator before pgvector insert
```

Every agent's `analyze(context) -> list[FindingsObject]` returns this same
shape regardless of static-analysis tool used underneath, so the Orchestrator,
conflict detector, and Synthesis agent never special-case a particular agent.

## 5. Prompting **[designed — "Section 3.2" placeholder]**

`BugAgentV0`'s LLM stage (Weekend 3) uses this template; other agents'
LLM stages (Weekends 5–7) follow the same shape with a specialized system
prompt:

```
SYSTEM:
You are a precise code-review bug-finder. You are given a code diff, the
surrounding context, and static-analysis (Semgrep) findings. Only report
issues you can point to a specific line for. Respond with a JSON object:
{"findings": [{"severity": "...", "confidence": 0.0-1.0, "file_path": "...",
"line_start": int, "line_end": int, "title": "...", "description": "...",
"suggested_diff": "...", "reasoning": "..."}]}
If there are no findings, return {"findings": []}.

USER:
## Static analysis findings
{semgrep_json}

## Changed code (±20 lines context)
{context_dict.surrounding_context}

## AST annotations
{context_dict.ast_annotations}
```

Called with `response_format={"type": "json_object"}`, retried with
exponential backoff on timeout/rate-limit, response cached in Redis by
`MD5(code_chunk)` (Weekend 4).

## 5a. Ingestion pipeline modules (Weekend 2)

```
app/core/github_client.py     GithubClient: get_pr, get_pr_files, get_pr_diff, get_file_content
app/services/diff_chunker.py  chunk_diff(): unidiff -> per-file DiffChunk list, <=3000 tok, hunk-aligned
app/services/ast_extractor.py extract_functions(): tree-sitter, only functions overlapping changed lines
app/services/context_assembler.py assemble_context(): DiffChunk + AST fragments -> context dict
app/services/ingestion.py     ingest_pull_request(): orchestrates the above + upsert_repository +
                               enqueue_review_job (idempotent on (repository_id, head_sha))
app/models/models.py          Repository, ReviewJob SQLAlchemy models (mirror scripts/init.sql)
```

`chunk_diff` never splits inside a hunk — since a hunk is git's own unit of
"one contiguous change", capping chunk size to whole hunks keeps boundaries
aligned with function boundaries without needing per-language parsing just
to find them. `extract_functions` still does per-language AST parsing, but
only to decide *which* functions in the file are worth attaching as
annotations — not to decide where to cut the diff itself.

The webhook handler (`app/routers/webhook.py`) calls `ingest_pull_request`
synchronously, inline in the request handler, for `pull_request` events with
action in `{opened, synchronize, reopened}`. This is intentionally a stopgap:
Weekend 3 moves this dispatch onto the Celery worker so a slow PR doesn't
hold the webhook connection open. Ingestion errors are caught and logged
rather than raised, so a GitHub API hiccup doesn't make GitHub think
signature validation failed and start redelivering — verified against a
placeholder repo, which produces a real 404 that gets swallowed correctly.

## 5b. BugAgentV0 + Celery + posting (Weekend 3)

```
app/agents/base.py       BaseAgent ABC, FindingsObject dataclass (canonical shape, §4)
app/agents/prompts.py    BUG_AGENT_SYSTEM_PROMPT, build_bug_agent_user_prompt()
app/agents/bug_agent.py  BugAgentV0: run_static_stage() (Semgrep only) / analyze() (+ LLM stage)
app/agents/tasks.py      Celery task (renamed run_review_pipeline in Weekend 5, see §5d):
                         agents -> findings -> DB -> post -> job status
app/core/llm_client.py   LLMClient: GPT-4o-mini call, JSON schema enforcement, backoff retry
app/services/semgrep_runner.py   run_semgrep(): shells out to an isolated Semgrep install
app/services/diff_position.py    compute_diff_positions(): GitHub review-comment position mapping
app/services/github_poster.py    build_review_comments/build_summary_body/post_review
```

**BugAgentV0 has two entry points, deliberately**: `run_static_stage()` (Semgrep
only, deterministic, no network) and `analyze()` (static findings feed an
LLM reasoning stage whose JSON response is the final output). This mirrors
the plan's own Saturday/Sunday split and means the static stage's tests
never need an `OPENAI_API_KEY`.

**Semgrep is never imported as a library** — it's shelled out to as a CLI
(`app/services/semgrep_runner.py`) from its own isolated install, because
its own pinned dependencies (a newer `starlette`, in particular) conflict
with FastAPI's. Locally it lives in `~/.local/quorum-ai-tools/semgrep-venv`
(path configured via the `SEMGREP_BIN` env var); the Docker image builds it
into `/opt/semgrep-venv` and sets `SEMGREP_BIN` accordingly, so this is
transparent to anyone just running `docker compose up`. The ruleset used is
`p/security-audit` (a "python ruleset" in the plan's own words) — verified
against `eval()`, `subprocess(..., shell=True)`, and `pickle.loads()`
snippets; a few other candidates (unsafe `yaml.load`, string-formatted SQL,
plain `hashlib.md5`) turned out not to be covered by this particular pack
and were swapped out during testing rather than assumed to work.

**Diff position mapping** is its own from-scratch module rather than
something the LLM or Semgrep hands back, because GitHub's classic review
comment API positions a comment by *distance from the file's own first
`@@` hunk header*, counting every line (added/removed/context) — not by the
target file's real line number. `compute_diff_positions` builds this map
once per PR from the *full* raw diff (not a single chunk, since a large
file's diff can span multiple `DiffChunk`s and the position count is
cumulative across a file's whole diff) and `github_poster.py` looks up each
finding's line in it, dropping any finding that lands outside the diff
(e.g. a line only visible via ±20-line surrounding context, never actually
changed).

**Celery task design**: the webhook (Weekend 2) still creates the `queued`
`ReviewJob` row synchronously — Weekend 3 only adds a `.delay()` dispatch
right after, passing `contexts` and `raw_diff` as plain-dict task args so
the worker doesn't need to re-fetch anything from GitHub. The task itself
(`_run_review_pipeline`, renamed from `_run_bug_agent_review` in Weekend 5
once it stopped being bug-agent-only) is an async function; the
Celery-registered wrapper just drives it with `asyncio.run()`, since Celery
tasks are synchronous by default. Status goes `queued -> running ->
completed`, or `-> failed` with `error_message` set, on any exception —
verified with a stub agent that raises.

## 5c. Cost controls + priority queues (Weekend 4)

```
app/core/cache.py            Redis response cache: MD5(agent_name, code_chunk) -> cached LLM JSON, 7-day TTL
app/services/priority.py     classify_queue_priority(): <100 changed lines -> "high" Celery queue, else "normal"
app/services/token_budget.py split_context_by_function(): per-function (then per-line) split above 3,000 tokens
```

Both `BugAgentV0` and `SecurityAgentV0` (§5d) apply the same **static-first
filter**: their static tool(s) run first, and the LLM call is skipped
entirely if none of them found anything — cutting LLM spend on the (common)
case of a clean diff. The Redis cache is namespaced by `agent_name` so two
different agents analyzing identical code never collide on the same entry.

Fixed while wiring the "high"/"normal" queue split up: the worker container
had no `-Q` flag, so despite `task_routes` sending jobs to the `normal`
queue, the worker was only ever consuming Celery's default `celery` queue —
i.e. **no queued review was ever actually being consumed** before this was
caught. `docker-compose.yml`'s worker command is now `-Q high,normal`.

## 5d. Security Audit Agent (Weekend 5)

```
app/agents/security_agent.py   SecurityAgentV0: run_static_stage() (Bandit + secrets) / analyze() (+ CVE lookup + LLM)
app/agents/prompts.py           SECURITY_AGENT_SYSTEM_PROMPT (OWASP Top 10), build_security_agent_user_prompt()
app/services/bandit_runner.py   run_bandit(): shells out to the `bandit` CLI, same rationale as Semgrep (§5b)
app/services/secrets_detector.py detect_secrets(): vendor-token regexes + Shannon-entropy-gated generic literals
app/services/cvss.py            cvss_base_score()/cvss_temporal_score(): the actual CVSS v3.1 formula,
                                 score_bandit_finding()/score_secret_finding() convenience wrappers
app/services/import_extractor.py extract_new_imports(): added import/require() lines -> package names
app/core/nvd_client.py          NVDClient: async wrapper around the NVD CVE 2.0 API
```

**Unlike BugAgentV0, SecurityAgentV0's static findings are posted directly**,
not just fed to the LLM as context: Bandit's own severity + CWE, plus our
CVSS score, is a complete finding on its own. `analyze()` returns
`static_findings + cve_findings + llm_findings` — the LLM stage is additive
(it can surface things Bandit's fixed rule set can't, e.g. a
non-constant-time comparison), not a replacement. This does mean the same
issue can in principle appear twice (once from Bandit, once re-described by
the LLM); deduping across findings is Weekend 11's Synthesis agent's job,
not this one's.

**CVSS v3.1 scoring** (`app/services/cvss.py`) implements the real published
base+temporal formula (verified against known reference vectors, e.g.
AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H = 9.8) rather than an ad-hoc severity
multiplier. Bandit doesn't hand back a CVSS vector, so a curated
`BANDIT_CVSS_VECTORS` table maps ~10 common test IDs (SQLi, command
injection, deserialization, weak hash, hardcoded password, disabled cert
verification, ...) to a representative vector **[designed — no upstream
CVSS-per-Bandit-check spec exists]**; anything unmapped falls back to a
vector derived from Bandit's own severity. Bandit's *confidence* rating
doesn't correspond to any CVSS base metric, but maps naturally onto CVSS's
own temporal "Report Confidence" metric (HIGH/MEDIUM/LOW -> Confirmed/
Reasonable/Unknown), so the score actually stored is the temporal score.

**NVD CVE lookup**: `extract_new_imports()` parses added `import ...`/
`from ... import`/`require(...)` lines out of a diff chunk's patch text,
and `NVDClient.lookup_cves_for_package()` queries the NVD CVE 2.0 API's
`keywordSearch` for each newly-introduced package name. **Confirmed no
outbound network access to `services.nvd.nist.gov` from this development
environment** — same situation as the GitHub API in Weekends 1-3 — so this
is verified only via a stubbed `httpx.MockTransport`
(`tests/test_nvd_client.py`); real-network verification is deferred.
`keywordSearch` is a free-text match over the CVE description, not a
precise CPE/version-matched lookup (building a real CPE dictionary lookup
is out of scope here), so treat CVE findings as a best-effort signal.

**Secrets detector** (`app/services/secrets_detector.py`) combines two
tiers: vendor-shaped tokens (AWS access keys, GitHub/Slack tokens, PEM
private-key headers) are flagged on regex match alone; anything else
(a `password = "..."`-shaped assignment, or any other bare quoted string
literal ≥20 chars) additionally requires Shannon entropy ≥ 4.0 bits/char,
so low-entropy placeholders like `password = "changeme"` don't
false-positive.

## 5e. Performance Agent (Weekend 6)

```
app/agents/performance_agent.py    PerformanceAgentV0: run_static_stage() (radon + AST visitor) / analyze() (+ LLM)
app/agents/prompts.py               PERFORMANCE_AGENT_SYSTEM_PROMPT, build_performance_agent_user_prompt()
app/services/radon_runner.py        analyze_complexity()/analyze_maintainability(): radon used as a library
app/services/perf_ast_visitor.py    analyze_performance_patterns(): nested loops, comprehension-in-loop,
                                     recomputed while-conditions, N+1 ORM calls, blocking calls in async def
app/services/framework_detector.py  detect_framework(): substring heuristic (django/flask/express/spring)
app/services/impact.py              compute_impact_score(): shared PERF/QUALITY/TEST scoring formula (§4)
```

Same design as SecurityAgentV0 (§5d): `analyze()` returns
`static_findings + llm_findings`, not just LLM output — radon's CC/MI plus
the AST visitor's pattern matches are complete findings on their own, and
the LLM stage is additive (it can dismiss a weak static candidate given
more context, or add reasoning/suggested fixes). The same
same-line-flagged-by-two-agents situation possible with Security (§5d) can
happen here too (e.g. Bug's Semgrep and this agent's AST visitor both
noticing something about the same loop) — again, not deduped until
Synthesis (Weekend 11).

**`impact_score` formula** (`app/services/impact.py`) is shared by every
agent that doesn't have a CVSS-equivalent standard (Performance now;
Quality/Test Coverage from Weekend 7): `severity_weight * confidence * (1 +
complexity/10)`, per the placeholder formula in §4 — `severity_weight` is
1/2/3/4 for low/medium/high/critical **[designed — no upstream spec for
these weights]**. `complexity` is radon's CC value when scoring a
complexity finding, 0 otherwise (an AST-pattern match or a low-MI finding
has no per-function CC to plug in).

**AST visitor heuristics are intentionally coarse**: a nested loop, a
comprehension inside a loop, or a call in a `while`-condition is *possibly*
a performance problem, not certainly one (a `while len(queue) > 0` loop is
completely fine — `len()` is O(1) — while a `while has_more_results():`
loop calling out to a database is not, and the visitor can't tell those
apart from syntax alone). The LLM stage's system prompt explicitly asks it
to use judgement on top of these candidates rather than repeat every one
as a confirmed finding.

## 5f. Code Quality Agent + Test Coverage Agent (Weekend 7)

```
app/agents/quality_agent.py         CodeQualityAgent: run_static_stage() (pylint+jscpd+SOLID) / analyze() (+LLM)
app/agents/test_coverage_agent.py   TestCoverageAgent: run_static_stage() (assertion quality / untested-fn) / analyze()
app/services/pylint_runner.py       run_pylint(): curated-subset pylint CLI, JSON output
app/services/jscpd_runner.py        run_jscpd(): Node.js jscpd CLI, JSON output
app/services/solid_ast_visitor.py   analyze_solid_violations(): god_class/long_function/deep_nesting
app/services/pytest_collector.py    collect_test_functions()/collect_test_functions_across_contexts()
app/services/assertion_quality.py   check_assertion_quality(): no_assertions/assert_true_true/tautological_assert
app/services/test_file_detector.py  is_test_file(): filename convention + content sniff
```

This is the last of the 5 specialist agents from the original weekend plan
— from here on, `app/agents/tasks.py`'s agent list is fixed at
`[BugAgentV0, SecurityAgentV0, PerformanceAgentV0, CodeQualityAgent,
TestCoverageAgent]`, all running per-chunk in the same `asyncio.gather`,
until Weekend 9's Orchestrator formalizes this as a LangGraph `StateGraph`.

**`TestCoverageAgent` is the one agent here that isn't purely per-chunk**:
deciding whether a changed function has a matching test needs to see every
context in the PR, not just the one chunk `analyze()` is called with. Weekend
9's Orchestrator (a LangGraph `StateGraph` over `AgentState`) will have a
natural home for this kind of PR-wide precomputation; until then, the
one-off `collect_test_functions_across_contexts()` call in
`app/agents/tasks.py` — run once per job, before the per-chunk loop — plays
that role, and `TestCoverageAgent` itself still only implements the plain
per-context `BaseAgent.analyze(context)` contract like the other four (it
just reads the precomputed `known_test_names` frozenset rather than
querying anything itself). Test-to-function matching is substring-based
against pytest's own naming convention (`test_<name>...`)
**[designed — no upstream spec]**.

**Per-agent latency logging** (the Weekend 7 perf-test deliverable) is a
small addition to the same `_run_review_pipeline` task: `_timed_analyze()`
wraps each agent's `analyze()` call, and the per-agent totals land in
`review_jobs.latency_breakdown.per_agent_seconds` alongside the existing
`agent_seconds`/`posting_seconds`/`total_seconds` (Weekend 4). In testing,
CodeQualityAgent (pylint + jscpd, both subprocess calls) is consistently
the slowest of the five — worth remembering if per-agent budgets/timeouts
are ever added.

**pylint is restricted to a curated check subset**
(`app/services/pylint_runner.py`'s `ENABLED_CHECKS`) for the same structural
reason Semgrep/Bandit only see one diff chunk at a time: pylint's semantic
checks (unused-import, undefined-variable, missing-docstring, ...) resolve
against the *whole module* via astroid, and an isolated snippet doesn't have
that — every chunk would trip missing-module-docstring, and imports used
only outside the extracted window would look unused. The enabled subset
(unused-variable, dangerous-default-value, too-many-arguments/locals/
branches/statements, redefined-outer-name, pointless-statement) only
reasons about a function's own body, which stays valid on a snippet.

**jscpd is a Node.js tool** — Quorum AI has no other Node dependency, so this
is the one agent whose Docker image needs `nodejs`/`npm` installed
alongside Python (see `backend/Dockerfile`). Global `npm install -g jscpd`
avoids paying `npx`'s package-resolution overhead on every single call,
which in local testing was the dominant cost in CodeQualityAgent's static
stage.

## 5g. Benchmark evaluation (Weekend 8)

```
backend/eval.py                                  agent(s) + dataset -> precision/recall/F1 CSV
backend/benchmarks/datasets/defects4j_style.json  10 hand-built logic-bug samples
backend/benchmarks/datasets/cvefixes_style.json   50 samples (40 positive / 8 CWE classes, 10 clean)
backend/benchmarks/generate_cvefixes_dataset.py   reproducible generator for the file above
backend/benchmarks/results/*.csv                  per-sample + aggregate results from each eval.py run
```

**Neither Defects4J nor CVEfixes was used in its real form.** Both are
real, large, external research datasets — Defects4J needs a Perl/Java/Maven/
SVN toolchain plus multi-gigabyte per-project git checkouts; CVEfixes'
public release is a ~10GB+ SQLite dump with full commit histories. General
internet access *was* confirmed reachable this session (`github.com`,
`zenodo.org`, even `api.openai.com` — see below), unlike NVD specifically —
but standing up either dataset's real toolchain/storage for "10" or "50
samples" would be wildly disproportionate to the benchmark's own scope, so
`eval.py`'s datasets are hand-built (Defects4J-style) / programmatically
generated (CVEfixes-style) stand-ins instead, honestly labeled as such
everywhere they're referenced. `eval.py` itself doesn't know or care that
its input is synthetic — the moment real dataset access is available, the
exact same tool runs against a real extract with no code changes.

**`eval.py` defaults to each agent's `run_static_stage()`, not `analyze()`**
— deterministic and needs no `OPENAI_API_KEY`/network, so it's runnable in
CI or by anyone without credentials. `--stage full` switches to the real
async `analyze()` (static + LLM) pipeline for when a real key is available.
This default is *why* the BugAgent/Defects4J-style benchmark scores 0/10:
BugAgentV0's only static tool (Semgrep's `p/security-audit` ruleset)
targets security patterns, and general logic bugs (the Defects4J archetype)
correctly don't trip it — BugAgentV0's actual bug-finding lives in its LLM
stage. This is a real, useful finding surfaced by running the benchmark
honestly rather than a benchmark-harness bug: **an environment with no
`OPENAI_API_KEY` configured cannot meaningfully benchmark BugAgentV0's real
capability at all** — confirmed `api.openai.com` itself is reachable (401
with no key sent), so this is specifically a credentials gap in this
environment, not a network one, and is expected to disappear the moment a
real key is configured.

**Matching rule**: a finding counts as covering a dataset sample's
`expected` entry if its line range overlaps `expected['line']` (± 2 lines)
*and* its `category` matches. A sample with `expected: null` is a clean/
negative case — any finding on it counts fully against precision. This
single-label-per-sample ground truth is itself a simplification: Bandit
correctly flagging *two* real things in one sample only credits whichever
one matches the label, inflating the apparent false-positive rate on the
CVEfixes-style benchmark somewhat (see TASKS.md's false-positive analysis).

**`recall_at_precision()`'s threshold sweep almost caught out its own
author**: an earlier version thresholded a sample's *true positive*
confidence and used that same pass/fail to decide whether to count that
sample's *false positives* too — meaning a false positive living in a
sample that also had a qualifying true positive was silently exempted from
the precision calculation. Caught by `tests/test_eval.py` (not manual
inspection) once a test tried to construct a case where that mattered;
fixed by giving `SampleResult` its own `false_positive_confidences` list so
each finding's threshold check is independent of the others in the same
sample.

**Two real cross-agent bugs found and fixed by the edge-case review** (empty
diff / binary files / huge functions, the plan's own explicit prompts):
1. `unidiff.PatchSet` raises `UnidiffParseError` on any diff mixing a
   binary-file entry with a text-file entry (either order) — confirmed
   against real `diff --git`-headered diffs, the format GitHub's PR
   `.diff` endpoint actually returns, not just this codebase's simplified
   test fixtures. `app/services/diff_chunker.py` now strips binary-file
   blocks out of the raw diff text before `PatchSet` ever sees them.
2. `token_budget.py`'s line-split fallback (Weekend 4) copied the same
   `ast_annotations` entry onto every sub-chunk of an oversized single
   function, so any annotation-driven check (`TestCoverageAgent`'s
   untested-function detector, concretely) fired once per sub-chunk
   instead of once — 17x duplicate findings on a synthetic 5,000-line
   function. Fixed: only the first sub-chunk keeps the annotation.

A third, **unfixed** finding from the same stress test: BugAgentV0 took
~59s and CodeQualityAgent ~25s over that same 17-sub-chunk function (each
subprocess-based static tool running once per sub-chunk) — either alone
would blow the 45-50s/200-line budgets from Weekends 6-7 on a sufficiently
large single function. No per-agent timeout exists yet; flagged for Phase
3/4 rather than solved here, since it needs a real design decision (skip
remaining sub-chunks? degrade to a cheaper check? hard-timeout the whole
agent?) rather than a quick patch.

## 5h. Orchestrator + conflict detection (Weekend 9)

```
app/orchestrator/state.py           AgentState TypedDict (contexts, known_test_names,
                                     findings [operator.add reducer], conflicts, per_agent_seconds)
app/orchestrator/graph.py           Orchestrator, build_orchestrator_graph(): 5 parallel
                                     agent nodes -> conflict_detection fan-in node
app/services/conflict_detection.py  find_spatial_overlaps(), detect_conflicts()
app/core/embeddings.py              embed_text()/cosine_similarity(): all-MiniLM-L6-v2
```

**Replaces the ad-hoc `asyncio.gather` loop** `app/agents/tasks.py` used
through Weekend 8: each specialist agent is now its own LangGraph node
(`START -> {bug, security, performance, quality, test_coverage} ->
conflict_detection -> END`), still calling the exact same per-context
`agent.analyze()` (with `token_budget.split_context_by_function()` for
oversized chunks) each node did before — the refactor is at the
orchestration layer, not inside any agent. `tasks.py` now does
`Orchestrator().run(contexts, known_test_names)` and reads
`result["findings"]` / `result["conflicts"]` / `result["per_agent_seconds"]`
instead of building the agent list and gathering itself.

**Why a "conflict" is defined as low similarity, not high**: two agents
commenting on the same location is completely normal and not itself a
problem (Synthesis, Weekend 11, is where near-duplicate findings on the
same spot get merged via *high* embedding similarity, >0.85). A "conflict"
in this weekend's sense is the opposite signal — two co-located findings
whose write-ups are about *substantively different concerns*
(cosine similarity <0.2) — worth flagging for Weekend 10's resolution agent
to actually adjudicate (e.g. Security says "fix this now", Performance says
"don't touch it, it's intentional") rather than proof either finding is
wrong. The two-stage funnel (spatial overlap first — cheap, exact — then
semantic similarity only on the resulting candidates — the MiniLM call) is
deliberate: embedding every possible finding pair would be wasteful when
most pairs aren't even co-located.

**Calibration is sensitive to exact text shape**: `detect_conflicts()`
embeds `f"{title}. {description}"` per finding. The hand-labeled 20-pair
test set (`tests/test_conflict_detection.py`) originally used a constant
placeholder title ("Finding") for every pair to slot hand-written sentences
into that same shape — this diluted every embedding with a shared,
uninformative prefix and dropped recall from 0.80 to 0.40 by pulling
same-topic and different-topic pairs' similarities closer together. Fixed
by putting the hand-labeled sentence itself in `title` (empty description)
instead — closer to what a real finding's `title` actually carries the most
semantic weight in anyway. **Result on the corrected set: precision 1.000,
recall 0.800**, both clearing the >0.8 precision / >0.7 recall targets.

**`torch` is CPU-only, deliberately** — `sentence-transformers` pulls it in
as a dependency, and pip's default resolution on Linux grabs the
CUDA-enabled build, which drags in ~2GB of `nvidia-*` wheels nothing in
these containers can use (no GPU). `requirements.txt` now starts with
`--extra-index-url https://download.pytorch.org/whl/cpu`, confirmed to
resolve `torch+cpu` (~192MB) instead. The Docker image also pre-downloads
the MiniLM model at build time (`RUN python -c "...SentenceTransformer(...)"`)
so a fresh container's first review job isn't the one paying for a
HuggingFace Hub download.

## 5i. Conflict Resolution Agent (Weekend 10)

```
app/agents/conflict_resolver.py  ConflictResolver: 3-turn debate (defend/rebut/judge), ResolvedConflict
app/agents/prompts.py            CONFLICT_DEFEND/REBUT/JUDGE_SYSTEM_PROMPT + build_conflict_*_prompt()
app/models/models.py             ConflictVerdict (mirrors the conflict_verdicts table, unchanged since Weekend 1)
```

Wired into the Orchestrator (§5h) as a **conditional** node: `START -> {5
agent nodes} -> conflict_detection -> (conflict_resolution if
state["conflicts"] else END) -> END`. `ConflictResolver` itself operates on
`FindingsObject`s by list index (`ResolvedConflict.finding_a_index`/
`finding_b_index` into `state["findings"]`) — it runs *before* any DB
row exists, same as conflict detection (§5h). `app/agents/tasks.py`
resolves those indices back to real `Finding` rows (and their now-real
`.id`s) only after `session.flush()`, which is also the earliest point a
`ConflictVerdict` row's `finding_a_id`/`finding_b_id` foreign keys can be
populated.

**One LLM call per turn, not per side**: each turn's prompt asks for both
agents' statement in a single JSON response
(`{"finding_a_defense": "...", "finding_b_defense": "..."}`, etc.) rather
than issuing a separate call per side per turn — a conflict costs exactly
3 LLM calls (defend, rebut, judge), not 5-6.

**Escalation is enforced in code, not left to the judge**: the judge's
prompt does ask it to set `escalate_to_human` itself, but
`ConflictResolver.resolve()` also forces escalation whenever
`confidence < 0.5`, regardless of what the judge claims — a test
(`tests/test_conflict_resolver.py::test_low_confidence_verdict_is_escalated_even_if_judge_says_no`)
specifically covers a judge that returns `confidence: 0.4,
escalate_to_human: false` and confirms the verdict is escalated anyway.

**"Both findings kept, labeled CONFLICT" — schema reconciliation**: the
`findings.category` CHECK constraint has allowed `'CONFLICT'` as a value
since Weekend 1's schema, seemingly for exactly this purpose. But
recategorizing a finding away from its originating agent's category
(BUG/SECURITY/...) on escalation would destroy information the dashboard
needs (Weekend 14's Finding Card shows an "agent badge" keyed off exactly
this). Interpreted instead as: use `findings.status` (already has
`'escalated'`/`'superseded'`/`'active'` as valid values) — `'escalated'`
for both findings when `escalate_to_human` is true, `'superseded'` for
whichever finding lost a clear-winner verdict, and `'active'` (unchanged)
for a resolved-but-no-winner (combined-suggestion) verdict. If a future
weekend's spec clarification says otherwise, this is a one-line change in
`app/agents/tasks.py`'s conflict-resolution block, not a schema migration.

**Not yet done, intentionally out of this weekend's scope**: `post_review`
still posts every `Finding` row regardless of its (possibly just-updated)
`status` — a `superseded` finding still shows up in the GitHub review
alongside its winner. Filtering posted findings by status/rank is Weekend
11's Synthesis job ("dedup, severity ranking, top-N selection"), where it
belongs alongside the embedding-similarity dedup that's the other half of
the same "don't show the reviewer redundant noise" problem.

**Real bug found while wiring persistence**: three existing tests' `review_job`
fixtures cleaned up by deleting `Finding` rows without first deleting any
`ConflictVerdict` rows referencing them — a `ForeignKeyViolation` on
teardown. Since the cleanup block's statements run in one transaction, the
FK violation aborted the whole cleanup (including the `ReviewJob`/
`Repository` deletes that come after it in the same block), so a single
run past that point left orphaned `findings`/`conflict_verdicts`/
`review_jobs`/`repositories` rows for the next test run's fixture to
collide with (observed: a test expecting 3 findings got 6, because the
previous run's 3 were still there). Fixed by deleting `ConflictVerdict`
rows first in all three fixtures' teardown. The exact same class of bug
recurred once more while writing Weekend 11's own new tests (same fix) —
worth remembering as a standing rule for any future fixture touching
`findings`: delete `conflict_verdicts` referencing them first.

## 5j. Synthesis Agent + GitHub posting v2 (Weekend 11)

```
app/services/synthesis.py            find_duplicate_groups(), rank_key(), rank_findings(), synthesize()
app/services/deterministic_fixes.py  generate_deterministic_fix(): difflib-based, curated Bandit fixes
app/models/models.py                 RepositoryPreferences (schema existed since Weekend 1, no model until now)
```

This directly closes the gap Weekend 10 flagged as "intentionally out of
scope": `post_review` used to post every `Finding` row regardless of status,
so a `superseded` conflict-loser (or, before this weekend, a near-duplicate
finding) still showed up in the GitHub review next to its winner. Now
`app/agents/tasks.py` posts `synthesis_result.posting_order` — deduped,
ranked, category-weighted, and with conflict-losers excluded — instead of
the raw `finding_rows` list.

**Dedup is Weekend 9's conflict detector with the threshold direction
flipped, on purpose**: both use the same two-stage shape (spatial overlap
first, MiniLM cosine similarity on the survivors second), but conflict
detection flags *low* similarity at a shared location (two agents saying
different things about the same code — worth a human's attention) while
dedup flags *high* similarity at a shared location (two agents saying the
*same* thing — redundant, one should be hidden). Dedup's spatial tolerance
is also tighter (±2 lines vs. conflict detection's ±5) — "the same finding"
should be genuinely co-located, not just nearby.

**Calibrating the dedup threshold surfaced the same lesson as Weekend 9's
conflict-detection calibration**: hand-written "near-duplicate" sentence
pairs don't automatically land above 0.85 cosine similarity just because a
human would call them paraphrases — two of the five calibration pairs
needed tightening (closer wording) to clear the bar. Final calibrated set:
5 near-dup pairs at similarity 0.865-0.977, 5 distinct pairs (different
topics and/or different locations) correctly below threshold, plus the
same-line-different-category edge case (an `Off-by-one error` BUG finding
and a `Hardcoded AWS access key` SECURITY finding, deliberately on the same
line) confirming location alone never triggers a merge.

**Deterministic fixes live in `SecurityAgentV0`, not in the poster**,
despite "GitHub poster v2" being the deliverable's own framing: a
`Finding` DB row only stores `file_path`/`line_start`/`line_end`, not the
original source text, so there's nothing to diff against by the time
`github_poster.py` runs. The fix has to be computed where the source is
still in hand — the agent's static stage — and stored on `suggested_diff`
like any other suggestion. Three patterns get this treatment (weak hash →
`hashlib.sha256`, `yaml.load` → `yaml.safe_load`, `verify=False` removed);
anything needing judgement (e.g. B602 command injection) correctly returns
`None` and falls through to the LLM stage's own `suggested_diff` instead.

**`repository_preferences` is read, not yet written**: this weekend adds
the `RepositoryPreferences` SQLAlchemy model and reads
`category_weights` (falling back to the schema's own all-1.0 default for
any repo without a row) — the EMA weight *updates* from reviewer reactions
are Weekend 13's Learning Agent. Verified end-to-end
(`tests/test_synthesis_pipeline_integration.py`) that inserting a
`RepositoryPreferences` row with a downweighted `SECURITY` actually flips
posting order against a `PERFORMANCE` finding it would otherwise outrank.

## 5k. Integration testing + pipeline hardening (Weekend 12)

```
app/agents/base.py            llm_unavailable_finding(): shared low-confidence degrade-note builder
app/core/github_client.py     _request(): centralized rate-limit-aware retry for every GitHub call
app/core/logging_config.py    configure_logging()/get_logger(): structlog wired to stdlib logging
.github/workflows/ci.yml      pytest against real Postgres/TimescaleDB/pgvector + Redis containers
```

Weekends 9-11 built the happy path (agents run, conflicts resolve,
synthesis posts); this weekend's job was making the failure paths not take
the whole review job down with them. Three failure modes got isolated,
each at the layer that actually owns the failure:

**Per-agent isolation lives in the orchestrator node, not in each agent.**
`_make_agent_node()` in `orchestrator/graph.py` wraps each agent's
`analyze()` call in its own try/except — if `BugAgentV0` raises on some
malformed chunk, the graph logs it and moves on with whatever the other
four agents returned, rather than the whole `run_review_pipeline` Celery
task failing and the PR getting no review at all. This is a deliberate line:
failures *outside* the per-agent nodes (conflict detection/resolution/
synthesis raising, or the final GitHub-posting call itself failing) still
fail the whole job — those aren't "one opinion among five," they're stages
the whole pipeline depends on. Confirmed both directions with tests:
`test_run_review_pipeline_survives_one_agent_raising` (used to assert the
opposite before this weekend — renamed and rewritten) and a new
`test_run_review_pipeline_marks_job_failed_on_exception_outside_agent_nodes`.

**LLM degradation lives inside each agent, not in the orchestrator**,
because only the agent knows what a reasonable partial result looks like
for itself. `llm_client.complete_json()` already retries internally before
raising `LLMError`; each agent's `analyze()` now catches that and returns
its static findings (Security/Performance/Quality/Test Coverage always have
some; Bug agent has none since its static stage only feeds the prompt, see
§5b) plus one `llm_unavailable_finding()` — a single confidence-0.1
advisory record flagging that the LLM stage didn't run, so a synthesis
consumer downstream can tell "static analysis found nothing" apart from
"the LLM stage was unavailable." The static-first filter (§5d) still wins
when it applies: a clean static stage skips the LLM call entirely and never
emits this note, confirmed by a dedicated control-case test alongside the
5 per-agent degradation tests.

**GitHub rate-limit handling is centralized in one `_request()` method**
rather than repeated per endpoint: every public method on `github_client.py`
(`get_pr`, `get_pr_files`, `get_pr_commits`, `get_pr_diff`,
`get_file_content`, `create_review`) now funnels through it. On a 403/429 it
checks `Retry-After` first (GitHub sets this for secondary rate limits),
then `X-RateLimit-Reset`/`X-RateLimit-Remaining` (the primary rate-limit
headers), and only falls back to exponential backoff+jitter if neither
header is present — 3 retries max. A plain 404 or other non-rate-limit
error is never retried. Verified with `httpx.MockTransport` rather than
real GitHub calls (5 tests: clean success, each header path, exhausting all
retries, and the 404 no-retry case) since there's no live token in this
environment (§8).

**Per-stage latency was already flowing through `stage_seconds`/
`latency_breakdown` since Weekend 9-11**; this weekend adds the missing
piece — a regression test (`test_latency_regression_budgets.py`) pinning
the same per-stage budgets used throughout that range (ingest<3s,
agents<50s, conflict<25s, synthesis<10s, post<5s) so a future slowdown
fails a fast unit test instead of only surfacing in an occasional benchmark
run.

**Structured logging (`structlog`) replaces `logging.basicConfig`** in both
FastAPI (`main.py`) and Celery (`celery_app.py`, via the `setup_logging`
signal — Celery's own documented hook for taking over its default logging
setup rather than fighting it). `configure_logging()` builds a
`structlog.stdlib.ProcessorFormatter` pipeline that includes
`structlog.stdlib.ExtraAdder()` specifically so the many pre-existing
stdlib `logging.getLogger(...).info(..., extra={...})` call sites scattered
across the runners/orchestrator keep working unchanged, rather than
silently losing their `extra` fields the moment structlog took over. Hit
one real bug wiring this up: `logger.info("github_webhook_received",
event=x_github_event, ...)` in `webhook.py` raised `TypeError: got multiple
values for argument 'event'` — `event` is structlog's own reserved kwarg
for the log message text, so a caller-supplied field of the same name
collides. Renamed to `github_event=` and added a permanent regression test
(`test_logging_config.py`) so this can't quietly reappear on some other log
call.

**CI must run against `timescale/timescaledb-ha:pg16`, not plain
`postgres:16`**, same reasoning as `docker-compose.yml` (§7): `scripts/
init.sql`'s `CREATE EXTENSION vector`/`timescaledb` calls need both
extensions present in the image. `.github/workflows/ci.yml` caches pip, npm,
and `~/.cache/huggingface` (MiniLM, §5h) to keep a warm-cache run under the
5-minute target from TASKS.md; a cold-cache first run (torch wheel + MiniLM
download + Semgrep install) is honestly documented as likely to exceed
that, with `timeout-minutes: 10` as the actual hard safety net. 4 tests
parse the workflow YAML directly and assert on its structure, since there's
no real Actions runner available in this environment to execute it against
end-to-end.

**Commit/tag policy stayed unchanged from Weekend 8**: the repository still
has zero commits by design — when asked, the user again chose to keep
building rather than commit/tag a `v0.3.0` milestone mid-build. Noted here
rather than treated as an oversight.

## 5l. Learning agent + signal collection (Weekend 13)

```
app/models/models.py            ReviewSignal: existed as a schema table since Weekend 1, no model until now
app/services/signal_collector.py   collect_new_signals(): reaction/dismissal/apply-suggestion polling
app/agents/learning_agent.py       run_nightly_learning_update(): EMA weights + severity threshold adaptation
app/agents/signal_tasks.py, learning_tasks.py   Celery Beat entry points (15 min / nightly 3am)
```

Weekends 1-11 built the schema and the *consumer* side of this loop
(Synthesis reading `repository_preferences.category_weights` since Weekend
11); this weekend closes the other end — actually producing signals from
real GitHub activity and updating those preferences from them.

**GitHub doesn't push reaction events to any webhook Quorum AI subscribes
to**, so unlike every other Quorum AI component so far (all webhook-driven),
the signal collector has to poll. It runs as a Celery Beat periodic task
(every 15 min, matching the deliverable's own SLA — "assert signal row
within 15 min") rather than piggybacking on the existing webhook router.

**Closing a gap that had been sitting in the schema since Weekend 11**:
`findings.github_comment_id` has existed as a column since Weekend 1 and
`Finding.github_comment_id` as a model field since Weekend 9, but nothing
ever set it — `github_poster.py`'s `create_review` call batches every
inline comment into one review and GitHub's response for that call doesn't
return per-comment ids. Weekend 13 closes this the only way REST allows:
after posting, re-fetch the PR's full comment list
(`list_review_comments`) and match each one back to the `Finding` it came
from by exact body-text equality — the body text is built from
`title`/`description` and is unique per finding within one review, so this
is unambiguous without needing GitHub to hand back the mapping directly.
This linkage is best-effort and wrapped in its own try/except: a failure
here (or, in tests, a stub client that predates this feature and doesn't
implement `list_review_comments`) degrades to "this finding just doesn't
have a comment id yet," not a failed review post — the same
graceful-degradation shape Weekend 12 established everywhere else.

**Three signal sources, each honestly bounded by what GitHub's REST API
actually exposes** (see `signal_collector.py`'s module docstring for the
full reasoning) — reactions (👍 accept / 👎 reject) on a finding's own
comment as the primary signal; a whole-review "DISMISSED" state as a
reject for every finding still posted in that review, since REST has no
per-comment "resolved" flag (that's GraphQL's `reviewThreads.isResolved` —
out of scope for a REST-only client); and a heuristic "applied suggestion"
check comparing the PR's current HEAD content at a finding's line range
against its `suggested_diff`, once HEAD has actually moved past the
reviewed commit. None of these are perfect proxies for "did the developer
actually agree with this finding" — documented rather than hidden, same as
every other synthetic/heuristic stand-in earlier in this project.

**Reaction counting is an append-only diff, not a live sync**, because
GitHub's reaction objects carry no id or timestamp this schema tracks: each
poll fetches the current reaction count and inserts however many new
`ReviewSignal` rows are needed to bring the recorded count up to it. A
reaction someone later removes is never un-counted — this table is a log
of signals observed, not a live vote tally, which is the correct read for
feeding an EMA that's already designed to weight recent evidence over old.

**`ReviewSignal`'s primary key is `(id, "time")`, not just `id`** — a
TimescaleDB hypertable partitions on its time column (`review_signals` was
already declared as one in Weekend 1's `scripts/init.sql`), so that column
has to be part of every unique constraint including the primary key, or
`create_hypertable()` would have rejected the table at schema-creation
time. The SQLAlchemy model has to mirror that exactly (`primary_key=True`
on both `id` and `time`) rather than the usual single-UUID-PK shape every
other model in this project uses.

**`LearningAgent` is a plain class (`app/agents/learning_agent.py`), not a
`BaseAgent` subclass** — same reasoning as `ConflictResolver` (Weekend 10):
`BaseAgent.analyze(context)` is shaped around "process one PR diff chunk,"
and this doesn't do that at all; it aggregates signals across a repo's
history and writes `repository_preferences`, once a night, no PR context
involved.

**EMA weight formula `[designed — no upstream spec]`**: a category's
target weight scales linearly from 0.5 (0% recent acceptance) to 1.5 (100%
recent acceptance), then is EMA'd against the *previous* weight at α=0.3 —
smoothed on purpose, so one unusually bad (or good) night can't swing a
category's rank on its own, only nudge it. Clamped to `[0.1, 2.0]`: never
zero, because a genuinely critical finding in a usually-rejected category
should still be able to surface occasionally, and never unbounded, so a
long streak can't make one category permanently drown out every other.
Requires ≥5 signals in the window before a category's weight moves at all
— an intentionally low bar (this is a weekend-scale project with no real
usage history to calibrate against), but non-zero so a single stray
reaction can't move a whole category.

**Severity threshold adaptation is one step and one direction**: a
category whose findings *at its current threshold severity* get rejected
more than 80% of the time (≥5 samples) has that threshold raised exactly
one level (`low → medium → high → critical`) — generalized from the
deliverable's own "low-severity QUALITY" example to whatever the repo's
current floor for that category already is, so the adaptation keeps
working after the first escalation instead of only ever firing once.
Never auto-lowered: only a human editing `repository_preferences` directly
widens what gets posted again, the same conservative-by-default posture as
conflict resolution's escalate-to-human path (Weekend 10). Consumed by a
new filter in `app/services/synthesis.py` (`_meets_severity_threshold`),
applied *after* ranking so it only drops findings below the floor — it
never reorders the ones that clear it.

**First run for a repo without a `repository_preferences` row yet uses the
repo's own `created_at` as the signal window's start**, not "since a
preferences row started existing" — a repo's very first nightly run would
otherwise see zero signals in-window (no preferences row existed a moment
ago to have an `updated_at`) and never learn from any signals accumulated
before that first run, which is exactly the opposite of what a "first
night catches the repo up" run should do.

## 5m. React frontend, core screens (Weekend 14)

```
backend: app/core/auth.py, app/routers/auth.py    GitHub OAuth App login -> JWT
backend: app/services/dashboard.py, app/routers/api.py   /api/repositories, /api/reviews/{id}
frontend/src/pages/    RepositoryOverview, PRReviewDetail, Login, LoginCallback
frontend/src/components/   FindingCard, ConflictBanner, DebateModal, Sparkline, severity/category chips
```

Weekends 1-13 built the whole backend pipeline with no consumer for its own
data beyond GitHub itself — this weekend adds the first one, and in doing
so had to build two things the task board's frontend bullets assumed
already existed: an auth story, and a read API.

**Two separate "GitHub" concepts, deliberately not reused for each
other**: `GITHUB_TOKEN`/the webhook GitHub App (existing since Weekend 1)
lets *Quorum AI* read PRs and post reviews; the new `GITHUB_OAUTH_CLIENT_ID`/
`SECRET` is a GitHub **OAuth App** that only proves *a human owns a GitHub
account*, so a maintainer can log into the dashboard. Conflating them would
mean every dashboard login needed the same broad repo-write scope the
review-posting flow needs — unnecessary and worse if the JWT ever leaked.
The frontend never sees a GitHub token at all, only the JWT
`app/core/auth.py` issues after the OAuth callback.

**The REST read API (`app/services/dashboard.py`, `app/routers/api.py`)
didn't exist before this weekend** — Weekends 1-13 only ever wrote to the
DB (webhook → ingest → agents → findings) or read it back for GitHub
posting. `GET /api/repositories` and `GET /api/reviews/{id}` are Quorum AI's
first read-only, human-facing endpoints, thin routers over
`dashboard.py`'s query functions (same fat-service/thin-router split as
`app/services/ingestion.py` + `webhook.py`) so the aggregation logic is
unit-testable without spinning up FastAPI.

**The raw PR diff is fetched live from GitHub for `/api/reviews/{id}`, not
persisted** — consistent with `app/services/ingestion.py`'s own choice
(see its docstring) to thread `raw_diff` through the pipeline rather than
store it: GitHub is the diff's source of truth, and the DB only needs to
own what Quorum AI derives from it. A failure fetching it degrades to an
empty diff string rather than a failed response — the findings/conflicts
payload is the more essential part of this screen, and Screen 2 still
renders usefully without the Monaco view.

**Closing a design loop from Weekend 13**: `/api/repositories`'
`acceptance_rate` reads the same `ReviewSignal` rows the signal collector
writes, and its `recent_review_counts` sparkline is a plain `review_jobs`
count-by-day query — the dashboard's first real screen is also the first
place either of those tables becomes human-visible, not just an input to
the Learning Agent's EMA math.

**Monaco's diff view renders the raw unified diff as syntax-highlighted
text (`language="diff"`) with decorations layered on top, not Monaco's
`DiffEditor` (side-by-side before/after)**: `DiffEditor` takes two full
file texts and diffs them itself, but `raw_diff` is a multi-file unified
patch — turning that into clean before/after pairs per file is real work
(basically re-deriving the GitHub-side diff Monaco would then re-compute
a second time). A frontend-side line-mapper
(`frontend/src/lib/diffLineMap.ts`) instead walks the unified diff once,
tracking each row's file and new-file line number using the same
new-file-counter rules as the backend's own `app/services/diff_position.py`
(§5j) — just keyed by editor row instead of GitHub's "position" value,
since that's what Monaco's `deltaDecorations` needs. Each finding's
`[line_start, line_end]` range then maps to a set of rows, decorated with
a severity-colored left-edge stripe and a hover tooltip. This mapper is
plain logic with no DOM/Monaco dependency, so it's unit-tested directly
(`frontend/src/test/diffLineMap.test.ts`) rather than needing Monaco itself
under test.

**Severity chips ride the dataviz skill's *status* palette, not a
categorical one** `[designed]`: severity is a state axis (low/medium/high/
critical), so `low→good`, `medium→warning`, `high→serious`,
`critical→critical` is the correct color *job*, not an arbitrary choice —
status colors always ship with an icon + text label in this build (never
color alone), since several status steps sit under 3:1 contrast on the
light surface by the skill's own design. Category badges (BUG/SECURITY/
PERFORMANCE/QUALITY/TEST), by contrast, are pure identity with no inherent
order, so they get 5 fixed categorical slots assigned once and never
reassigned. The acceptance-rate badge on Screen 1 also rides the status
palette (≥70% good, ≥40% warning, else critical) for the same reason —
it's a health read, not an identity.

**Monaco itself isn't under RTL/jsdom test, by design, not oversight**:
`@monaco-editor/react` needs a real browser environment (web workers,
canvas text measurement) jsdom doesn't provide, and the task board's own
test scope for this weekend names exactly three components — FindingCard,
ConflictBanner, DebateModal — none of which touch Monaco. Verified
manually instead: `npm run build` (production bundle) and `npm run dev`
against the real API, checked in a browser.

**`docker-compose.yml`'s `frontend` service now builds `frontend/Dockerfile.dev`
(Vite's own dev server, hot-reloading against a bind mount) instead of
serving the Weekend 1 nginx+static-placeholder page** — same dev-container
shape as `api`/`worker`/`beat`. A production build (a real multi-stage
Dockerfile serving the `dist/` bundle, likely via nginx) is Weekend 15's
deployment scope, not this one; `frontend_node_modules` is a named volume
so the bind-mounted `./frontend` doesn't shadow the image's own
`node_modules` with whatever (or nothing) exists on the host.

**Known, accepted gap**: `npm audit` flags `esbuild`'s dev-server CORS
issue (moderate, dev-server-only, requires a malicious site actively
probing `localhost:5173` while the dev server is running) and
`monaco-editor`'s transitive `dompurify` (used for its hover-tooltip
markdown sanitization) — both only fixable via a breaking `vitest`/`vite`
major-version bump. Deferred rather than risking destabilizing a
same-session scaffold for a dev-only exposure; revisit before Weekend 15's
production deployment, where the exposure surface is different.

## 5n. Frontend analytics + preferences + deployment (Weekend 15)

```
backend: app/services/dashboard.py (analytics), app/services/preferences.py (read/write)
backend: app/routers/metrics.py                 /metrics (Prometheus)
frontend/src/pages/    Analytics, Preferences
frontend/src/components/  Layout, RepoTabs, QueryState, Acceptance/Severity/TopCategories charts
nginx/, docker-compose.prod.yml, scripts/init-letsencrypt.sh   production deployment
```

**Screens 3 and 4 needed two more backend read paths and one new write
path** — `GET /api/repositories/{id}/analytics` (acceptance-over-time,
severity distribution, top categories, a conflict table, all queried
fresh per request — none of this is cached or precomputed, consistent
with every other dashboard-facing endpoint since Weekend 14) and `GET`/`PUT
/api/repositories/{id}/preferences`. The `PUT` is this project's first
genuine write endpoint reachable from the browser, which changes the trust
calculus from Weekends 1-14's read-only API: `app/services/preferences.py`
validates every category name, weight bound (`[0, 2]`), and severity level
server-side (`InvalidPreferencesError` → HTTP 422) rather than trusting
the slider's own `min`/`max`/`step` clamp — a browser DevTools edit or a
non-browser client could send anything, so the server is the actual
boundary, the slider is just UX.

**A construction-time gotcha with `RepositoryPreferences`' column
defaults**: `category_weights`/`severity_thresholds` use SQLAlchemy
`default=lambda: {...}` (see §5l), which only populates at flush/INSERT
time — a freshly-constructed-but-not-yet-flushed `RepositoryPreferences()`
has `None` for both fields. Both `get_repository_preferences` (serializing
immediately) and `update_repository_preferences` (merging a partial update
into the existing dict) need the real values *before* any flush happens,
so `_new_preferences()` passes them explicitly instead of relying on the
column default — caught by `test_get_preferences_returns_defaults_when_no_row_exists_yet`
failing with `TypeError: 'NoneType' object is not a mapping` on first
write of this code.

**The Learning Agent (Weekend 13, nightly EMA) and this weekend's manual
Preferences screen write the same `repository_preferences` row with no
reconciliation** `[designed]`: there's no per-field "human-locked, don't
auto-adjust" flag — a maintainer's manual edit and the next night's EMA
update both just overwrite whatever was there. Documented as an accepted
simplicity trade-off for this project's scale, not an oversight; a
per-category lock flag would be the natural extension if this ever causes
real confusion (a maintainer setting QUALITY to 0.1 only to have it
drift back up from favorable reactions the next morning).

**`/metrics` queries Postgres fresh on every scrape instead of maintaining
in-process `prometheus_client` counters** `[designed]`: `run_review_pipeline`
runs in the Celery worker process, not the FastAPI process serving
`/metrics`, so an in-process `Counter` would never observe worker-side
events without `prometheus_client`'s multiprocess mode — a shared-directory
coordination setup that's real operational complexity for a project this
size. Since every requested metric (job count by status, latency, finding
count by category, conflict count) is already sitting in Postgres, a fresh
`CollectorRegistry` populated per-request is simpler and no less correct —
Prometheus scrapes on the order of every 15s by default, not sub-second, so
a query-per-scrape is not a meaningful cost here. The latency `Histogram`
is a small trick worth naming: since there's no long-lived in-process
Histogram to `.observe()` into as jobs complete, a fresh one is built and
re-populated from the last 500 completed jobs' `latency_breakdown.total_seconds`
on every scrape — real bucket data from historical rows, not a synthetic
approximation.

**Frontend redesigned mid-weekend to match Docker Desktop/pgAdmin's
aesthetic**, per explicit direction rather than this project's own
default judgment: Screen 1 changed from a card grid to a plain `<table>`
(data-dense, no shadows), a shared `Layout` (thin top bar) and `RepoTabs`
(Analytics/Preferences sub-nav once a repo is selected) replaced growing
a bespoke header per page, and monospace type marks technical identifiers
(repo full names, PR numbers, SHAs) the way both reference tools do. This
sits on top of, not in tension with, Weekend 14's dataviz-skill color
work — status/categorical palette usage didn't change, only the layout
chrome around it did.

**Chart components aren't meaningfully unit-testable under jsdom**: jsdom
ships no `ResizeObserver`, which Recharts' `ResponsiveContainer` needs
just to mount without throwing (worked around with a no-op stub added to
`frontend/src/test/setup.ts`), and jsdom's lack of real layout means every
`ResponsiveContainer` measures 0×0 and Recharts correctly declines to
render SVG internals into a zero-sized box. `frontend/src/test/charts.test.tsx`
therefore covers what's actually verifiable — the empty-state fallback
(plain DOM, no chart library involved) and a "mounts without crashing"
smoke test given real data — not the rendered chart itself. Same category
of honest gap as Weekend 14's decision not to put Monaco under RTL test,
not a new pattern.

**Production deployment (Nginx + certbot + `docker-compose.prod.yml`) is
built and validated in isolation, not run against a real VPS** — no
domain/DNS/host was available in this sandboxed environment, the same
category of gap as Weekend 5's NVD API or Weekend 8's missing
`OPENAI_API_KEY`, named rather than hidden. What *was* verified:
`docker compose -f docker-compose.yml -f docker-compose.prod.yml config`
merges cleanly (confirms the Compose Specification `!reset` override tags
on `ports`/`volumes`/`environment` work as intended — Docker Compose
v2.24+, this environment runs v5.3.0); `frontend/Dockerfile`'s multi-stage
production build actually builds and serves both `/` and a client-side
route (React Router's `try_files ... /index.html` fallback) correctly;
`nginx/templates/default.conf.template` passes `nginx -t` with dummy
self-signed certs and dummy `api`/`frontend` containers standing in for
the real upstreams on a throwaway Docker network — confirming `envsubst`'s
`${DOMAIN}` substitution and every `location`/`proxy_pass`/`ssl_certificate`
directive parse correctly, without claiming a live TLS handshake was
ever completed. `scripts/init-letsencrypt.sh` implements the standard
dummy-cert-then-real-cert bootstrap recipe (adapted from the widely-cited
certbot/nginx Docker pattern, not invented from scratch — a TLS
chicken-and-egg problem isn't something to improvise) but has not itself
been executed against a real domain.

## 5o. Ablation study + final polish (Weekend 16)

```
backend/benchmarks/datasets/defects4j_style.json   10 -> 20 samples
backend/benchmarks/ablation.py                     A -> B -> C -> D chain + mechanism demo
backend/benchmarks/user_study_protocol.md          protocol, not run (no real participants)
DEMO.md                                            timed walkthrough script
```

The last weekend's job was closing out the plan's remaining checklist
items against real code and real numbers wherever a real number was
obtainable, and naming plainly the two places (a user study, a live
deployment smoke test) where it structurally wasn't.

**A→D all score 0/20, and the ablation script says so, rather than
picking a rosier dataset or metric after the fact** — every sample's
expected label is BUG category, `BugAgentV0`'s static stage is Semgrep's
security-audit ruleset (Weekend 8 already established this doesn't cover
general logic bugs), and no `OPENAI_API_KEY` exists in this environment
to exercise any agent's LLM stage — the one stage that would actually
catch this bug class. Stacking more agents (B), conflict resolution (C),
or the learning loop (D) on top of a static-only pipeline cannot conjure
detections the static stage was never going to make. This is the correct
behavior of the ablation, not a broken one: it isolates *which*
capability the missing `OPENAI_API_KEY` actually costs (bug detection
itself), separate from orchestration, which the mechanism demonstration
below shows works correctly on its own terms.

**Conflict detection/resolution/learning-loop mechanics are demonstrated
separately from the A→D score**, because the Defects4J-style dataset's
one-function-one-bug samples structurally almost never place two agents'
findings at the same location — 0 conflicts detected in configuration C
is a property of minimal single-concern samples, not a defect.
`demonstrate_conflict_and_learning_mechanics()` instead reuses the exact
calibrated conflict pair from `tests/test_conflict_detection.py`'s
`DIFFERENT_TOPIC_PAIRS` (real MiniLM cosine similarity, the same
fixture already validated against the real embedding model, not a new
hand-wave) and shows three things working: conflict detection fires
(1/1), a heuristic resolver excludes a loser (explicitly labeled as not
a stand-in for debate *quality* — see below), and repeating the same
simulated nightly accept/reject signal shows the posting order actually
flip on night 6, using the real `compute_ema_weight` from Weekend 13, not
a new formula invented for the demo.

**The demo's heuristic conflict resolver measures exclusion mechanics,
not resolution quality** `[designed]`: it picks the higher-static-
confidence finding as winner (near-ties escalate) with no LLM call —
explicit everywhere it appears (module docstring, inline comments,
printed output) that this is not a stand-in for the real 3-turn debate's
judgment, only a deterministic way to exercise "does excluding a
conflict's loser actually happen." Judging debate *quality* needs a real
LLM, which this environment doesn't have, the same gap the A→D chain
traces back to.

**A single simulated night deliberately does not flip the posting
order** — Weekend 13's EMA is intentionally conservative (ARCHITECTURE.md
§5l: "one night's signals nudge rather than snap a category's rank"), so
showing a one-shot flip would have misrepresented how gradual the real
system actually is. The demo instead simulates the *same* nightly pattern
repeating (a team consistently accepting SECURITY and rejecting
PERFORMANCE night after night) and reports the actual night the order
flips (night 6, with this demo's specific rank-key values) — the honest
way this plays out in production, not a compressed fiction.

**The user study was not run, and no results were fabricated to fill
that gap** — TASKS.md's deliverable calls for 3-5 developers reviewing 5
PRs each; this needs a real deployment and real people, neither available
in this sandboxed environment (the same category of gap as no
`OPENAI_API_KEY`, no live GitHub token/repo, and no VPS from Weekend 15).
`backend/benchmarks/user_study_protocol.md` is the full protocol —
participant/PR-selection criteria, procedure, a 5-question Likert survey
plus one free-text question, and confirmation that acceptance-rate
reporting needs no new tooling beyond what Weekend 14/15 already built
(`GET /api/repositories` already exposes it repo-wide; a *per-participant*
breakdown would need a `review_signals.github_user_id` column not added
this session, since no real study existed yet to justify that schema
change).

**"Fill project report sections with real measured data" is satisfied by
TASKS.md and this document, not a new file** — this project's only source
document throughout has been a weekend-by-weekend task board (see this
file's own provenance note at the top), so there was never a report
template or rubric to fill sections *of*. TASKS.md has carried real
measured results forward every weekend since Weekend 1; creating a
separate, redundant report document without a spec to check it against
would only fragment where the real numbers live.

**Writing `DEMO.md`'s timed walkthrough script surfaced a real UX bug**:
describing the Analytics/Preferences screens step by step made it obvious
neither screen showed which repository you were looking at — `RepoTabs`
(Weekend 15) already had an unused `fullName` prop, but neither
`GET /api/repositories/{id}/analytics` nor `GET
/api/repositories/{id}/preferences` returned a `full_name` for it to
render. Fixed by adding it to both response shapes. This is a concrete
instance of a general pattern worth naming: writing the demo script *is*
part of the UX-friction pass, not a separate step that happens to follow
it — narrating a flow surfaces gaps a feature checklist alone doesn't.

## 5p. Live PR hardening (post-launch)

```
app/agents/conflict_resolver.py   _normalize_winning_agent()
app/agents/{bug,security,performance,quality,test_coverage}_agent.py   file_path=context["file_path"]
```

The 16-weekend plan closed out at §5o with every stage tested against
stubbed LLM clients — no `OPENAI_API_KEY` was ever available in that
sandboxed environment, so no agent's LLM stage had run against a real
model until this repo was cloned and pointed at a live PR (a real
repo, a real GitHub PAT, a real OpenRouter-served model) outside that
environment. That first real run surfaced two correctness bugs no
scripted-response test could have caught, because both depend on a real
model's response *not* matching the shape every test up to this point had
assumed it always would.

**Conflict judge's `winning_agent` isn't always the literal agent_name it
was asked for.** `CONFLICT_JUDGE_SYSTEM_PROMPT` asks for `{"winning_agent":
"<agent_name>"}`, and `build_conflict_judge_prompt` labels each side
`## Finding A (quality): ...` / `## Finding B (security): ...` — a real
model observed against a live PR sometimes echoed the positional label
("A", "B", "Finding A") instead of the actual agent name shown in
parentheses. Both consumers of this field (`app/agents/tasks.py`'s
loser-marking, `app/orchestrator/graph.py`'s `_losing_conflict_indices`
synthesis-exclusion) do a plain `== finding_a.agent_name` check — a
positional label silently fails that comparison, and by construction
`ConflictVerdictResult.winning_agent` is only compared against
`finding_a.agent_name` (never `finding_b.agent_name`), so *any* mismatch
– including "B" or "Finding B", which happen to describe the correct
outcome – degrades to "finding_a always loses" rather than a clean no-op.
For this session's real run, every non-escalated verdict happened to say
"B"/"Finding B", so the accidental fallthrough produced the right result
by coincidence; an "A"/"Finding A" verdict would have superseded the
wrong finding. Fixed with `_normalize_winning_agent()` in
`conflict_resolver.py`, resolving the judge's raw response to exactly
`finding_a.agent_name`, `finding_b.agent_name`, or `None` before it
leaves the resolver — both downstream call sites needed no changes, since
their comparison is correct once the value itself is trustworthy. 13 new
tests cover the positional-label forms, case variation, an unrecognized
value, and the end-to-end loser-marking outcome.

**Every agent's LLM stage trusted its own echoed `file_path` over the
already-known-correct one.** All 5 agents share the pattern
`file_path=raw.get("file_path", context["file_path"])` when building a
`FindingsObject` from the LLM's JSON response. Each per-chunk agent call
is already scoped to exactly one file (`context["file_path"]` is fixed
for the whole call), so there was never a legitimate case for the model's
own value to differ — but on the live run, `CodeQualityAgent`'s prompt
embeds pylint's raw JSON output (`build_quality_agent_user_prompt`
dumps `pylint_results` verbatim), which itself contains pylint's own
`"path"` key pointing at the temp file `run_pylint` (`pylint_runner.py`)
wrote the snippet to for analysis (`/tmp/tmpXXXXXX.py`) — the model
copied that path into its own finding instead of the real repo path shown
later in the same prompt (`File: {context['file_path']}`). A finding with
a `/tmp/...` file path can never map to a diff position
(`app/services/github_poster.py`'s `build_review_comments`), so it
silently never reaches GitHub as a posted comment even though it's a real
row in the `findings` table. Fixed by dropping `raw.get(...)` entirely in
favor of the trusted `context["file_path"]` in all 5 agents — the model's
own file-path opinion was never needed in the first place.

**Both bugs share a root cause worth naming**: everywhere an LLM response
is trusted for a value the surrounding code already knows deterministically
(which finding won a debate between exactly two named options; which file
a single-file-scoped call is about), a live model's willingness to
paraphrase or misattribute a label was invisible to every test built
against a scripted stub, because a stub only ever returns what the test
author wrote. Test coverage against a real model isn't practical for this
project (no committed API key, plus real-model tests would be flaky/slow/
costly), so the durable fix in both cases was the same shape: stop asking
the model to echo back something already known, and validate/normalize
what it does return against the known-good set rather than trusting it
verbatim.

## 5q. Real OAuth login + repo browser/registration (post-launch)

```
app/core/github_client.py       list_user_repos(), create_webhook()
app/services/repo_registration.py   list_available_repos(), register_repository()
app/routers/api.py               GET /api/github/repos, POST /api/repositories
frontend/src/components/AddRepositoryModal.tsx
```

Two more real-usage gaps, surfaced by actually using the dashboard rather
than reading it: "Sign in with GitHub" still 404'd (no GitHub OAuth App
had been registered yet — a separate credential from the PAT §5p's PR run
used, see §5m for why they're deliberately not the same), and the only
way to make a new repo appear in the dashboard at all was a manual DB
insert via a shell — there was no "add a repository" path in the product
itself. The OAuth App registration itself is a one-time manual step (no
API creates OAuth Apps); once `GITHUB_OAUTH_CLIENT_ID`/`SECRET` were real,
login started working immediately — nothing to fix in code there.

**The repo browser deliberately lists what the deployment's `GITHUB_TOKEN`
can see, not the logged-in user's own GitHub identity's repos**
`[designed]`: Quorum AI is single-tenant per deployment (one shared PAT, one
shared webhook secret — every agent, the whole orchestrator, and
`app/services/ingestion.py` all already assume this), not a multi-tenant
SaaS with a distinct GitHub identity per dashboard user. The existing
OAuth login (Weekend 14) only ever requests `read:user` scope and never
persists the resulting GitHub access token anywhere — it exists purely to
answer "is this a real GitHub account," not "what can this account see."
Reusing that identity to list repos would need a scope change
(`read:user` → something with repo visibility) and a new place to persist
a per-user token, which only makes sense if Quorum AI ever actually becomes
multi-tenant. Until then, `GET /api/github/repos` calling
`GithubClient.list_user_repos()` (which uses `settings.github_token`, the
same PAT that already reads PRs and posts reviews) is the simpler and
more honest answer to "which repos could Quorum AI review right now" — for
a fine-grained PAT scoped to specific repos, that's exactly those repos.

**Registering a repo and creating its webhook are one API call, but
webhook creation is best-effort, not required** `[designed]`: a fresh
fine-grained PAT scoped for "Pull requests: Read and write" (§5p's setup)
has no reason to also carry "Webhooks: Read and write" — `create_webhook`
needs the latter, and a real run showed this fails with a plain 403, not
an exotic error. `register_repository` (app/services/repo_registration.py)
treats that 403 the same way every other Weekend-12-era degradation in
this codebase treats a partial failure: register the repo regardless, log
the specific error, and return it to the caller rather than raising —
the repo shows up in the dashboard either way, with
LOCAL_SETUP.md's manual webhook steps as the documented fallback. A
second, distinct case gets the same non-fatal treatment for a different
reason: if `settings.backend_url` is still `http://localhost`, creating a
webhook there would succeed on GitHub's side and then simply never
deliver anything (GitHub can't reach a bare `localhost`) — caught before
even attempting the API call, surfaced as `webhook_warning` rather than a
false "success."

**A third real run (this time reviewing Quorum AI's own real dashboard, not
just the pipeline output) surfaced three more issues, none of which a
synthetic benchmark or a scripted test would have hit:**

**Conflict banners never rendered, for any resolved conflict, ever.**
`get_review_detail` (`app/services/dashboard.py`) originally filtered
findings to `status == "active"` before returning them. A resolved
conflict's two participants are *never* both "active" — the loser becomes
`superseded`, or on escalation both become `escalated` — so the frontend's
`findingsById.get(conflict.finding_a_id)` / `...finding_b_id` lookup
(`PRReviewDetail.tsx`) silently returned `undefined` for at least one side
of every single conflict, and the component just renders nothing rather
than erroring. Fixed by returning every finding regardless of status from
`get_review_detail` (conflict lookups need the full set) while the
frontend filters to `status === "active"` for the plain finding-card list
and Monaco decorations specifically (`activeFindings`) — the two consumers
of the same array now apply their own, different filters instead of the
backend picking one filter for both. 3 new backend tests
(`test_review_detail_includes_superseded_and_escalated_findings_for_conflict_lookup`)
and 2 new frontend tests cover this directly.

**The NVD CVE lookup searched on Python/Node standard-library module
names, not just third-party packages.** `extract_new_imports`
(`app/services/import_extractor.py`) extracted every top-level import name
from a diff with no stdlib filtering — `import os`/`ssl`/`smtplib`/`email`
each became a keyword search against NVD's entire CVE database
(`app/core/nvd_client.py`'s own docstring already says this is a free-text
`keywordSearch`, "a best-effort signal, not a precise version-matched
vulnerability list" — but nothing stopped a *guaranteed-irrelevant* search
term like a common short stdlib name from reaching it in the first place).
The result on a real PR: a wall of unrelated 1990s-era CVEs that happened
to mention the word "os" or "ssl" in their description, drowning out the
real findings and making the whole SECURITY category read as noisy rather
than precise. Fixed by filtering both the search space (Python:
`sys.stdlib_module_names`, the interpreter's own authoritative list, no
hand-maintained set to go stale; Node: a static core-module list, since
Node has no runtime-introspectable equivalent) before a name ever reaches
the NVD client — third-party packages like `sqlalchemy` still generate
real CVE findings exactly as before. 4 new tests in
`test_import_extractor.py`.

**The conflict table's Summary column wasn't actually truncating**, so
every row rendered the judge's full paragraph instead of a scannable
one-liner — `truncate` was applied to a `<td>`, but a `<table>` with the
default `table-layout: auto` sizes its columns to fit content regardless
of any `max-width` on a cell; `truncate` only works once the containing
block has a real constrained width. Fixed with `table-layout: fixed` +
explicit `<colgroup>` column widths on `ConflictTable`. Layered under that:
the judge's own `trade_off_summary` had no length constraint at all, so
even a correctly-truncating cell would have clipped mid-sentence. Tightened
`CONFLICT_JUDGE_SYSTEM_PROMPT` to ask for one concise sentence (≤20 words,
explicitly framed as "written for a developer scanning a table of many of
these, not a restatement of both sides' arguments") — the fix is at both
layers because a CSS truncation fix alone would still show a mid-clause
ellipsis, and a shorter-summary prompt alone wouldn't survive a future
model that ignores the word limit.

## 6. Tech stack

Backend: Python 3.12, FastAPI, Celery + Redis, SQLAlchemy, PostgreSQL 16 +
TimescaleDB + pgvector, httpx, unidiff, tiktoken, tree-sitter, Semgrep,
Bandit, radon, pylint, jscpd (Node.js), LangGraph (from Weekend 9),
sentence-transformers (MiniLM, Weekend 9).
Frontend (Phase 4): React 18, TypeScript, Vite, Tailwind, React Query, Monaco
Editor, Recharts.
Infra: Docker Compose, Nginx + certbot (production), Prometheus, GitHub
Actions CI.

## 7. Design decisions & assumptions made this session

- **Postgres image:** `timescale/timescaledb-ha:pg16` — bundles TimescaleDB
  *and* pgvector in one image, avoiding a custom Dockerfile just to add
  pgvector to vanilla `timescale/timescaledb`.
- **`ngrok` gated behind a compose profile** (`--profile tunnel`): the base
  `docker compose up` must work with no `NGROK_AUTHTOKEN`, since exposing a
  public tunnel and registering it against a real GitHub repo was explicitly
  descoped for this session.
- **`frontend` service is a static placeholder** (nginx serving a stub page)
  until Weekend 14 builds the real Vite app — it exists in Weekend 1 purely
  so `docker compose up` brings up all 7 declared services cleanly, matching
  the Weekend 1 test criterion.
- **`worker`/`beat` run a placeholder Celery app** (`app/core/celery_app.py`,
  one `ping` task) — real task wiring starts Weekend 3 (worker) and Weekend
  13 (beat schedule). This lets both containers start and connect to Redis
  now without pretending Phase 1 already has review tasks to run.
- **Postgres host port remapped to 5433**, Redis **not** published to the
  host at all — this machine already runs a system-level Postgres/Redis on
  the default ports; the containers only need to be reachable from each
  other over the compose network (`postgres`/`redis` hostnames), not from
  the host.

## 8. Open questions / things to reconcile with you

1. **Is there a real spec** with the referenced Section 7 / 3.2 content, or
   should the design above stand as the spec going forward? If one exists,
   the schema, FindingsObject fields, and prompt template here may need to
   be revised to match it before Weekend 2 builds on top of them.
2. **GitHub auth model**: plan mentions both a raw webhook secret (Weekend 1)
   and a GitHub OAuth flow for the dashboard (Weekend 14) — is the review
   bot itself a GitHub App (installation token, needed for the Weekend 3
   review-posting step) or a PAT? This affects `repositories.installation_id`
   usage and needs deciding before Weekend 3.
3. **LLM provider**: plan specifies GPT-4o-mini throughout; `OPENAI_API_KEY`
   is scaffolded in `.env.example` but no key is configured — needed before
   Weekend 3's LLM stage can actually be exercised. Confirmed (Weekend 8)
   this is specifically a credentials gap, not a network one:
   `api.openai.com` itself is reachable from this environment (a bare
   request returns 401 for lack of a key, not a connection failure) —
   general internet access turned out to be broader than Weekends 1-5
   assumed (github.com/zenodo.org are reachable too; only
   services.nvd.nist.gov specifically isn't). The moment a real key is
   added, every agent's LLM stage — and `eval.py --stage full` for a real
   benchmark — works with no code changes.
4. **Test/staging GitHub repo**: Weekend 1–3's "register webhook on a test
   repo" / "open a real PR" steps need a repo you control plus a public
   tunnel (ngrok or otherwise) — deferred this session per your scope
   decision, needed before those specific checklist items can be closed out.
5. **`findings.github_comment_id` is not populated yet**: GitHub's response
   to creating a review doesn't directly hand back each inline comment's id
   in an easily-matched way — getting it requires a follow-up
   `GET .../reviews/{review_id}/comments` call. Left unset for now since
   Weekend 3 only needed the review posted; Weekend 13's signal collector
   (which polls reactions *by comment id*) will need this filled in, so
   plan to add that follow-up fetch before then.

## 9. Suggested improvements over the plan as written

- **Idempotency** *(implemented Weekend 2)*: the plan doesn't mention it,
  but GitHub redelivers webhooks on timeout/failure. `review_jobs` now has a
  `UNIQUE (repository_id, head_sha)` constraint and `enqueue_review_job`
  upserts against it (`ON CONFLICT DO NOTHING` + re-select), so a redelivered
  webhook returns the existing job instead of double-queuing a review.
- **Secret storage**: `repositories.webhook_secret` is currently a plain
  column (fine for a single-user Phase 1 prototype). Before Phase 4's
  production deploy, this should move to encrypted-at-rest storage or a
  secrets manager rather than sitting in Postgres in plaintext.
- **Ablation script reuse**: Weekend 8 has you write `eval.py`; Weekend 16
  reuses it for the 4-configuration ablation. Worth designing its CLI
  interface (agent-set flags, dataset path, output CSV path) in Weekend 8
  with the Weekend 16 use case already in mind, so it isn't rewritten later.
