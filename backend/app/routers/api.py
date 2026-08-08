import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.auth import get_current_user
from app.core.github_client import GithubClient
from app.models.db import get_session
from app.services.dashboard import get_repository_analytics, get_review_detail, list_repository_summaries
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


@router.get("/repositories")
async def list_repositories(user: dict = Depends(get_current_user), session=Depends(get_session)):
    return list_repository_summaries(session)


@router.get("/github/repos")
async def list_github_repos(user: dict = Depends(get_current_user), session=Depends(get_session)):
    """Repos this deployment's GITHUB_TOKEN can see, for the "Add
    repository" picker — not the logged-in user's own GitHub identity's
    repos (see app/services/repo_registration.py's module docstring for
    why those are deliberately different things here)."""
    github = GithubClient()
    try:
        return await list_available_repos(session, github)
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
async def get_analytics(repository_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)):
    analytics = get_repository_analytics(session, _parse_repository_id(repository_id))
    if analytics is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return analytics


@router.get("/repositories/{repository_id}/preferences")
async def get_preferences(repository_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)):
    preferences = get_repository_preferences(session, _parse_repository_id(repository_id))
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
    user: dict = Depends(get_current_user),
    session=Depends(get_session),
):
    try:
        preferences = update_repository_preferences(
            session,
            _parse_repository_id(repository_id),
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
async def get_review(review_job_id: str, user: dict = Depends(get_current_user), session=Depends(get_session)):
    try:
        review_job_uuid = uuid.UUID(review_job_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Review job not found")

    github = GithubClient()
    try:
        detail = await get_review_detail(session, github, review_job_uuid)
    finally:
        await github.aclose()

    if detail is None:
        raise HTTPException(status_code=404, detail="Review job not found")
    return detail
