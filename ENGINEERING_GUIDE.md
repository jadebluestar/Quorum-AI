# Engineering guide

This is written for **you**: you know basic Python (variables, functions,
`if`/`for`, lists and dicts, classes) but you didn't write this codebase and
haven't used most of the tools it's built from. The goal of this document is
that you can read any file in this project and understand *why* it's written
the way it is — not just *what* it does.

Other docs, for later: [ARCHITECTURE.md](ARCHITECTURE.md) has the
week-by-week design reasoning; [CONTRIBUTING.md](CONTRIBUTING.md) is the
contribution workflow; [LOCAL_SETUP.md](LOCAL_SETUP.md) gets you running
against a real GitHub repo; [TASKS.md](TASKS.md) is the build log with real
measured results. This guide sits underneath all of them — read this first.

## Table of contents

- [Part 0 — Concepts you need before any of this makes sense](#part-0--concepts-you-need-before-any-of-this-makes-sense)
- [Part 1 — The one-paragraph mental model](#part-1--the-one-paragraph-mental-model)
- [Part 2 — A single pull request's full journey](#part-2--a-single-pull-requests-full-journey)
- [Part 3 — Directory map](#part-3--directory-map)
- [Part 4 — The data model, explained like a spreadsheet](#part-4--the-data-model-explained-like-a-spreadsheet)
- [Part 5 — Anatomy of an agent, in full](#part-5--anatomy-of-an-agent-in-full)
- [Part 6 — Orchestrator internals, as a flowchart](#part-6--orchestrator-internals-as-a-flowchart)
- [Part 7 — Conflicts, duplicates, and ranking — the math explained simply](#part-7--conflicts-duplicates-and-ranking--the-math-explained-simply)
- [Part 8 — The learning loop, explained](#part-8--the-learning-loop-explained)
- [Part 9 — Backend API surface](#part-9--backend-api-surface)
- [Part 10 — Frontend, explained for a Python person](#part-10--frontend-explained-for-a-python-person)
- [Part 11 — Cookbook: common changes](#part-11--cookbook-common-changes)
- [Part 12 — Testing](#part-12--testing)
- [Part 13 — Operating it day to day](#part-13--operating-it-day-to-day)
- [Part 14 — Gotchas we actually hit building this](#part-14--gotchas-we-actually-hit-building-this)

---

## Part 0 — Concepts you need before any of this makes sense

Every one of these shows up constantly in the code. Skim it once, then use
it as a reference to come back to whenever a later section uses a term you
don't recognize.

### "Backend" and "frontend"

Two separate programs that talk to each other over HTTP, like two people
talking on the phone:

- **Backend** (`backend/`, Python): no screen, no buttons. It's a program
  that answers requests — "give me the list of repos," "here's a GitHub
  webhook, go review this PR." It owns the database.
- **Frontend** (`frontend/`, TypeScript + React): the thing that actually
  draws pixels in your browser. It has *no* direct access to the database —
  every piece of data it shows was fetched from the backend over HTTP.

They're separate processes, potentially on separate machines, that only
know about each other through the API calls in Part 9.

### HTTP requests, REST APIs, and JSON

Every time the frontend needs data, it sends an **HTTP request** — a small
text message with a method (`GET` to read, `POST` to create, `PUT` to
update), a path (`/api/repositories`), and optionally a body — to the
backend, and gets an **HTTP response** back (a status code like `200` for
"ok" or `404` for "not found", plus a body).

The body is almost always **JSON** — text that looks like Python dicts/lists:

```json
{"full_name": "jadebluestar/Sole", "is_active": true, "recent_review_counts": [0, 1, 2]}
```

A **REST API** is just a convention for organizing these requests: each
"thing" (a repository, a review) has a URL, and you use different HTTP
methods on that URL to read/create/update it. `app/routers/api.py`'s table
in [Part 9](#part-9--backend-api-surface) is this project's whole REST API.

### Webhooks

A **webhook** is GitHub *calling your backend*, instead of the usual
direction (you calling GitHub's API). You tell GitHub "whenever a PR opens
on this repo, POST the details to `https://my-server.com/webhook/github`,"
and GitHub does exactly that, in real time, no polling required. See
`app/routers/webhook.py` in Part 2.

### Type hints

Basic Python doesn't require you to say what type a variable is. This
codebase uses **type hints** everywhere — they don't change how the code
runs, they're documentation the editor and tools can check:

```python
def add(a: int, b: int) -> int:
    return a + b
```

`a: int` means "a is meant to be an int"; `-> int` means "this function
returns an int." `str | None` means "a string, or `None`." You'll see this
on almost every function signature in the backend.

### Dataclasses

A **dataclass** is a class whose entire job is to hold a few named values —
Python auto-generates the boring `__init__` for you:

```python
from dataclasses import dataclass

@dataclass
class Point:
    x: int
    y: int

p = Point(x=1, y=2)
print(p.x)  # 1
```

`app/agents/base.py`'s `FindingsObject` (Part 5) is a dataclass — a plain
bag of fields (`title`, `severity`, `line_start`, ...) that every agent
returns, with no behavior of its own.

### Abstract base classes

`class BaseAgent(ABC)` in `app/agents/base.py` is Python's way of saying
"every subclass of this *must* implement `analyze()`, or it won't even be
allowed to exist." It's a contract, not real behavior — `BaseAgent` itself
never runs; only its subclasses (`BugAgentV0`, `SecurityAgentV0`, ...) do.
This is why every agent file has an identical shape (Part 5) — the abstract
class enforces it.

### `async`/`await`

Regular Python code runs one line at a time and *blocks* — while you're
waiting for a network response, your whole program does nothing else.
`async def` marks a function as one that can *pause* while it's waiting on
something slow (an HTTP call to GitHub, an HTTP call to an LLM) and let
other work happen during that wait, instead of freezing everything:

```python
async def fetch_thing():
    response = await http_client.get("https://example.com")  # pauses here
    return response.json()
```

`await` is where the pause happens. You can only `await` inside a function
marked `async def`. This matters here because a single PR review makes
*many* slow network calls (5 agents × however many LLM calls each), and
without `async`, they'd all happen strictly one-after-another instead of
overlapping.

### Task queues (Celery + Redis)

If the backend tried to do the *entire* review (5 agents, possibly a
debate, posting to GitHub — tens of seconds) inside the same HTTP request
that received GitHub's webhook, GitHub would time out waiting for a
response. So instead:

1. The webhook handler does the fast part (fetch the diff, save a "queued"
   row) and immediately replies "ok, got it" to GitHub.
2. The *slow* part (running all 5 agents, etc.) is handed off to a
   **task queue**: a message ("please run this function, here are its
   arguments") is dropped into **Redis** (a simple, very fast in-memory
   database used here purely as a message mailbox), and a separate,
   always-running process called the **Celery worker** picks it up
   whenever it's free and actually runs it.

This is why `docker compose ps` (Part 13) shows separate `api`, `worker`,
and `beat` containers — `api` answers HTTP requests fast, `worker` does the
slow review work in the background, and `beat` (below) is a scheduler.
`app/core/celery_app.py` wires this up; `@celery_app.task(...)` in
`app/agents/tasks.py` marks a function as one that can be queued instead of
called directly.

**Celery Beat** is a second process that does nothing but wake up on a
schedule (every 15 minutes, or once a night at 3am) and queue a task itself
— nobody has to trigger it. That's how the learning loop (Part 8) runs
without any webhook involved.

### Databases and ORMs

A **database** is a set of tables, like spreadsheets, where each **row** is
one record and each **column** is one field. Postgres is the specific
database engine used here.

An **ORM** (Object-Relational Mapper) — here, **SQLAlchemy** — lets you
write Python classes that represent tables, and Python objects that
represent rows, instead of writing raw SQL text everywhere:

```python
class Repository(Base):
    __tablename__ = "repositories"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String)

# instead of: SELECT * FROM repositories WHERE full_name = 'x'
repo = session.query(Repository).filter_by(full_name="x").first()
print(repo.full_name)  # just a normal attribute access
```

`app/models/models.py` is every one of this project's tables written this
way — one class per table (Part 4). `session.add(...)`, `session.commit()`,
`session.query(...)` are the SQLAlchemy vocabulary you'll see on nearly
every backend file that touches data.

### Docker and Docker Compose

A **container** is a lightweight, isolated mini-computer: it has its own
filesystem and its own running processes, but shares the host machine's
kernel, so it starts in about a second (unlike a full virtual machine).
**Docker** builds and runs these. **Docker Compose** (`docker-compose.yml`)
describes *several* containers that should run together as one system —
here: `postgres`, `redis`, `api`, `worker`, `beat`, `frontend` — and how
they're wired to talk to each other. `docker compose up -d` starts all of
them; `docker compose ps` lists what's running. See Part 13 for the day-to-
day commands.

### LangGraph ("the orchestrator")

Picture a flowchart: boxes are steps, arrows are "then do this next."
**LangGraph**'s `StateGraph` lets you write that flowchart in code — you
register **nodes** (each just a Python function) and **edges** (which node
runs after which), and it executes the flowchart for you, including running
several nodes *in parallel* when the flowchart says they don't depend on
each other. `app/orchestrator/graph.py` (Part 6) is one such flowchart: 5
agent nodes run in parallel, then feed into conflict detection, which
conditionally feeds into conflict resolution, which always feeds into
synthesis.

### Embeddings and cosine similarity

An **embedding** turns a piece of text into a list of numbers (a vector)
such that texts with *similar meaning* end up as *nearby* vectors — even if
they don't share any of the same words. **Cosine similarity** is the
specific formula used to measure "how close are these two vectors," giving
back a number from -1 (opposite meaning) to 1 (identical meaning). You
never need the actual math here — just the intuition:

```
embed("SQL injection vulnerability")   → some list of 384 numbers
embed("unsanitized user input in query") → a nearby list of 384 numbers
cosine_similarity(...) → close to 1 (these mean almost the same thing)

embed("SQL injection vulnerability") vs embed("this loop is O(n²)")
cosine_similarity(...) → close to 0 (unrelated meanings)
```

This project uses embeddings twice, for opposite purposes — see Part 7.

### EMA (exponential moving average)

A way to track a "recent average" that adapts over time without needing to
remember every past data point — each new observation nudges the running
value a little, weighted by a constant `alpha` between 0 and 1:

```python
new_value = alpha * latest_observation + (1 - alpha) * old_value
```

A higher `alpha` reacts faster to recent changes; a lower one is more
stable/slow-moving. Used in Part 8's learning loop so one unusually good or
bad night can't swing a repo's preferences on its own.

### JWT and OAuth login

**OAuth** is the "Log in with GitHub" flow: your app never sees the user's
GitHub password — instead, GitHub itself asks the user "do you want to let
Quorum AI see your identity?", and if they say yes, redirects back with a
temporary code your backend exchanges for the user's identity.

A **JWT** (JSON Web Token) is what your *own* backend then hands back to
the browser: a signed piece of text proving "this browser belongs to user
X," which the browser stores (in `localStorage`) and re-sends on every
future request, so the backend doesn't need the user to log in again on
every click. See `app/core/auth.py` and `frontend/src/lib/useAuth.tsx`.

### React, JSX, components, props, state, and hooks

This is the frontend's whole vocabulary — if you know basic Python
functions, this maps over fairly directly:

- A **component** is a function that returns a description of some UI. It's
  written in **JSX** — HTML-looking syntax mixed directly into
  JavaScript/TypeScript:

  ```tsx
  function Greeting(props: { name: string }) {
    return <p>Hello, {props.name}!</p>;
  }
  ```

  Think of a component as a Python function that returns a chunk of HTML
  instead of a string or number, and `<Greeting name="Sam" />` as calling
  that function.
- **Props** are just that function's arguments (`{name: string}` above) —
  passed in by whatever component renders this one.
- **State** is a value a component remembers *between* renders, declared
  with the `useState` **hook**:

  ```tsx
  const [count, setCount] = useState(0);
  // count is the current value; setCount(newValue) updates it and
  // re-runs this component function so the UI reflects the new value
  ```
- **Hooks** are functions starting with `use` that plug a component into
  React's machinery — `useState` (remember a value), `useEffect` (run code
  when something changes), and this project's most common one,
  `useQuery`/`useMutation` from **TanStack Query** (fetch data from the
  backend and automatically track loading/error/success state for you).

`frontend/src/pages/Preferences.tsx` is walked through fully as a worked
example in [Part 10](#part-10--frontend-explained-for-a-python-person).

### TypeScript types

TypeScript is JavaScript with type hints that the compiler actually
*enforces* (unlike Python's, which tools can check but the language itself
ignores at runtime). `frontend/src/types.ts` defines the shape of every
JSON object the backend sends — e.g.:

```typescript
type Finding = {
  id: string;
  severity: "low" | "medium" | "high" | "critical";
  title: string;
  // ...
};
```

`"low" | "medium" | "high" | "critical"` is a **union type** — this field
can only ever be one of those four exact strings, and the compiler will
flag it if you typo one anywhere.

---

## Part 1 — The one-paragraph mental model

Quorum AI is two mostly-independent systems sharing one Postgres database:

1. **The review pipeline** (webhook-triggered, backend-only): GitHub sends
   a PR event → 5 specialist agents analyze it in parallel → conflicts
   between agents get debated and resolved → results get deduped, ranked,
   and posted back to GitHub as one review.
2. **The dashboard** (browser-triggered): a React app that reads that same
   data back out through a REST API, plus two things you can *write*
   through it — per-repo preferences, and which repos are registered.

A third piece, the **learning loop**, runs on a schedule (not triggered by
either of the above): it polls GitHub for reactions on posted findings, and
once a night, nudges each repo's preferences based on what actually got
accepted or rejected.

## Part 2 — A single pull request's full journey

This is the most important section — everything else in this guide is a
deeper dive into one piece of this story. Follow it top to bottom with the
real files open if you can.

### Step 1 — GitHub calls your webhook

```python
# app/routers/webhook.py
@router.post("/webhook/github")
async def github_webhook(request: Request, x_hub_signature_256=Header(None), ...):
    raw_body = await request.body()
    if not verify_github_signature(raw_body, x_hub_signature_256, settings.github_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    payload = await request.json()
    ...
```

GitHub sends a `POST` request with the PR's data as JSON, plus a header
(`X-Hub-Signature-256`) that's a cryptographic signature proving the
request really came from GitHub and wasn't forged. `verify_github_signature`
recomputes that signature using a shared secret only you and GitHub know
(`settings.github_webhook_secret`) and rejects the request (`401`) if it
doesn't match. This is why a webhook needs a *secret* configured on both
sides — it's not just an address, it's a lock.

```python
_INGESTABLE_ACTIONS = {"opened", "synchronize", "reopened"}

def _is_ingestable_pull_request_event(event, payload) -> bool:
    repository = payload.get("repository") or {}
    return (
        event == "pull_request"
        and payload.get("action") in _INGESTABLE_ACTIONS
        and payload.get("pull_request") is not None
        and repository.get("id") is not None
    )
```

GitHub sends webhooks for *lots* of event types (comments, stars, pushes to
other branches...) — this function is a filter: only "a PR was opened, or
new commits were pushed to an existing PR (`synchronize`), or a closed PR
was reopened" gets past it. Everything else still gets a `200 OK` reply
(so GitHub doesn't think delivery failed and keep retrying), it's just
ignored.

### Step 2 — Ingestion: turning a PR into something the agents can read

```python
# app/services/ingestion.py
async def ingest_pull_request(github, session, *, owner, repo, github_repo_id, webhook_secret, pr_number):
    pr = await github.get_pr(owner, repo, pr_number)
    files = await github.get_pr_files(owner, repo, pr_number)
    raw_diff = await github.get_pr_diff(owner, repo, pr_number)
    head_sha = pr["head"]["sha"]

    chunks = chunk_diff(raw_diff)
    contexts = []
    for chunk in chunks:
        file_meta = next((f for f in files if f["filename"] == chunk.file_path), None)
        if file_meta is None or file_meta.get("status") == "removed" or not chunk.changed_lines:
            continue
        source = await github.get_file_content(owner, repo, chunk.file_path, head_sha)
        line_range = (min(chunk.changed_lines), max(chunk.changed_lines))
        fragments = extract_functions(source, chunk.file_path, [line_range])
        context = assemble_context(chunk, source, fragments)
        contexts.append(context)
    ...
```

Three HTTP calls to GitHub's API fetch: the PR's metadata, the list of
changed files, and the raw unified diff text (the `+`/`-` lines you'd see
on GitHub's "Files changed" tab). Then, for every changed **chunk** of the
diff (`chunk_diff` splits the diff by file and by contiguous block of
changed lines):

- Skip it if the file was deleted, or nothing was actually changed there.
- Fetch that file's *full* current content (`get_file_content`) — an agent
  reasoning about "is this variable used safely" needs to see the whole
  function, not just the 3 lines that changed.
- `extract_functions` parses that file's source with Python's `ast` module
  (Abstract Syntax Tree — Python's own internal representation of "what
  function/class is this code part of") to find which named function(s)
  the changed lines fall inside.
- `assemble_context` packages all of this into one plain dict — `file_path`,
  the diff text (`patch_text`), which exact lines changed, ±20 lines of
  surrounding code for context, and which function(s) it's inside
  (`ast_annotations`). **This dict is the one and only input every agent's
  `analyze()` ever receives** — see Part 5.

```python
    repository = upsert_repository(session, github_repo_id=..., owner=..., name=repo, full_name=..., webhook_secret=...)
    review_job = enqueue_review_job(session, repository_id=repository.id, pr_number=pr_number, ...)
    return review_job, contexts, raw_diff
```

`upsert_repository` inserts a `repositories` row, or updates the existing
one if this repo's already known (an "upsert" = insert-or-update in one
atomic database statement, via Postgres's `ON CONFLICT DO UPDATE`).
`enqueue_review_job` inserts a `review_jobs` row with `status="queued"` — or,
if GitHub redelivered a webhook you'd already queued (GitHub does this
sometimes; it isn't a bug), returns the *existing* row instead of creating
a duplicate, using a database uniqueness constraint on
`(repository_id, head_sha)` rather than an application-level check (safer
against two webhook deliveries racing each other).

### Step 3 — Handing the slow work to Celery

Back in `webhook.py`, once ingestion returns:

```python
    queue_priority = classify_queue_priority(raw_diff)
    review_job.queue_priority = queue_priority
    session.commit()
    if contexts:
        run_review_pipeline.apply_async(args=[str(review_job.id), contexts, raw_diff], queue=queue_priority)

    return {"status": "received", "event": x_github_event}
```

`classify_queue_priority` looks at the diff's size and picks `"high"` or
`"normal"` — a one-line typo fix shouldn't sit behind someone else's
2,000-line refactor in the same queue. `run_review_pipeline.apply_async(...)`
is the actual "drop a message in Redis" call from Part 0's task-queue
explainer — this function returns *immediately*; the review itself hasn't
run yet. The webhook handler replies to GitHub right here, well under
GitHub's timeout, regardless of how long the review eventually takes.

### Step 4 — The Celery worker picks it up

```python
# app/agents/tasks.py
@celery_app.task(name="app.agents.run_review_pipeline")
def run_review_pipeline(review_job_id, contexts, raw_diff):
    asyncio.run(_run_review_pipeline(review_job_id, contexts, raw_diff))
```

Celery tasks themselves are ordinary (non-async) functions — this one's
only job is `asyncio.run(...)`, which is how you call into `async` code
(Part 0) from regular, non-async code. Everything real happens in
`_run_review_pipeline`:

```python
async def _run_review_pipeline(review_job_id, contexts, raw_diff):
    session = SessionLocal()
    github = GithubClient()
    try:
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        repository = session.get(Repository, review_job.repository_id)
        review_job.status = "running"
        session.commit()
```

Opens its own database session and GitHub client (this runs in a
completely separate process from the one that received the webhook —
nothing can be shared in memory), loads the queued job, and marks it
`"running"` so the dashboard can show that immediately.

```python
        known_test_names = frozenset(collect_test_functions_across_contexts(contexts, is_test_file))
        preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
        category_weights = preferences.category_weights if preferences else DEFAULT_CATEGORY_WEIGHTS
        severity_thresholds = preferences.severity_thresholds if preferences else None

        orchestrator_result = await Orchestrator().run(
            contexts, known_test_names=known_test_names,
            category_weights=category_weights, severity_thresholds=severity_thresholds,
        )
```

Two bits of setup before the real analysis starts: `known_test_names`
scans *all* of this PR's changed chunks up front for existing test function
names (needed by the Test Coverage agent — it needs to see the *whole* PR
to know "is there a test for this elsewhere in the same PR," not just the
one chunk it's currently looking at), and this repo's saved preferences
(Part 8) are loaded so Synthesis can rank/filter accordingly — brand-new
repos with no preferences row yet just get the defaults.

Then the single most important line in the whole pipeline:
`Orchestrator().run(...)` — this is where all 5 agents, conflict detection,
conflict resolution, and synthesis actually happen. Fully explained in
[Part 6](#part-6--orchestrator-internals-as-a-flowchart). What comes back
(`orchestrator_result`) is a dict with keys `findings`, `conflicts`,
`resolved_conflicts`, `synthesis_result`, plus timing info.

```python
        finding_rows = [
            Finding(review_job_id=review_job.id, agent_name=f.agent_name, category=f.category, ...,
                    embedding=embed_text(f"{f.title}. {f.description}"))
            for f in orchestrator_result["findings"]
        ]
        session.add_all(finding_rows)
        session.flush()
```

Every `FindingsObject` the agents produced (a plain in-memory dataclass, no
database involved yet) gets converted into a `Finding` **database row** and
saved. `session.flush()` (not `commit()` yet) sends these `INSERT`s to
Postgres and gets back real database IDs *without* ending the transaction —
needed because the very next block needs those IDs.

```python
        for resolved in orchestrator_result["resolved_conflicts"]:
            finding_a_row = finding_rows[resolved.finding_a_index]
            finding_b_row = finding_rows[resolved.finding_b_index]
            verdict = resolved.verdict
            if verdict.escalate_to_human:
                finding_a_row.status = "escalated"
                finding_b_row.status = "escalated"
            elif verdict.winning_agent:
                losing_row = finding_b_row if verdict.winning_agent == finding_a_row.agent_name else finding_a_row
                losing_row.status = "superseded"
            session.add(ConflictVerdict(review_job_id=review_job.id, finding_a_id=finding_a_row.id, ...))
```

For every conflict that got debated (Part 7), the loser's `Finding.status`
becomes `"superseded"` (so it won't be posted, but stays in the database
for audit/history), or — if the judge wasn't confident enough to pick a
winner — both sides become `"escalated"` instead (posted to GitHub anyway,
flagged as unresolved, for a human to decide). A `ConflictVerdict` row is
saved either way, recording the whole 3-turn debate transcript.

```python
        for group in orchestrator_result["synthesis_result"].duplicate_groups:
            for duplicate_index in group.duplicate_indices:
                finding_rows[duplicate_index].status = "merged"

        findings_to_post = [finding_rows[i] for i in orchestrator_result["synthesis_result"].posting_order]
        if findings_to_post:
            await post_review(github, owner=repository.owner, repo=repository.name,
                               pr_number=review_job.pr_number, commit_sha=review_job.head_sha,
                               raw_diff=raw_diff, findings=findings_to_post)

        review_job.status = "completed"
        review_job.completed_at = datetime.now(timezone.utc)
        session.commit()
```

Duplicate losers (two agents independently reporting the same real issue)
get marked `"merged"` the same way. `synthesis_result.posting_order` is
already the final answer to "what should actually go to GitHub, in what
order" (deduped, conflict-losers excluded, ranked, severity-filtered — Part
7 covers exactly how) — `post_review` (below) takes that list and does the
actual GitHub API call. Finally the job is marked `"completed"`.

```python
    except Exception as exc:
        session.rollback()
        review_job = session.get(ReviewJob, uuid.UUID(review_job_id))
        review_job.status = "failed"
        review_job.error_message = str(exc)[:2000]
        session.commit()
    finally:
        session.close()
        await github.aclose()
```

If *anything* in that whole block raised an exception that wasn't already
caught closer to its source (agents/conflict-resolution failures are
already caught per-item inside the Orchestrator — Part 6 — so this is a
last-resort catch-all), the job is marked `"failed"` with the error message
saved, instead of leaving it stuck on `"running"` forever.

### Step 5 — Posting the review to GitHub

```python
# app/services/github_poster.py
async def post_review(github, *, owner, repo, pr_number, commit_sha, raw_diff, findings):
    positions_by_file = compute_diff_positions(raw_diff)
    comments, included = build_review_comments(findings, positions_by_file)
    if not comments:
        return None
    response = await github.create_review(owner, repo, pr_number, commit_id=commit_sha,
                                           body=build_summary_body(included), event="COMMENT", comments=comments)
    await _link_comment_ids(github, ..., review_response=response, included=included, comments=comments)
    return response
```

GitHub's review API doesn't let you say "put a comment on line 42 of
`foo.py`" directly — it wants a **diff position** (an offset counted from
the top of that file's diff hunk), so `compute_diff_positions` translates
real line numbers back into that format. `build_review_comments` (below)
turns each `Finding` into GitHub's comment JSON shape, `build_summary_body`
builds the Markdown table you see at the top of the review (count per
category, highest severity), and `create_review` is the actual HTTP `POST`
to GitHub that creates one review with all these comments attached at once
(rather than one API call per comment).

```python
MAX_FINDINGS_PER_REVIEW = 20

def build_review_comments(findings, positions_by_file):
    comments, included = [], []
    for finding in findings[:MAX_FINDINGS_PER_REVIEW]:
        file_positions = positions_by_file.get(finding.file_path, {})
        position = file_positions.get(finding.line_end) or file_positions.get(finding.line_start)
        if position is None:
            continue
        body_parts = [f"**[{finding.category}] {finding.title}**", finding.description]
        if finding.cvss_score is not None:
            body_parts.append(f"**CVSS:** {finding.cvss_score}...")
        if finding.suggested_diff:
            body_parts.append(f"```suggestion\n{finding.suggested_diff}\n```")
        comments.append({"path": finding.file_path, "position": position, "body": "\n\n".join(body_parts)})
        included.append(finding)
    return comments, included
```

Caps the post at 20 findings (`findings` arrives here already sorted
best-first by Synthesis, so this is "the best 20," never an arbitrary
slice). A finding whose line isn't actually part of the diff (it can happen
— a finding about ±20 lines of *surrounding* context, not the changed lines
themselves) has no computed diff position and is silently dropped rather
than crashing the whole post. The `` ```suggestion ``` `` block is GitHub's
own special Markdown syntax that renders as a one-click "Apply suggestion"
button on the PR.

```python
async def _link_comment_ids(github, *, owner, repo, pr_number, review_response, included, comments):
    review_id = review_response.get("id")
    all_comments = await github.list_review_comments(owner, repo, pr_number)
    body_to_comment_id = {c["body"]: c["id"] for c in all_comments if c.get("pull_request_review_id") == review_id}
    for finding, comment in zip(included, comments):
        comment_id = body_to_comment_id.get(comment["body"])
        if comment_id is not None:
            finding.github_comment_id = comment_id
```

GitHub's "create a review" response doesn't tell you each individual
comment's own ID (it batches them all under one review). But the *next*
day's signal collector (Part 8) needs to know "which exact GitHub comment
ID do I check for a 👍 reaction?" — so this re-fetches the PR's comment
list right after posting and matches each one back to its `Finding` by
exact body text (unique per finding within one review), saving the result
onto `finding.github_comment_id`.

That's the whole loop, start to finish. Everything below is a deeper dive
into one piece of this story.

## Part 3 — Directory map

### Backend (`backend/app/`)

| Path | What's in it |
|---|---|
| `agents/` | The 5 specialist agents, the Conflict Resolver, the Learning Agent, and the Celery tasks that run them. `base.py` has the shared `FindingsObject` dataclass and `BaseAgent` interface every agent implements. `prompts.py` has every LLM system/user prompt in one place. |
| `orchestrator/` | The LangGraph `StateGraph` (`graph.py`) that runs the 5 agents in parallel and fans them into conflict detection → resolution → synthesis. `state.py` defines the shared state dict threaded through every node. |
| `services/` | Everything that isn't an agent or a route: static-tool wrappers (one file per tool — `bandit_runner.py`, `semgrep_runner.py`, `pylint_runner.py`, `radon_runner.py`, `jscpd_runner.py`, `pytest_collector.py`), the diff/AST/context pipeline (`diff_chunker.py`, `ast_extractor.py`, `context_assembler.py`), conflict detection (`conflict_detection.py`), synthesis/ranking (`synthesis.py`), the learning loop (`signal_collector.py`), the dashboard's read queries (`dashboard.py`), preference read/write (`preferences.py`), and repo registration (`repo_registration.py`). |
| `core/` | Config (`config.py`, a single `Settings` pydantic-settings class — every env var lives here), the DB engine, the GitHub/LLM/NVD HTTP clients, embeddings (MiniLM wrapper), JWT auth, structured logging setup, Celery app setup. |
| `models/` | SQLAlchemy models (`models.py`) mirroring `scripts/init.sql`'s 6 tables 1:1, plus `db.py` (engine/session). |
| `routers/` | Thin FastAPI routers — `webhook.py` (GitHub deliveries), `auth.py` (OAuth login), `api.py` (the dashboard's REST API), `metrics.py` (`/metrics` Prometheus endpoint). Routers call into `services/`; they don't contain real logic themselves. |

### Frontend (`frontend/src/`)

| Path | What's in it |
|---|---|
| `pages/` | One file per screen: `RepositoryOverview`, `PRReviewDetail`, `Analytics`, `Preferences`, plus `Login`/`LoginCallback`. Each fetches its own data via a `useQuery` call to `lib/api.ts`. |
| `components/` | Shared UI: chart wrappers (`*Chart.tsx`, all Recharts), chips (`SeverityChip`, `CategoryBadge`, `AcceptanceBadge`), the finding/conflict UI (`FindingCard`, `ConflictBanner`, `DebateModal`, `VerdictBanner`, `ConflictTable`), navigation (`Layout`, `RepoTabs`, `RequireAuth`), and `AddRepositoryModal`. |
| `lib/` | `api.ts` (fetch wrapper — attaches the JWT, throws `UnauthorizedError` on 401), `useAuth.tsx` (auth context + login/logout), `diffLineMap.ts` (maps a finding's line range onto Monaco decoration rows). |
| `types.ts` | Every TypeScript type mirroring the backend's JSON response shapes — kept in sync by hand, not generated. |

## Part 4 — The data model, explained like a spreadsheet

Think of each table below as one spreadsheet tab. `backend/app/models/models.py`
is the Python class for each; `scripts/init.sql` is the raw SQL that
actually creates them in Postgres — the two must always describe the same
columns.

| Table | One row per... | Written by | Read by |
|---|---|---|---|
| `repositories` | a connected GitHub repo | `ingestion.upsert_repository()`, `repo_registration.register_repository()` | everything |
| `review_jobs` | one PR review run | `ingestion.enqueue_review_job()`, updated by `tasks.py` | `dashboard.py`, `metrics.py` |
| `findings` | one thing an agent flagged | `tasks.py` (after the orchestrator runs) | `dashboard.py`, `github_poster.py`, `signal_collector.py` |
| `conflict_verdicts` | one resolved conflict (the 3-turn debate's outcome) | `tasks.py` | `dashboard.py` |
| `review_signals` | one 👍/👎/dismissal/applied-suggestion event | `signal_collector.py` | `learning_agent.py`, `dashboard.py` |
| `repository_preferences` | one repo's category weights + severity floors | `learning_agent.py` (nightly), `preferences.py` (manual edit via dashboard) | `orchestrator/graph.py`'s synthesis node |

A few columns worth knowing by name, straight from `models.py`:

- **`Finding.embedding`** — a `Vector(384)` column (via the `pgvector`
  Postgres extension): the same 384-number embedding from Part 0's
  cosine-similarity explainer, saved alongside the finding so it doesn't
  need to be recomputed later.
- **`Finding.github_comment_id`** — set after posting (Part 2, Step 5), so
  the signal collector (Part 8) knows exactly which GitHub comment to poll
  for reactions.
- **`ReviewSignal`'s primary key is `(id, time)`, not just `id`** — this
  table is a **TimescaleDB hypertable** (a Postgres extension for
  time-series data, which partitions rows internally by time for fast
  range queries); Timescale requires the time column to be part of every
  uniqueness constraint including the primary key.

**`findings.status` is the single field worth understanding deeply**, since
it drives what a developer actually sees:

| Status | Meaning | Set by |
|---|---|---|
| `active` | Posted, still a real current issue | default value |
| `merged` | A duplicate — another finding for the same issue survived instead | Synthesis's dedup (Part 7) |
| `superseded` | Lost a resolved conflict to another agent's finding | Conflict resolution (Part 2/7) |
| `escalated` | Both sides of a conflict, when the judge wasn't confident enough to pick a winner | Conflict resolution |

Only `active` findings are what a developer should think of as "current
issues." But `dashboard.py`'s `get_review_detail()` (Part 2's Step 5 sibling
on the read side) deliberately returns **every** status, not just `active`
— because a conflict's own two participants are, by construction, never
*both* `active` (one becomes `superseded`, or both become `escalated`), so
filtering to `active` there would make the frontend's conflict banner
unable to find both sides of the conflict it's trying to display. This bit
us for real once — see Part 14 and ARCHITECTURE.md §5p.

## Part 5 — Anatomy of an agent, in full

Every agent lives in `app/agents/*_agent.py` and follows the exact same
shape, enforced by `base.py`'s abstract class (Part 0). We'll use
`bug_agent.py` as the complete worked example — every other agent
(`security_agent.py`, `performance_agent.py`, `quality_agent.py`,
`test_coverage_agent.py`) differs only in which static tool it wraps and
which prompt it uses.

### The shared shapes (`app/agents/base.py`)

```python
@dataclass
class FindingsObject:
    agent_name: str        # "bug" | "security" | "performance" | "quality" | "test_coverage"
    category: str          # BUG | SECURITY | PERFORMANCE | QUALITY | TEST
    severity: str           # low | medium | high | critical
    confidence: float       # 0..1 — how sure the agent is
    file_path: str
    line_start: int
    line_end: int
    title: str
    description: str
    cvss_score: float | None = None       # security findings: a 0-10 severity score
    cwe_id: str | None = None             # security findings: which CWE category (e.g. CWE-89 = SQL injection)
    impact_score: float | None = None     # perf/quality/test findings' equivalent of cvss_score
    complexity_score: float | None = None
    suggested_diff: str | None = None     # an optional one-click fix, shown as GitHub's "Apply suggestion"
    reasoning: str | None = None          # the LLM's own explanation, shown to the developer
    embedding: list[float] | None = None
```

This is every agent's **output contract** — a plain dataclass (Part 0), no
database or network code involved. Every field an agent could possibly
produce lives here once, so conflict detection, synthesis, and the
database layer only ever need to understand one shape, regardless of which
agent produced it.

```python
class BaseAgent(ABC):
    agent_name: str
    category: str

    @abstractmethod
    async def analyze(self, context: dict) -> list[FindingsObject]:
        ...
```

The **input contract**: `context` is exactly the dict `assemble_context()`
built in Part 2's ingestion step — `file_path`, `patch_text`,
`changed_lines`, `surrounding_context`, `surrounding_context_start_line`,
`ast_annotations`. Every agent receives this same shape and returns a list
of `FindingsObject`s; what happens in between is entirely up to it.

```python
def llm_unavailable_finding(agent_name, category, context) -> FindingsObject:
    start_line = context.get("surrounding_context_start_line", 1)
    return FindingsObject(
        agent_name=agent_name, category=category, severity="low", confidence=0.1,
        file_path=context["file_path"], line_start=start_line, line_end=start_line,
        title="LLM analysis unavailable for this chunk",
        description="The LLM reasoning stage failed after retries...",
    )
```

A shared fallback: if the LLM call fails (network issue, rate limit, bad
API key) even after retries, every agent returns this low-confidence
placeholder instead of either crashing the whole review or silently
pretending nothing was wrong. Static-tool findings (Bandit/Semgrep/etc.,
which don't need an LLM at all) are unaffected either way.

### `BugAgentV0`, read top to bottom

```python
class BugAgentV0(BaseAgent):
    agent_name = "bug"
    category = "BUG"

    def __init__(self, llm_client: LLMClient | None = None):
        self.llm_client = llm_client
```

`llm_client` defaults to `None` and is only ever created lazily
(`self.llm_client or LLMClient()`, below) — this is **dependency
injection**: tests can construct `BugAgentV0(llm_client=some_fake_client)`
to avoid needing a real `OPENAI_API_KEY` or network access, while
production code just calls `BugAgentV0()` and lets it create a real one.

```python
    def _semgrep_results(self, context: dict) -> list[dict]:
        return run_semgrep(context["surrounding_context"], filename_hint=context["file_path"])

    def run_static_stage(self, context: dict) -> list[FindingsObject]:
        start_line = context.get("surrounding_context_start_line", 1)
        findings = []
        for result in self._semgrep_results(context):
            local_start = result["start"]["line"]
            local_end = result["end"]["line"]
            findings.append(FindingsObject(
                agent_name=self.agent_name, category=self.category,
                severity=_map_severity(result["extra"].get("severity", "WARNING")),
                confidence=0.6, file_path=context["file_path"],
                line_start=start_line + local_start - 1, line_end=start_line + local_end - 1,
                title=result["check_id"].rsplit(".", 1)[-1], description=result["extra"].get("message", ""),
            ))
        return findings
```

**Semgrep** is a real, deterministic static-analysis tool (`services/semgrep_runner.py`
just shells out to the `semgrep` command-line binary and parses its JSON
output) — no LLM, no network, no API key required, and it'll find the
exact same issues on the exact same code every single time. `run_static_stage`
runs it and converts each of its findings into our shared `FindingsObject`
shape. Note the line math: Semgrep only ever saw `context["surrounding_context"]`
(a small ±20-line window, numbered from 1), so `start_line + local_start - 1`
translates Semgrep's local line number back into the *real* line number in
the actual file.

```python
    async def analyze(self, context: dict) -> list[FindingsObject]:
        semgrep_results = self._semgrep_results(context)
        if not semgrep_results:
            return []
```

**The static-first filter, this project's main cost-control idea**: if the
deterministic tool found *nothing*, the code assumes there's nothing here
worth an LLM's (paid, slow) opinion either, and skips the LLM call
entirely. This is why running the whole test suite doesn't require a real
`OPENAI_API_KEY` for most cases — only chunks with a real static finding
ever reach the LLM.

```python
        cache_key = cache_key_for_chunk(self.agent_name, context["surrounding_context"])
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            response = cached_response
        else:
            self.llm_client = self.llm_client or LLMClient()
            user_prompt = build_bug_agent_user_prompt(context, semgrep_results)
            try:
                response = await self.llm_client.complete_json(BUG_AGENT_SYSTEM_PROMPT, user_prompt)
            except LLMError:
                return [llm_unavailable_finding(self.agent_name, self.category, context)]
            set_cached_response(cache_key, response)
```

Before spending money on an LLM call, check Redis (Part 0) for a cached
response keyed by an MD5 hash of the exact code chunk — if this exact code
was already analyzed (e.g. the same PR got webhook-redelivered, or two
branches share a commit), reuse the saved answer instead of calling the
LLM again. `LLMClient.complete_json` (below) is the actual network call;
if it raises `LLMError` even after its own internal retries, this falls
back to the shared placeholder from `base.py` rather than crashing.

```python
        findings = []
        for raw in response.get("findings", []):
            line_start = int(raw.get("line_start", 1))
            findings.append(FindingsObject(
                agent_name=self.agent_name, category=self.category,
                severity=raw.get("severity", "medium"), confidence=float(raw.get("confidence", 0.5)),
                file_path=context["file_path"],   # <- NOT raw.get("file_path", ...)!
                line_start=line_start, line_end=int(raw.get("line_end", line_start)),
                title=raw.get("title", "Untitled finding"), description=raw.get("description", ""),
                suggested_diff=raw.get("suggested_diff"), reasoning=raw.get("reasoning"),
            ))
        return findings
```

The LLM's raw JSON response (a dict, parsed straight out of the model's
text output — nothing guarantees its shape beyond "hopefully valid JSON")
gets converted into real `FindingsObject`s. Every field uses `raw.get(key,
default)` defensively, since an LLM's output isn't as reliable as real
code. **`file_path` is the one field intentionally never taken from the
LLM's own response** — it's hardcoded back to `context["file_path"]`, the
value *we* already know is correct, because a real LLM was once observed
echoing a slightly different path than it was given (see Part 14) — trust
your own data over the model's echo of it wherever you can.

### Adding a 6th agent

1. Write `app/agents/foo_agent.py` following the shape above.
2. Add its system/user prompt functions to `app/agents/prompts.py`.
3. Register it in `app/orchestrator/graph.py`'s `AGENT_NODE_FACTORIES` dict
   — this is the only wiring needed for it to run as a parallel graph node.
4. Add its category to `app/services/synthesis.py`'s `DEFAULT_CATEGORY_WEIGHTS`,
   `app/services/preferences.py`'s `CATEGORIES`, and the `Category` union in
   `frontend/src/types.ts` (+ a `--cat-foo` CSS variable in `index.css` and
   an entry in `CategoryBadge.tsx`'s color map) if you want the frontend to
   render it distinctly rather than fall back to an unstyled label.
5. Write `tests/test_foo_agent_static.py` and `tests/test_foo_agent_llm_stage.py`
   following any existing agent's test file as a template — a stub
   `LLMClient` for the LLM-stage tests, no stub needed for the static-only ones.

## Part 6 — Orchestrator internals, as a flowchart

Recall from Part 0: LangGraph's `StateGraph` is a flowchart in code — nodes
are functions, edges say what runs next. Here's the actual flowchart this
project builds:

```
        ┌──────────┐  ┌──────────┐  ┌─────────────┐  ┌─────────┐  ┌───────────────┐
 START ─┤ bug node │  │security  │  │performance   │  │ quality │  │ test_coverage │
        └────┬─────┘  └────┬─────┘  └──────┬───────┘  └────┬────┘  └───────┬───────┘
             │             │               │               │               │
             └─────────────┴───────┬───────┴───────────────┴───────────────┘
                                    ▼
                          conflict_detection
                                    │
                     found conflicts?  no  ──────────────┐
                            │yes                          │
                            ▼                             ▼
                   conflict_resolution               synthesis ──▶ END
                            │                             ▲
                            └─────────────────────────────┘
```

All 5 agent nodes run **in parallel** (they all start from `START`
simultaneously) and each **fan in** to `conflict_detection` — LangGraph
only runs `conflict_detection` once *all five* have finished. From there, a
**conditional edge** decides the next node at runtime rather than always
going the same way.

### `AgentState` — the shared dict every node reads and writes

```python
class AgentState(TypedDict):
    contexts: list[dict]
    known_test_names: frozenset[str]
    category_weights: dict[str, float]
    severity_thresholds: dict[str, str]
    findings: Annotated[list[FindingsObject], operator.add]
    conflicts: list[ConflictPair]
    per_agent_seconds: Annotated[dict[str, float], _merge_dicts]
    stage_seconds: Annotated[dict[str, float], _merge_dicts]
    resolved_conflicts: list[ResolvedConflict]
    synthesis_result: SynthesisResult | None
```

A `TypedDict` is just a regular Python dict with type hints attached to its
keys (Part 0) — LangGraph passes one instance of this around to every
node, and each node's return value gets merged into it. The interesting
part is `Annotated[..., operator.add]`: since all 5 agent nodes write to
`findings` *in parallel*, LangGraph needs to know *how* to combine 5
different partial lists into one — `operator.add` here just means "add
these lists together" (Python's `list + list` concatenation), so all 5
agents' findings end up in one combined list with nothing overwritten.
`_merge_dicts` (a plain `{**left, **right}`) does the same job for the
timing dicts, since each node only ever writes its own distinct key.

### Each node, in the order they run

```python
def _make_agent_node(agent_factory):
    async def node(state: AgentState) -> dict:
        agent = agent_factory(state)
        findings = []
        try:
            for context in state["contexts"]:
                for sub_context in split_context_by_function(context):
                    try:
                        findings.extend(await agent.analyze(sub_context))
                    except Exception:
                        logger.exception("agent raised during analyze(), skipping this chunk", ...)
        finally:
            if agent.llm_client is not None:
                await agent.llm_client.aclose()
        return {"findings": findings, "per_agent_seconds": {name: elapsed}}
    return node
```

Wraps one agent as a graph node: loop over every context chunk from
ingestion (splitting any oversized one further, so a single huge function
doesn't blow past the LLM's token limit), call `analyze()` on each, and
collect the results. **The inner `try`/`except` is deliberate and
important**: if one single chunk makes one single agent raise an
exception, only *that chunk* contributes zero findings — it does not take
down the whole node, and (because of how LangGraph propagates exceptions)
it would otherwise have failed the *entire* review job even though the
other 4 agents succeeded fine. This was a real hardening fix, not
theoretical — see ARCHITECTURE.md §5.

```python
async def _conflict_detection_node(state: AgentState) -> dict:
    conflicts = detect_conflicts(state["findings"])
    return {"conflicts": conflicts, ...}
```

Runs once, over *every* agent's combined findings (this is why it's a
fan-in node, not another parallel one — conflict detection needs to
compare findings *across* agents, so it has to wait for all of them).
`detect_conflicts` is explained fully in Part 7.

```python
def _route_after_conflict_detection(state: AgentState) -> str:
    return "conflict_resolution" if state["conflicts"] else "synthesis"
```

The conditional edge: the 3-turn debate costs real LLM calls, so it's
skipped entirely — going straight to `synthesis` — on any PR where no
conflicts were even found.

```python
async def _conflict_resolution_node(state: AgentState) -> dict:
    resolver = ConflictResolver()
    resolved = []
    for pair in state["conflicts"]:
        finding_a = state["findings"][pair.finding_a_index]
        finding_b = state["findings"][pair.finding_b_index]
        try:
            verdict = await resolver.resolve(finding_a, finding_b)
        except Exception:
            continue
        resolved.append(ResolvedConflict(finding_a_index=..., finding_b_index=..., verdict=verdict))
    return {"resolved_conflicts": resolved, ...}
```

Only reached when conflicts exist. Same per-item isolation idea as the
agent nodes: one pair's debate failing doesn't lose every other pair's
resolution.

```python
def _losing_conflict_indices(state: AgentState) -> set[int]:
    losing_indices = set()
    for resolved in state["resolved_conflicts"]:
        if not resolved.verdict.winning_agent:
            continue
        finding_a = state["findings"][resolved.finding_a_index]
        losing_index = (resolved.finding_b_index if resolved.verdict.winning_agent == finding_a.agent_name
                         else resolved.finding_a_index)
        losing_indices.add(losing_index)
    return losing_indices
```

A small helper (not a graph node itself) that figures out, from the
resolved conflicts, which finding *indices* lost — used just below to tell
Synthesis "don't post these, even though they're not duplicates."

```python
async def _synthesis_node(state: AgentState) -> dict:
    result = synthesize(state["findings"], category_weights=state["category_weights"],
                         excluded_indices=_losing_conflict_indices(state),
                         severity_thresholds=state.get("severity_thresholds"))
    return {"synthesis_result": result, ...}
```

Always runs last (both branches of the conditional edge lead here) —
dedup, rank, filter, exclude conflict-losers. Fully explained in Part 7.

### `Orchestrator`, the class that ties it together

```python
def build_orchestrator_graph():
    graph = StateGraph(AgentState)
    for node_name, factory in AGENT_NODE_FACTORIES.items():
        graph.add_node(node_name, _make_agent_node(factory))
        graph.add_edge(START, node_name)
        graph.add_edge(node_name, "conflict_detection")
    graph.add_node("conflict_detection", _conflict_detection_node)
    graph.add_node("conflict_resolution", _conflict_resolution_node)
    graph.add_node("synthesis", _synthesis_node)
    graph.add_conditional_edges("conflict_detection", _route_after_conflict_detection,
                                 {"conflict_resolution": "conflict_resolution", "synthesis": "synthesis"})
    graph.add_edge("conflict_resolution", "synthesis")
    graph.add_edge("synthesis", END)
    return graph.compile()
```

This is literally the ASCII flowchart above, written as code — five
`add_edge(START, ...)` calls for the five parallel agent nodes, one
conditional edge for the branch, `.compile()` turns the whole description
into something runnable.

```python
class Orchestrator:
    def __init__(self):
        self._graph = build_orchestrator_graph()

    async def run(self, contexts, known_test_names=frozenset(), category_weights=None, severity_thresholds=None) -> AgentState:
        return await self._graph.ainvoke({
            "contexts": contexts, "known_test_names": known_test_names,
            "category_weights": category_weights or DEFAULT_CATEGORY_WEIGHTS,
            "severity_thresholds": severity_thresholds or {},
            "findings": [], "conflicts": [], "per_agent_seconds": {}, "stage_seconds": {},
            "resolved_conflicts": [], "synthesis_result": None,
        })
```

The only public surface `tasks.py` (Part 2) actually calls:
`Orchestrator().run(contexts, ...)`. `.ainvoke(...)` is LangGraph's "run
this whole graph, starting from this initial state dict, and give me back
the final state once it reaches `END`" call — everything above happens
inside that one `await`.

## Part 7 — Conflicts, duplicates, and ranking — the math explained simply

Conflict detection (`app/services/conflict_detection.py`) and duplicate
detection (`app/services/synthesis.py`) share the exact same two-stage
shape but use it for *opposite* purposes — worth understanding both
together.

### Stage 1 (both): are these two findings even near each other?

```python
def _ranges_overlap(a_start, a_end, b_start, b_end, tolerance) -> bool:
    return a_start - tolerance <= b_end and b_start - tolerance <= a_end
```

Two line ranges "overlap within `tolerance`" lines if, after padding both
ranges outward by `tolerance`, they'd intersect. Conflict detection uses a
generous ±5-line tolerance (`SPATIAL_LINE_TOLERANCE`); Synthesis's dedup
check uses a tighter ±2 (`DEDUP_LINE_TOLERANCE`) — "roughly the same area
of the file" vs. "essentially the exact same spot." Both also require the
same `file_path` — nothing on different files is ever compared.

This spatial check exists purely to avoid doing the (slower) embedding
comparison on every possible pair of findings in the PR — it narrows
"maybe hundreds of findings" down to "a handful of candidate pairs that are
actually near each other."

### Stage 2: are they saying the *same* thing, or *different* things?

```python
def detect_conflicts(findings, semantic_threshold=SEMANTIC_CONFLICT_THRESHOLD) -> list[ConflictPair]:
    spatial_pairs = find_spatial_overlaps(findings)
    conflicts = []
    for i, j in spatial_pairs:
        similarity = cosine_similarity(embed_text(_finding_text(findings[i])), embed_text(_finding_text(findings[j])))
        if similarity < semantic_threshold:   # LOW similarity
            conflicts.append(ConflictPair(finding_a_index=i, finding_b_index=j, similarity=similarity))
    return conflicts
```

For every spatially-close pair, embed each finding's `"{title}. {description}"`
text (Part 0's cosine-similarity explainer) and compare. **Low similarity
here (below 0.2) is the conflict signal** — two agents flagging the exact
same location but describing *semantically different* concerns (e.g. one
says "this SQL query is vulnerable to injection," the other says "this
function is slow due to a missing index") is a genuine disagreement worth
surfacing for a human (or the debate, below) to weigh in on. It does *not*
mean either finding is wrong.

```python
# synthesis.py
def find_duplicate_groups(findings, threshold=DEDUP_SIMILARITY_THRESHOLD) -> list[DuplicateGroup]:
    ...
    if cosine_similarity(embeddings[i], embeddings[j]) > threshold:   # HIGH similarity
        union(i, j)
    ...
```

Synthesis's dedup check is the mirror image: **high similarity (above
0.85) at the same tight location means it's the same underlying issue,
reported twice** — e.g. the Bug agent and the Security agent both
independently noticed the same SQL injection and described it in similar
words. This uses a **union-find** (a classic algorithm for grouping items
into connected clusters — `find`/`union` above — think of it as
"everything that's been linked, directly or transitively, ends up in the
same bucket") so that if A≈B and B≈C, all three end up in one duplicate
group even if A and C weren't compared directly. The single
highest-ranked finding in each group (by `rank_key`, below) survives as
`"primary"`; the rest become duplicates (marked `"merged"` back in Part 2).

### The 3-turn debate (`app/agents/conflict_resolver.py`)

```python
class ConflictResolver:
    async def resolve(self, finding_a, finding_b) -> ConflictVerdictResult:
        turn1 = await self.llm_client.complete_json(CONFLICT_DEFEND_SYSTEM_PROMPT, build_conflict_defend_prompt(finding_a, finding_b))
        turn2 = await self.llm_client.complete_json(CONFLICT_REBUT_SYSTEM_PROMPT, build_conflict_rebut_prompt(finding_a, finding_b, turn1))
        turn3 = await self.llm_client.complete_json(CONFLICT_JUDGE_SYSTEM_PROMPT, build_conflict_judge_prompt(finding_a, finding_b, turn1, turn2))
        ...
```

Three separate LLM calls, in sequence (each one needs the previous turn's
output as input, so this genuinely can't be parallelized): **Turn 1** asks
the model to argue *for* each finding's own position; **Turn 2** asks it to
rebut the *other* side's Turn-1 argument; **Turn 3** asks an impartial
"judge" call to weigh both arguments and produce a final verdict. Each turn
asks for *both* sides' statements in one JSON response, which is why this
is 3 calls per conflict, not 5+ (one per side per turn would be 6).

```python
        confidence = float(turn3.get("confidence", 0.0))
        escalate_to_human = confidence < ESCALATION_CONFIDENCE_THRESHOLD or bool(turn3.get("escalate_to_human", False))
        return ConflictVerdictResult(
            winning_agent=_normalize_winning_agent(turn3.get("winning_agent"), finding_a, finding_b),
            confidence=confidence, ..., debate_log=[turn1, turn2, turn3],
        )
```

`escalate_to_human` is `True` either if the judge itself asked for it, *or*
— enforced here in code, not left to the model's discretion — if its
confidence came back under 0.5, regardless of what it claims. `debate_log`
saves the full transcript of all three turns (shown in the frontend's
`DebateModal`). `_normalize_winning_agent` is explained fully in Part 14 —
it's a real bug that was found and fixed by running this against a real
GitHub PR.

### Ranking (`synthesis.py`'s `rank_key`)

```python
def rank_key(finding: FindingsObject) -> float:
    if finding.category in ("BUG", "SECURITY"):
        if finding.cvss_score is not None:
            return finding.cvss_score
        return _SEVERITY_CVSS_FALLBACK.get(finding.severity, 5.0) * finding.confidence
    if finding.impact_score is not None:
        return finding.impact_score
    return _SEVERITY_WEIGHT.get(finding.severity, 1.0) * finding.confidence
```

One number per finding, used to sort "what's most important" across all 5
categories even though they don't share a natural common scale. BUG/SECURITY
findings prefer a real CVSS score (an industry-standard 0-10 severity
scale) when the agent computed one; everything else falls back to "a
severity-derived number, scaled down by how confident the agent actually
is" — so a `"high"` severity finding the agent is only 30% sure about
doesn't automatically outrank a `"medium"` one it's 95% sure about.

```python
def rank_findings(findings, category_weights=None) -> list[int]:
    weights = category_weights or DEFAULT_CATEGORY_WEIGHTS
    indices = list(range(len(findings)))
    indices.sort(key=lambda i: rank_key(findings[i]) * weights.get(findings[i].category, 1.0), reverse=True)
    return indices
```

The actual sort: each finding's `rank_key` gets multiplied by that
category's **weight** — a repo-specific number from `repository_preferences`
(1.0 = normal, up to 2.0 = boosted, down to 0.0 = effectively hidden) that
either a user set directly in the Preferences screen, or the nightly
learning loop (Part 8) nudged based on real accept/reject history.

```python
def synthesize(findings, category_weights=None, excluded_indices=None, severity_thresholds=None) -> SynthesisResult:
    duplicate_groups = find_duplicate_groups(findings)
    excluded = set(excluded_indices or set())
    excluded.update(i for group in duplicate_groups for i in group.duplicate_indices)
    ranked = rank_findings(findings, category_weights)
    posting_order = [i for i in ranked if i not in excluded and _meets_severity_threshold(findings[i], severity_thresholds)]
    return SynthesisResult(duplicate_groups=duplicate_groups, posting_order=posting_order)
```

The whole pipeline in 4 lines: find duplicates → build the exclusion set
(duplicates *plus* whatever the Orchestrator already told us lost a
conflict) → rank everything → keep only what's not excluded and clears its
category's severity floor. `posting_order` — a list of indices, best
first — is the single value everything downstream (Part 2's Step 4 and 5)
actually acts on.

## Part 8 — The learning loop, explained

Two independent Celery Beat periodic tasks (`app/core/celery_app.py`'s
`beat_schedule`, Part 0) — neither triggered by the webhook, both running
on a plain time schedule instead.

### Every 15 minutes: collecting signals

`app/agents/signal_tasks.py` calls into `app/services/signal_collector.py`,
which polls GitHub for three kinds of feedback on already-posted findings:
👍/👎 **reactions** on individual comments, a whole-review **dismissal**,
and a heuristic check for whether **the suggested fix was actually
applied** (did the file's content at the new HEAD commit match what the
`suggested_diff` proposed?). Each of these becomes one `ReviewSignal` row —
`signal_type` is `"accept"` or `"reject"`, `reaction_source` records which
of the three mechanisms produced it. This is *why* `github_comment_id`
(Part 4) gets saved when posting — without it, there'd be no way to match a
reaction back to which specific finding it was on.

### Once a night (3am): adapting preferences

```python
# app/agents/learning_agent.py
def compute_ema_weight(old_weight: float, acceptance_rate: float, alpha: float = EMA_ALPHA) -> float:
    target = 0.5 + acceptance_rate
    new_weight = alpha * target + (1 - alpha) * old_weight
    return max(WEIGHT_MIN, min(WEIGHT_MAX, new_weight))
```

If a category's findings were accepted 90% of the time recently
(`acceptance_rate = 0.9`), the "target" weight is `0.5 + 0.9 = 1.4` — worth
ranking noticeably higher than the 1.0 default. If they were rejected 90%
of the time (`acceptance_rate = 0.1`), the target is `0.6` — worth ranking
a bit lower. The EMA formula (Part 0) then blends that target with the
category's *previous* weight at `alpha=0.3`, so one unusually good or bad
day nudges the weight only partway toward the target rather than jumping
there outright. The result is clamped to `[0.1, 2.0]` — a category can
never be weighted to literal zero (an important finding should still be
able to surface even in an otherwise-ignored category) or above 2×.

**Worked example**: old weight `1.0`, this week's signals for `QUALITY` are
8 accepts and 2 rejects (`acceptance_rate = 0.8`):

```
target     = 0.5 + 0.8 = 1.3
new_weight = 0.3 * 1.3 + 0.7 * 1.0 = 0.39 + 0.70 = 1.09
```

Weight nudges from `1.0` up to `1.09` — a small, deliberate step, not a
jump straight to `1.3`.

```python
def update_repository_preferences(session, repository, preferences) -> bool:
    since = preferences.updated_at
    counts_by_category = _category_signal_counts(session, repository.id, since)
    new_weights = dict(preferences.category_weights)
    for category, counts in counts_by_category.items():
        if counts.total < MIN_SIGNALS_FOR_WEIGHT_UPDATE:
            continue   # too little data (< 5 signals) to trust yet
        new_weights[category] = round(compute_ema_weight(new_weights.get(category, 1.0), counts.acceptance_rate), 4)
    preferences.category_weights = new_weights

    new_thresholds = dict(preferences.severity_thresholds)
    for category in CATEGORIES:
        current = new_thresholds.get(category, "low")
        total, reject_rate = _reject_rate_at_severity(session, repository.id, category, current, since)
        if total >= MIN_SIGNALS_FOR_THRESHOLD_ADAPTATION and reject_rate > REJECT_RATE_THRESHOLD_FOR_ESCALATION:
            new_thresholds[category] = SEVERITY_ORDER[SEVERITY_ORDER.index(current) + 1]
    preferences.severity_thresholds = new_thresholds
```

Two separate adaptations run every night, per repository: **weights**
(above), and **severity floors** — if a category's findings *at its
current minimum severity* are getting rejected more than 80% of the time
(with at least 5 samples to trust), that category's floor gets raised one
level (e.g. `"low"` → `"medium"`), so a repo drowning in low-severity
`QUALITY` noise it keeps dismissing eventually stops seeing it at all.
This only ever moves **one direction** (never automatically lowered) —
only a human manually editing Preferences widens what gets shown again.

```python
def run_nightly_learning_update(session: Session) -> int:
    updated_count = 0
    for repository in session.query(Repository).filter(Repository.is_active.is_(True)).all():
        preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
        if preferences is None:
            preferences = RepositoryPreferences(repository_id=repository.id, updated_at=repository.created_at)
            session.add(preferences)
            session.flush()
        if update_repository_preferences(session, repository, preferences):
            updated_count += 1
    session.commit()
    return updated_count
```

The nightly entry point: loop over every active repo, create a fresh
default-weights `RepositoryPreferences` row the very first time (backdated
to the repo's own creation date, so its *first* nightly run considers every
signal ever collected, not just "since a preferences row happened to
exist"), and commit once at the end covering every repo in one transaction.

You don't have to wait for 3am to test this — both tasks can be triggered
manually from a Python shell:

```bash
docker compose exec api python -c "
from app.models.db import SessionLocal
from app.agents.learning_agent import run_nightly_learning_update
session = SessionLocal()
print(run_nightly_learning_update(session))
"
```

## Part 9 — Backend API surface

All `/api/*` routes require `Authorization: Bearer <jwt>` (see
`app/core/auth.py`'s `get_current_user`, which decodes and verifies the JWT
from Part 0 on every request).

| Method | Path | Backed by | Purpose |
|---|---|---|---|
| GET | `/auth/github/login` | `auth.py` | Redirects to GitHub's OAuth consent screen |
| GET | `/auth/github/callback` | `auth.py` | Exchanges the code, issues a JWT, redirects to the frontend |
| GET | `/auth/me` | `auth.py` | Returns the logged-in user's identity |
| GET | `/api/repositories` | `dashboard.list_repository_summaries` | Repository Overview table |
| GET | `/api/github/repos` | `repo_registration.list_available_repos` | "Add repository" picker's options |
| POST | `/api/repositories` | `repo_registration.register_repository` | Registers a repo + attempts webhook creation |
| GET | `/api/repositories/{id}/analytics` | `dashboard.get_repository_analytics` | Analytics screen's 4 panels |
| GET`/PUT` | `/api/repositories/{id}/preferences` | `preferences.py` | Preferences screen |
| GET | `/api/reviews/{id}` | `dashboard.get_review_detail` | PR Review Detail screen |
| POST | `/webhook/github` | `webhook.py` | GitHub's own delivery target, not called by the frontend |
| GET | `/metrics` | `metrics.py` | Prometheus scrape target, unauthenticated |

## Part 10 — Frontend, explained for a Python person

If you've read Part 0's React primer, you have all the vocabulary you
need. Let's walk one real screen top to bottom: `frontend/src/pages/Preferences.tsx`.

```tsx
export function Preferences() {
  const { repositoryId } = useParams<{ repositoryId: string }>();
```

A component is a function — this one is called `Preferences` and takes no
props of its own. `useParams()` is a React Router hook that reads the
dynamic part of the current URL — for the route
`/repos/:repositoryId/preferences` (registered in `App.tsx`), visiting
`/repos/abc-123/preferences` gives you `repositoryId = "abc-123"` here,
the same way a Flask/FastAPI path parameter would.

```tsx
  const { data, error, isLoading } = useQuery({
    queryKey: ["preferences", repositoryId],
    queryFn: () => apiFetch<RepositoryPreferencesData>(`/api/repositories/${repositoryId}/preferences`),
    enabled: Boolean(repositoryId),
  });
```

`useQuery` (from TanStack Query, Part 0) is "fetch this data and manage the
loading/error/success bookkeeping for me." `queryFn` is the actual fetch —
`apiFetch` (walked through below) is this project's plain wrapper around
the browser's built-in `fetch()`. `queryKey` is a cache key: React Query
remembers past results keyed by this array, so switching between two repos'
Preferences tabs and back doesn't necessarily refetch from the network.
`data`/`error`/`isLoading` come back exactly like you'd expect from their
names — no manual `try`/`except` or `useState` bookkeeping needed for the
fetch itself.

```tsx
  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);
```

`useEffect(fn, [deps])` runs `fn` whenever any value in `[deps]` changes
(and once on first render). Here: whenever `error` changes, check if it's
specifically an `UnauthorizedError` (a JWT expired or was never valid,
Part 0) and log the user out if so — as opposed to a network error, which
should show an error message instead.

```tsx
  const [weights, setWeights] = useState<Record<Category, number> | null>(null);
  const [thresholds, setThresholds] = useState<Record<Category, Severity> | null>(null);
  const [summary, setSummary] = useState("");

  useEffect(() => {
    if (data) {
      setWeights(data.category_weights);
      setThresholds(data.severity_thresholds);
      setSummary(data.preference_summary ?? "");
    }
  }, [data]);
```

Three pieces of **local, editable state** (Part 0) — this is where "what
the user is currently typing/dragging, before they hit Save" lives,
separate from `data` (what the server last told us). The `useEffect` here
copies the server's data into local state the moment it arrives — this is
what lets the sliders start at the *saved* values but be freely draggable
afterward without immediately re-fetching.

```tsx
  const mutation = useMutation({
    mutationFn: () => apiPut<RepositoryPreferencesData>(`/api/repositories/${repositoryId}/preferences`, {
      category_weights: weights, severity_thresholds: thresholds, preference_summary: summary,
    }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["preferences", repositoryId], updated);
    },
  });
```

`useMutation` is `useQuery`'s counterpart for *writes* (`POST`/`PUT`/`DELETE`)
— it doesn't run automatically; you call `mutation.mutate()` (below) to
fire it, and it tracks `isPending`/`isSuccess`/`isError` the same way
`useQuery` tracks loading/data/error. `onSuccess` here manually updates the
query cache with the server's fresh response, so if the user navigates
away and back, they see the just-saved values without an extra round-trip.

```tsx
        <input type="range" min={0} max={2} step={0.1} value={weights[category]}
               onChange={(e) => setWeights({ ...weights, [category]: parseFloat(e.target.value) })} />
        ...
        <button onClick={() => mutation.mutate()} disabled={mutation.isPending}>
          {mutation.isPending ? "Saving…" : "Save"}
        </button>
```

The actual JSX (Part 0): a slider whose `onChange` updates local state
(`{...weights, [category]: newValue}` — spread the old object, override one
key, same idea as Python's `{**weights, category: new_value}`), and a
button that fires the mutation and shows "Saving…" while `isPending` is
true. This one file demonstrates essentially every React idea used
anywhere else in the project — every other page in `pages/` is this same
shape (`useQuery` for the data, optionally `useState`/`useMutation` for
anything editable).

### Routing (`App.tsx`)

```tsx
<Route path="/repos/:repositoryId/preferences" element={<RequireAuth><Preferences /></RequireAuth>} />
```

A flat table of URL patterns to components — `react-router-dom` matches
the current browser URL against this list and renders whichever
component's `path` matches. `<RequireAuth>` is a wrapper component that
checks `localStorage` for a JWT and redirects to `/login` if there isn't
one, before rendering whatever's inside it.

### `lib/api.ts`, the one place every network call goes through

```ts
const TOKEN_STORAGE_KEY = "quorum_ai_jwt";
export function getToken(): string | null { return localStorage.getItem(TOKEN_STORAGE_KEY); }

export class UnauthorizedError extends Error { ... }

async function handleResponse<T>(path: string, response: Response): Promise<T> {
  if (response.status === 401) { clearToken(); throw new UnauthorizedError(); }
  if (!response.ok) { throw new Error(`Request to ${path} failed: ${response.status}`); }
  return response.json() as Promise<T>;
}

export async function apiFetch<T>(path: string): Promise<T> {
  const token = getToken();
  const response = await fetch(`${API_BASE_URL}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  return handleResponse<T>(path, response);
}
```

`<T>` is a **generic type parameter** — `apiFetch<RepositoryPreferencesData>(...)`
tells the compiler "the JSON this endpoint returns will match this exact
shape," so the caller gets full autocomplete/type-checking on `data.category_weights`
without the function needing a different implementation per type. Every
outgoing request automatically attaches the stored JWT if one exists;
`handleResponse` is the one place a `401` gets converted into the
`UnauthorizedError` every page's `useEffect` watches for.

### Adding a new screen

Create `pages/Foo.tsx` following `Preferences.tsx`'s shape above (a
`useQuery` + `<QueryState>` wrapper + a content component), add a route in
`App.tsx`, and if it's repo-scoped, render `<RepoTabs>` at the top and add a
tab entry there too.

### Styling

Tailwind utility classes (e.g. `className="px-4 py-1.5 text-sm"`) plus CSS
custom properties for anything color-related (`index.css`'s `--surface-*`,
`--text-*`, `--status-*`, `--cat-*`, `--seq-*` — see the `dataviz`-skill
comment at the top of that file for the palette's logic). No component
library; every visual element here was hand-built.

## Part 11 — Cookbook: common changes

- **Change what counts as "critical" enough to block merge** →
  `frontend/src/components/VerdictBanner.tsx`'s severity-count logic.
- **Change the ranking formula** (what makes one finding outrank another)
  → `app/services/synthesis.py`'s `rank_key()`.
- **Change the dedup/conflict similarity thresholds** →
  `DEDUP_SIMILARITY_THRESHOLD`/`DEDUP_LINE_TOLERANCE` in `synthesis.py`
  (duplicate detection: high similarity = same finding twice), or
  `SEMANTIC_CONFLICT_THRESHOLD`/`SPATIAL_LINE_TOLERANCE` in
  `app/services/conflict_detection.py` (conflict detection: low
  similarity at the same spot = a genuine disagreement) — same
  spatial-then-semantic shape, deliberately opposite threshold direction.
- **Change how many findings get posted to GitHub** →
  `MAX_FINDINGS_PER_REVIEW` in `app/services/github_poster.py`.
- **Add a new Preferences field** → add the column to
  `repository_preferences` (migration + `scripts/init.sql`), the field to
  `RepositoryPreferences` in `models.py`, read/write it in
  `app/services/preferences.py`, add it to `PreferencesUpdate` in
  `routers/api.py`, and render a control for it in `pages/Preferences.tsx`.
- **Change the EMA learning rate or thresholds** →
  `app/agents/learning_agent.py`'s `EMA_ALPHA`,
  `MIN_SIGNALS_FOR_WEIGHT_UPDATE`, `REJECT_RATE_THRESHOLD_FOR_ESCALATION`.
- **Add a new chart to Analytics** → add a query function to
  `app/services/dashboard.py`'s `get_repository_analytics`, a type to
  `types.ts`, a chart component under `components/` (check the `dataviz`
  skill before picking colors/marks), and a `<Section>` in `Analytics.tsx`.
- **Change the webhook's accepted event types** →
  `app/routers/webhook.py`'s `_INGESTABLE_ACTIONS`.

## Part 12 — Testing

```bash
cd backend && pytest                 # 330+ tests, needs postgres+redis running (docker compose up -d postgres redis)
cd frontend && npm run test          # 54+ tests, no backend needed — every test mocks lib/api.ts
cd frontend && npx tsc -b            # typecheck
```

Backend test files mirror `app/`'s structure by name
(`test_security_agent_static.py` ↔ `app/agents/security_agent.py`).
Frontend tests mock `apiFetch`/`apiPut`/`apiPost` via `vi.mock("../lib/api")`
rather than hitting a real server — see `Preferences.test.tsx` for the
pattern. Chart components (Recharts) only get a "mounts without crashing"
smoke test under jsdom, not real rendered output — jsdom has no
`ResizeObserver` or real layout engine (see `src/test/setup.ts`'s stub and
ARCHITECTURE.md §5n).

## Part 13 — Operating it day to day

```bash
docker compose ps                       # what's running
docker compose logs -f worker           # watch a review job process live
docker compose logs -f api              # watch webhook deliveries / API requests
docker compose restart api worker beat  # after a backend code change (bind-mounted, but the running process needs a restart to reload)
docker compose up -d api worker beat    # after a requirements.txt change (rebuilds if needed)
```

The frontend (`Dockerfile.dev`, Vite dev server) hot-reloads on save — no
restart needed for frontend changes.

## Part 14 — Gotchas we actually hit building this

These weren't hypothetical — every one of these was found by actually
running this project against a real GitHub PR, not by inspecting the code:

- **A finding's `file_path` from an LLM response can't be trusted.** Every
  agent's static/LLM merge step (Part 5) hardcodes `context["file_path"]`
  instead of trusting `raw.get("file_path", ...)` — a real model was
  observed occasionally echoing back a slightly different path than the
  one it was given.
- **A conflict's `winning_agent` from the judge LLM isn't always a real
  agent name.** The prompt asks for the literal string `"security"` etc.,
  but a real model sometimes answered with the prompt's own section-header
  labels instead (`"A"`, `"Finding A"`). `_normalize_winning_agent()` in
  `conflict_resolver.py` (Part 7) maps any of these forms back to the real
  agent name, or to `None` if it's unrecognized — every downstream
  comparison goes through this function, never a raw string comparison.
  Every test written *before* this was found used stub LLM responses that
  already happened to be "correct," which is exactly why fully-mocked
  tests never caught it — a good reason to occasionally run the real thing
  end-to-end, not just the test suite.
- **`get_review_detail` must return every finding status, not just
  `active`.** (Part 4.) A resolved conflict's two findings are never both
  `active` by construction, so filtering the API response to `active`-only
  silently broke the frontend's conflict-banner lookup — the banner's code
  was correct, but the data it needed was being filtered out one layer
  below it.
- **GitHub fine-grained PATs need the exact right permission.** `Pull
  requests: Read and write` for posting reviews is a *separate* permission
  from `Webhooks: Read and write` for auto-creating webhooks; a `403` with
  body `"Resource not accessible by personal access token"` means the
  token's permissions are wrong, not the code.
- **`docker compose up -d` doesn't restart an already-running bind-mounted
  container** just because a source file changed — use `docker compose
  restart <service>` explicitly (Part 13).
