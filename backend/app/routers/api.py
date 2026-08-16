import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.agents.override_tasks import post_human_override_comment
from app.core.auth import get_current_user
from app.core.github_client import GithubClient
from app.models.db import get_session
from app.models.models import ConflictVerdict, Repository, ReviewJob
from app.services.access_control import user_can_access_repository
from app.services.conflict_override import ConflictOverrideError, apply_human_override
from app.services.dashboard import (
    get_repository_analytics,
    get_review_detail,
    list_repository_pr_history,
    list_repository_summaries,
    set_review_job_hidden,
)
from app.services.preferences import (
    InvalidPreferencesError,
    get_repository_preferences,
    update_repository_preferences,
)
from app.services.repo_registration import list_available_repos, register_repository

router = APIRouter(prefix="/api", tags=["api"])


def _parse_repository_id(repository_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(repository_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Repository not found")


async def require_repository_access(
    repository_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)
) -> Repository:
    """Per-repository authorization dependency (post-launch): a valid JWT
    proves who you are, not that you're allowed to see *this* repo's
    findings and conflict debates — see app/services/access_control.py.
    Returns the Repository row so route handlers don't need a second
    lookup for it.
    """
    repository = session.get(Repository, _parse_repository_id(repository_id))
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    github = GithubClient()
    try:
        allowed = await user_can_access_repository(
            session, github, repository, github_user_id=int(user["sub"]), github_login=user["login"]
        )
    finally:
        await github.aclose()

    if not allowed:
        raise HTTPException(status_code=403, detail="You don't have access to this repository")
    return repository


async def require_review_job_access(
    review_job_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)
) -> ReviewJob:
    """Same authorization as require_repository_access, for the routes
    keyed by review_job_id instead of repository_id directly — resolves
    the review job's own repository and checks against that."""
    try:
        review_job_uuid = uuid.UUID(review_job_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Review job not found")

    review_job = session.get(ReviewJob, review_job_uuid)
    if review_job is None:
        raise HTTPException(status_code=404, detail="Review job not found")

    repository = session.get(Repository, review_job.repository_id)

    github = GithubClient()
    try:
        allowed = await user_can_access_repository(
            session, github, repository, github_user_id=int(user["sub"]), github_login=user["login"]
        )
    finally:
        await github.aclose()

    if not allowed:
        raise HTTPException(status_code=403, detail="You don't have access to this repository")
    return review_job


async def require_conflict_access(
    conflict_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)
) -> ConflictVerdict:
    """Same authorization as require_repository_access, for the routes
    keyed by conflict_id — resolves conflict -> review_job -> repository
    and checks against that."""
    try:
        conflict_uuid = uuid.UUID(conflict_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Conflict not found")

    conflict = session.get(ConflictVerdict, conflict_uuid)
    if conflict is None:
        raise HTTPException(status_code=404, detail="Conflict not found")

    review_job = session.get(ReviewJob, conflict.review_job_id)
    repository = session.get(Repository, review_job.repository_id)

    github = GithubClient()
    try:
        allowed = await user_can_access_repository(
            session, github, repository, github_user_id=int(user["sub"]), github_login=user["login"]
        )
    finally:
        await github.aclose()

    if not allowed:
        raise HTTPException(status_code=403, detail="You don't have access to this repository")
    return conflict


@router.get("/repositories")
async def list_repositories(user: dict = Depends(get_current_user), session=Depends(get_session)):
    return list_repository_summaries(session)


@router.get("/github/repos")
async def list_github_repos(user: dict = Depends(get_current_user), session=Depends(get_session)):
    """Repos the logged-in user's own GitHub token can see, for the "Add
    repository" picker — falls back to the deployment's shared GITHUB_TOKEN
    if they have no stored token yet (see
    app/services/repo_registration.py's module docstring)."""
    github = GithubClient()
    try:
        return await list_available_repos(session, github, github_user_id=int(user["sub"]))
    finally:
        await github.aclose()


class RepositoryCreate(BaseModel):
    github_repo_id: int
    owner: str
    name: str
    full_name: str


@router.post("/repositories")
async def add_repository(
    body: RepositoryCreate, user: dict = Depends(get_current_user), session=Depends(get_session)
):
    github = GithubClient()
    try:
        return await register_repository(
            session,
            github,
            github_repo_id=body.github_repo_id,
            owner=body.owner,
            name=body.name,
            full_name=body.full_name,
        )
    finally:
        await github.aclose()


@router.get("/repositories/{repository_id}/analytics")
async def get_analytics(
    repository_id: str,
    repository: Repository = Depends(require_repository_access),
    session=Depends(get_session),
):
    analytics = get_repository_analytics(session, repository.id)
    if analytics is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return analytics


@router.get("/repositories/{repository_id}/reviews")
async def get_repository_pr_history(
    repository_id: str,
    repository: Repository = Depends(require_repository_access),
    session=Depends(get_session),
):
    """Every distinct PR ever reviewed for this repo (one row per PR
    number, latest push wins), unlike the Overview page's "last review"
    which only ever shows the single most recent one across the whole
    repo — see app/services/dashboard.py's list_repository_pr_history.
    """
    return list_repository_pr_history(session, repository.id)


class ReviewVisibilityUpdate(BaseModel):
    hidden: bool


@router.put("/repositories/{repository_id}/reviews/{review_job_id}/visibility")
async def put_review_visibility(
    repository_id: str,
    review_job_id: str,
    body: ReviewVisibilityUpdate,
    repository: Repository = Depends(require_repository_access),
    session=Depends(get_session),
):
    """Hide/unhide a PR's review from history (post-launch) — a soft
    delete: sets ReviewJob.is_hidden, never removes rows. Reversible by
    calling this again with hidden=False.
    """
    try:
        review_job_uuid = uuid.UUID(review_job_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Review job not found")

    review_job = session.get(ReviewJob, review_job_uuid)
    if review_job is None or review_job.repository_id != repository.id:
        raise HTTPException(status_code=404, detail="Review job not found")

    set_review_job_hidden(session, review_job, body.hidden)
    return {"review_job_id": str(review_job.id), "is_hidden": review_job.is_hidden}


@router.get("/repositories/{repository_id}/preferences")
async def get_preferences(
    repository_id: str,
    repository: Repository = Depends(require_repository_access),
    session=Depends(get_session),
):
    preferences = get_repository_preferences(session, repository.id)
    if preferences is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return preferences


class PreferencesUpdate(BaseModel):
    category_weights: dict[str, float] | None = None
    severity_thresholds: dict[str, str] | None = None
    preference_summary: str | None = None


@router.put("/repositories/{repository_id}/preferences")
async def put_preferences(
    repository_id: str,
    body: PreferencesUpdate,
    repository: Repository = Depends(require_repository_access),
    session=Depends(get_session),
):
    try:
        preferences = update_repository_preferences(
            session,
            repository.id,
            category_weights=body.category_weights,
            severity_thresholds=body.severity_thresholds,
            preference_summary=body.preference_summary,
        )
    except InvalidPreferencesError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    if preferences is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return preferences


@router.get("/reviews/{review_job_id}")
async def get_review(
    review_job_id: str,
    review_job: ReviewJob = Depends(require_review_job_access),
    session=Depends(get_session),
):
    github = GithubClient()
    try:
        detail = await get_review_detail(session, github, review_job.id)
    finally:
        await github.aclose()

    if detail is None:
        raise HTTPException(status_code=404, detail="Review job not found")
    return detail


class ConflictResolution(BaseModel):
    choice: str  # "left" | "right" | "merged"
    patch_override: str | None = None


@router.post("/conflicts/{conflict_id}/resolve")
async def resolve_conflict(
    conflict_id: str,
    body: ConflictResolution,
    conflict: ConflictVerdict = Depends(require_conflict_access),
    session=Depends(get_session),
):
    """Human-override flow (post-launch): a maintainer's ruling on a
    conflict the judge escalated instead of confidently resolving on its
    own. Updates the DB immediately (app/services/conflict_override.py)
    and dispatches posting the ruling to GitHub as a background task —
    the request doesn't wait on a GitHub round-trip.
    """
    review_job = session.get(ReviewJob, conflict.review_job_id)
    try:
        updated = apply_human_override(
            session, conflict, review_job.repository_id, choice=body.choice, patch_override=body.patch_override
        )
    except ConflictOverrideError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    post_human_override_comment.apply_async(args=[str(updated.id), body.choice])

    return {
        "id": str(updated.id),
        "human_override_choice": updated.human_override_choice,
        "human_override_patch": updated.human_override_patch,
        "resolved_by_human_at": updated.resolved_by_human_at.isoformat() if updated.resolved_by_human_at else None,
    }
