# Demo script (<4 min)

Not run live with an audience in this session (no screen-recording
capability here) — this is the literal script, timed by section, ready to
run. It uses seeded data instead of a real GitHub PR/webhook, for the same
reason every other demo-adjacent artifact in this project does (no live
`GITHUB_TOKEN`/repo, no `OPENAI_API_KEY` — see TASKS.md). Swap the seed
step for a real `git push` to a connected repo once both are configured;
everything after that is identical.

## Setup (before the timed part starts)

```bash
docker compose up -d
```

Seed one realistic reviewed PR so the dashboard has something to show
(same script used throughout Weekend 14-16 to verify the live stack —
see TASKS.md's W14/W15 entries):

```bash
docker compose exec api python -c "
from app.core.auth import create_access_token
from app.models.db import SessionLocal
from app.models.models import Finding, ReviewSignal, ConflictVerdict
from app.services.ingestion import upsert_repository, enqueue_review_job

print('JWT:', create_access_token(github_user_id=1, login='demo', avatar_url=None))

session = SessionLocal()
repo = upsert_repository(session, github_repo_id=99999, owner='acme', name='checkout-service', full_name='acme/checkout-service', webhook_secret='s')
job = enqueue_review_job(session, repository_id=repo.id, pr_number=142, pr_title='Add promo code support', head_sha='sha1', base_sha='sha0')
job.status = 'completed'
session.commit()

f1 = Finding(review_job_id=job.id, agent_name='security', category='SECURITY', severity='high', confidence=0.9, cvss_score=7.5, file_path='checkout.py', line_start=22, line_end=22, title='Hardcoded API key', description='A payment-provider API key is hardcoded in source.', status='active')
f2 = Finding(review_job_id=job.id, agent_name='performance', category='PERFORMANCE', severity='medium', confidence=0.7, impact_score=5.0, file_path='checkout.py', line_start=40, line_end=44, title='N+1 query in promo lookup', description='Promo codes are fetched one at a time inside the loop.', status='active')
session.add_all([f1, f2]); session.commit(); session.refresh(f1); session.refresh(f2)
session.add(ConflictVerdict(review_job_id=job.id, finding_a_id=f1.id, finding_b_id=f2.id, winning_agent='security', confidence=0.82, trade_off_summary='The hardcoded key is an active credential leak; the N+1 query is a real but lower-urgency cost issue.', escalate_to_human=False, debate_log=[{'finding_a_defense': 'A leaked API key is exploitable immediately by anyone who reads the source.', 'finding_b_defense': 'Under load this query pattern will be the actual page-load bottleneck.'}, {'finding_a_rebuttal': 'The N+1 cost is real but bounded; a leaked credential has no bound.', 'finding_b_rebuttal': 'Fair — this should still get a follow-up ticket, just not block the merge.'}, {'trade_off_summary': 'The hardcoded key is an active credential leak; the N+1 query is a real but lower-urgency cost issue.'}]))
session.add(ReviewSignal(finding_id=f1.id, repository_id=repo.id, signal_type='accept', reaction_source='reaction'))
session.commit()
"
```

## The script (~3.5 minutes)

**0:00–0:20 — What Quorum AI is.** "Quorum AI is an automated PR reviewer: a
GitHub webhook triggers five specialist agents in parallel — bug,
security, performance, code quality, test coverage — an orchestrator
resolves disagreements between them, and it posts one ranked review back
to the PR." (No screen yet — orient before diving in.)

**0:20–0:50 — Repository Overview** (`http://localhost:5173`, paste the
JWT printed above into `localStorage.quorum_ai_jwt` via devtools, or log in
via a configured GitHub OAuth App). Point at the table: last review, the
14-day sparkline, the acceptance badge. "This acceptance number isn't
fake — it's real reactions on real posted findings, aggregated live."

**0:50–1:50 — PR Review Detail** (click into PR #142). Show the Monaco
diff with the inline severity-colored decorations first — "these markers
are computed by walking the actual unified diff, not hand-placed." Then
scroll to the conflict banner: "security and performance disagreed on the
same function." Click **View debate** — walk through the 3-turn thread
live: opening defenses, rebuttals, the judge's verdict. "This is a real
3-turn LLM debate in production; here it's a stored example since this
session has no live OpenAI key." Then the finding cards below: category
badge, severity chip, confidence bar, expand **Show reasoning**.

**1:50–2:40 — Analytics.** Click the **Analytics** tab. Point at all four
panels in one pass: acceptance trend, severity mix, top categories, the
conflict table (click the PR number to prove it round-trips back to the
same review). "None of this is precomputed — every panel is a live query
against Postgres."

**2:40–3:20 — Preferences, the actual "slider" moment.** Click
**Preferences**. Drag the QUALITY weight down to 0.2. Click **Save** —
point out the server validated that write (`PUT
/api/repositories/{id}/preferences`), it's not just a client-side toggle.
"Every review from now on ranks QUALITY findings lower for this repo —
and a nightly job does the same adaptation automatically from real
accept/reject reactions, no one has to touch a slider at all."

**3:20–3:50 — Close.** Back to Repository Overview. "That's the loop:
webhook in, five agents, conflict resolution, ranked review out, and the
system gets better at ranking for *this* repo over time from how people
actually react to it."

## Known friction to watch for in a live run

- Logging in for real needs a registered GitHub OAuth App
  (`GITHUB_OAUTH_CLIENT_ID`/`SECRET`) — the JWT-paste shortcut above is a
  legitimate substitute for a demo/dev environment, but say so out loud
  rather than pretending it's the real login flow.
- The Monaco diff view only renders when `raw_diff` is non-empty, which
  needs a real `GITHUB_TOKEN` able to reach the PR live — the seeded demo
  above has no diff to show for exactly that reason. Either seed
  `raw_diff` isn't possible (it's fetched live, not stored — see
  ARCHITECTURE.md §5n), or run this against a real repo/token if the diff
  view specifically needs to be shown.
- `docker compose up -d` cold-starting (MiniLM model, torch import) can
  take upward of 30-60s the first time — start it well before 0:00, not
  as part of the timed script.
