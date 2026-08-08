# User study protocol (Weekend 16)

**Status: not executed.** TASKS.md's W16 deliverable calls for "3–5
developers, 5 PRs each, acceptance rate + 1–5 survey." Running that needs
real developers reviewing real PRs against a real Quorum AI deployment —
none of which are available in this sandboxed environment (same category
of gap as no `OPENAI_API_KEY`, no live GitHub token/repo, and no VPS for
Weekend 15's deployment — all named honestly in TASKS.md rather than
worked around with fabricated data). Fabricating "5 developers rated it
4.2/5" here would misrepresent this project's actual evidence, which this
document exists specifically to avoid. What follows is the protocol,
ready to run as soon as real participants and a real deployment exist.

## Participants

3–5 developers who did not write Quorum AI itself, ideally with some
existing familiarity with the repository they'll review PRs against (so
they can judge a finding's relevance, not just its plausibility in the
abstract).

## Setup

1. Deploy Quorum AI against a real repository the participant already works
   in (or a shared sample repo everyone uses, for comparability across
   participants) — see README.md's Setup / Production deployment sections.
2. Register the GitHub webhook and OAuth App for that repository.
3. Each participant logs into the dashboard (Weekend 14/15's frontend) so
   their reactions on posted findings are attributable.

## Procedure (per participant)

1. Select 5 real, recent PRs from the target repository — ideally a mix
   of sizes/concerns (a small bug fix, a larger feature, something
   touching a security-sensitive area) rather than 5 similar diffs, so
   the sample isn't accidentally biased toward one agent's strengths.
2. For each PR, either open (or re-open, if merged already) it so
   Quorum AI's webhook ingests it, or manually trigger a review job if the
   PR predates the webhook registration.
3. The participant reviews Quorum AI's posted findings *before* looking at
   the PR's real review comments (if any), to avoid anchoring their
   judgment on what a human reviewer already said.
4. For each finding, the participant reacts 👍 (accept — this finding is
   correct and worth surfacing) or 👎 (reject — wrong, or not worth
   surfacing) directly on the GitHub review comment. This is the same
   reaction path Weekend 13's signal collector already polls — no new
   instrumentation needed, `ReviewSignal` rows accumulate automatically.
5. After all 5 PRs, the participant fills out the survey below once
   (about their overall experience, not per-PR).

## Acceptance rate

No new tooling needed — `GET /api/repositories/{id}` already exposes
`acceptance_rate` (Weekend 14/15, `app/services/dashboard.py`), computed
from exactly the `ReviewSignal` rows this procedure produces. Per-
participant acceptance rate would need reactions attributable to a
specific person, which the current schema doesn't track (`ReviewSignal`
has no `user_id` — it's repo-scoped, not reviewer-scoped); computing a
*per-participant* number instead of the repo-wide aggregate would need a
small schema addition (a `github_user_id` column on `review_signals`) not
built this session, since there was no real study to drive that
requirement yet.

## Survey (1–5 Likert scale, administered once per participant after their 5 PRs)

1. Quorum AI's findings were relevant to this codebase. (1 = mostly
   irrelevant, 5 = mostly relevant)
2. Quorum AI's findings were accurate (correctly describe a real issue,
   not a false positive). (1 = mostly inaccurate, 5 = mostly accurate)
3. Quorum AI's suggested fixes (where present) were usable as-is or with
   minor edits. (1 = never usable, 5 = almost always usable)
4. The conflict/debate explanation (when two agents disagreed) helped me
   understand the trade-off, not just who "won." (1 = not helpful, 5 =
   very helpful) — skip if the participant's 5 PRs had no conflicts.
5. I would want Quorum AI running on this repository going forward. (1 =
   strongly disagree, 5 = strongly agree)

Plus one free-text question: "What was the single most annoying or
confusing thing about this experience?" — this is the question most
likely to surface real UX friction a Likert average would hide.

## Reporting

Once run, report per-participant and aggregate: acceptance rate (from
`ReviewSignal`), the 5 survey scores (mean + spread, not just mean — 5
participants is too few for a mean alone to be meaningful), and every
free-text answer verbatim, not summarized. A small-n study like this is
about surfacing concrete friction points, not producing a statistically
significant score.
