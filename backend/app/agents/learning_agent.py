"""LearningAgent (Weekend 13): nightly (3am, Celery Beat — see
app/agents/learning_tasks.py) update of each repository's
`repository_preferences` from the `ReviewSignal` rows the signal collector
(app/services/signal_collector.py) has accumulated since the last run.

Two independent adaptations, both [designed — no upstream spec]:

- **category_weights** (already consumed by Synthesis ranking since
  Weekend 11, ARCHITECTURE.md §5j): an EMA nudges each category's weight
  toward a target derived from its recent accept/reject ratio, so a
  category the repo consistently accepts slowly gets ranked higher and one
  it consistently rejects gets ranked lower — never a hard cutoff from one
  night's signals.
- **severity_thresholds** (Weekend 13 — now consumed by Synthesis's new
  filter, app/services/synthesis.py's `_meets_severity_threshold`): a
  category whose findings at its *current* threshold severity get rejected
  more than 80% of the time (with enough samples) has its threshold raised
  one level — e.g. a repo drowning in low-severity QUALITY noise stops
  seeing it. Deliberately one-way (never auto-lowered): only a human
  editing `repository_preferences` directly should widen what gets posted
  again.
"""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.models import Finding, Repository, RepositoryPreferences, ReviewSignal
from app.services.severity import SEVERITY_ORDER

CATEGORIES = ["BUG", "SECURITY", "PERFORMANCE", "QUALITY", "TEST"]

# [designed] recent signals matter, but one noisy night can't swing a
# category's weight outright — smoothed against the previous weight.
EMA_ALPHA = 0.3
MIN_SIGNALS_FOR_WEIGHT_UPDATE = 5
WEIGHT_MIN, WEIGHT_MAX = 0.1, 2.0

# Audit fix: a human explicitly ruling on an escalated conflict
# (app/services/conflict_override.py) is a far stronger, more deliberate
# signal than one anonymous GitHub reaction — it previously counted
# identically to a 👍/👎 in the EMA input. Actually committing a suggested
# fix (apply_suggestion) sits between the two: stronger evidence than a
# reaction, since it's a real action, but not a deliberate ruling on a
# contested case. Weights apply only to *which way the target leans* (via
# accept/reject), not to whether a category gets updated at all — the
# minimum-sample-size guard below still counts raw signal rows, so a
# handful of overrides can't fake having "enough" feedback.
SIGNAL_WEIGHT_BY_SOURCE = {
    "human_override": 3.0,
    "apply_suggestion": 1.5,
    "reaction": 1.0,
    "dismissed": 1.0,
}
DEFAULT_SIGNAL_WEIGHT = 1.0

MIN_SIGNALS_FOR_THRESHOLD_ADAPTATION = 5
REJECT_RATE_THRESHOLD_FOR_ESCALATION = 0.8


@dataclass
class _SignalCounts:
    accept: float = 0.0
    reject: float = 0.0
    # Raw signal-row count, unweighted — used only for the
    # minimum-sample-size guard, kept separate from the weighted
    # accept/reject totals so a few 3x-weighted overrides can't
    # artificially satisfy "enough signals" on their own.
    event_count: int = 0

    @property
    def total(self) -> float:
        return self.accept + self.reject

    @property
    def acceptance_rate(self) -> float:
        return self.accept / self.total if self.total else 0.5


def compute_ema_weight(old_weight: float, acceptance_rate: float, alpha: float = EMA_ALPHA) -> float:
    """Target weight scales 0.5 (all-reject) .. 1.5 (all-accept) with the
    category's acceptance rate; EMA'd against the previous weight, then
    clamped to [WEIGHT_MIN, WEIGHT_MAX] so a long losing streak can't zero
    out a category (Synthesis should still be able to surface a critical
    finding in a usually-rejected category) or run away unbounded."""
    target = 0.5 + acceptance_rate
    new_weight = alpha * target + (1 - alpha) * old_weight
    return max(WEIGHT_MIN, min(WEIGHT_MAX, new_weight))


def _category_signal_counts(session: Session, repository_id, since: datetime) -> dict[str, _SignalCounts]:
    rows = (
        session.query(Finding.category, ReviewSignal.signal_type, ReviewSignal.reaction_source, func.count())
        .join(ReviewSignal, ReviewSignal.finding_id == Finding.id)
        .filter(ReviewSignal.repository_id == repository_id, ReviewSignal.time >= since)
        .group_by(Finding.category, ReviewSignal.signal_type, ReviewSignal.reaction_source)
        .all()
    )
    counts = {category: _SignalCounts() for category in CATEGORIES}
    for category, signal_type, reaction_source, n in rows:
        if category not in counts:
            continue
        weight = SIGNAL_WEIGHT_BY_SOURCE.get(reaction_source, DEFAULT_SIGNAL_WEIGHT)
        counts[category].event_count += n
        if signal_type == "accept":
            counts[category].accept += n * weight
        elif signal_type == "reject":
            counts[category].reject += n * weight
    return counts


def _reject_rate_at_severity(session: Session, repository_id, category: str, severity: str, since: datetime) -> tuple[int, float]:
    rows = (
        session.query(ReviewSignal.signal_type, func.count())
        .join(Finding, ReviewSignal.finding_id == Finding.id)
        .filter(
            ReviewSignal.repository_id == repository_id,
            ReviewSignal.time >= since,
            Finding.category == category,
            Finding.severity == severity,
        )
        .group_by(ReviewSignal.signal_type)
        .all()
    )
    counts = _SignalCounts()
    for signal_type, n in rows:
        if signal_type == "accept":
            counts.accept = n
        elif signal_type == "reject":
            counts.reject = n
    return counts.total, (counts.reject / counts.total if counts.total else 0.0)


def update_repository_preferences(session: Session, repository: Repository, preferences: RepositoryPreferences) -> bool:
    """Updates `preferences` in place from signals recorded since its
    `updated_at`. Returns True if anything changed (the caller commits)."""
    since = preferences.updated_at
    changed = False

    counts_by_category = _category_signal_counts(session, repository.id, since)
    new_weights = dict(preferences.category_weights)
    for category, counts in counts_by_category.items():
        if counts.event_count < MIN_SIGNALS_FOR_WEIGHT_UPDATE:
            continue
        old_weight = new_weights.get(category, 1.0)
        new_weights[category] = round(compute_ema_weight(old_weight, counts.acceptance_rate), 4)
        changed = True
    preferences.category_weights = new_weights

    new_thresholds = dict(preferences.severity_thresholds)
    for category in CATEGORIES:
        current = new_thresholds.get(category, "low")
        current_index = SEVERITY_ORDER.index(current)
        if current_index >= len(SEVERITY_ORDER) - 1:
            continue  # already at "critical" — nothing higher to raise to
        total, reject_rate = _reject_rate_at_severity(session, repository.id, category, current, since)
        if total >= MIN_SIGNALS_FOR_THRESHOLD_ADAPTATION and reject_rate > REJECT_RATE_THRESHOLD_FOR_ESCALATION:
            new_thresholds[category] = SEVERITY_ORDER[current_index + 1]
            changed = True
    preferences.severity_thresholds = new_thresholds

    if changed:
        preferences.updated_at = datetime.now(timezone.utc)
    return changed


def run_nightly_learning_update(session: Session) -> int:
    """Entry point for the nightly Celery Beat task
    (app/agents/learning_tasks.py). Returns how many repositories'
    preferences actually changed. Commits once at the end — this task only
    ever touches `repository_preferences`, so a single transaction for the
    whole run is fine."""
    updated_count = 0
    repositories = session.query(Repository).filter(Repository.is_active.is_(True)).all()

    for repository in repositories:
        preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository.id).one_or_none()
        if preferences is None:
            # First-ever run for this repo: consider every signal it has
            # ever accumulated, not just "since a preferences row existed".
            preferences = RepositoryPreferences(repository_id=repository.id, updated_at=repository.created_at)
            session.add(preferences)
            session.flush()

        if update_repository_preferences(session, repository, preferences):
            updated_count += 1

    session.commit()
    return updated_count
