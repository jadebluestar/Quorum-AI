"""Team Preferences screen (Weekend 15) read/write. Kept separate from
app/services/dashboard.py — that module is read-only aggregation; this one
validates and persists a write, a different enough shape of concern to
warrant its own module (same reasoning as e.g. app/services/synthesis.py
vs. app/services/ingestion.py staying separate).
"""

import uuid

from sqlalchemy.orm import Session

from app.models.models import Repository, RepositoryPreferences
from app.services.severity import SEVERITY_ORDER
from app.services.synthesis import DEFAULT_CATEGORY_WEIGHTS

CATEGORIES = list(DEFAULT_CATEGORY_WEIGHTS.keys())
WEIGHT_MIN, WEIGHT_MAX = 0.0, 2.0


def _new_preferences(repository_id: uuid.UUID) -> RepositoryPreferences:
    """RepositoryPreferences' column defaults (see app/models/models.py)
    only populate at flush/INSERT time, not on construction — every
    caller here needs the dict values immediately (to serialize or to
    merge a partial update into), so they're passed explicitly rather
    than relying on a flush that may not have happened yet.
    """
    return RepositoryPreferences(
        repository_id=repository_id,
        category_weights=dict(DEFAULT_CATEGORY_WEIGHTS),
        severity_thresholds={category: "low" for category in CATEGORIES},
    )


class InvalidPreferencesError(ValueError):
    pass


def _serialize(preferences: RepositoryPreferences, full_name: str) -> dict:
    return {
        "full_name": full_name,
        "category_weights": preferences.category_weights,
        "severity_thresholds": preferences.severity_thresholds,
        "preference_summary": preferences.preference_summary,
        "updated_at": preferences.updated_at.isoformat() if preferences.updated_at else None,
    }


def get_repository_preferences(session: Session, repository_id: uuid.UUID) -> dict | None:
    """None only if the repository itself doesn't exist — a repository
    with no `repository_preferences` row yet (never adapted by the
    Learning Agent, app/agents/learning_agent.py) gets the schema's own
    all-1.0/"low" defaults here too, so Screen 4 always has something to
    render sliders against."""
    repository = session.get(Repository, repository_id)
    if repository is None:
        return None

    preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository_id).one_or_none()
    if preferences is None:
        preferences = _new_preferences(repository_id)
    return _serialize(preferences, repository.full_name)


def update_repository_preferences(
    session: Session,
    repository_id: uuid.UUID,
    *,
    category_weights: dict[str, float] | None,
    severity_thresholds: dict[str, str] | None,
    preference_summary: str | None,
) -> dict | None:
    """Validates and persists a maintainer-edited preferences row. Raises
    InvalidPreferencesError (the router turns this into a 422) on an
    unknown category, an out-of-range weight, or an unknown severity
    level — a slider clamped client-side should never reach here invalid,
    but the server is the actual trust boundary, not the browser.
    """
    repository = session.get(Repository, repository_id)
    if repository is None:
        return None

    if category_weights is not None:
        for category, weight in category_weights.items():
            if category not in CATEGORIES:
                raise InvalidPreferencesError(f"Unknown category: {category}")
            if not (WEIGHT_MIN <= weight <= WEIGHT_MAX):
                raise InvalidPreferencesError(f"{category} weight {weight} outside [{WEIGHT_MIN}, {WEIGHT_MAX}]")

    if severity_thresholds is not None:
        for category, severity in severity_thresholds.items():
            if category not in CATEGORIES:
                raise InvalidPreferencesError(f"Unknown category: {category}")
            if severity not in SEVERITY_ORDER:
                raise InvalidPreferencesError(f"Unknown severity: {severity}")

    preferences = session.query(RepositoryPreferences).filter_by(repository_id=repository_id).one_or_none()
    if preferences is None:
        preferences = _new_preferences(repository_id)
        session.add(preferences)

    if category_weights is not None:
        preferences.category_weights = {**preferences.category_weights, **category_weights}
    if severity_thresholds is not None:
        preferences.severity_thresholds = {**preferences.severity_thresholds, **severity_thresholds}
    if preference_summary is not None:
        preferences.preference_summary = preference_summary

    session.commit()
    session.refresh(preferences)
    return _serialize(preferences, repository.full_name)
