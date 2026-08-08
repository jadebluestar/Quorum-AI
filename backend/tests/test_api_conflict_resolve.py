import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.auth import create_access_token
from app.main import app
from app.models.db import SessionLocal
from app.models.models import ConflictVerdict, Finding, Repository, ReviewJob, ReviewSignal
from app.services.ingestion import enqueue_review_job, upsert_repository

client = TestClient(app)

TEST_GITHUB_REPO_ID = 999_000_160
TEST_OWNER = "quorum-test"
TEST_REPO = "api-conflict-resolve"


def _auth_headers():
    token = create_access_token(github_user_id=1, login="maintainer", avatar_url=None)
    return {"Authorization": f"Bearer {token}"}


async def _always_allowed(*args, **kwargs) -> bool:
    return True


async def _never_allowed(*args, **kwargs) -> bool:
    return False


@pytest.fixture(autouse=True)
def _allow_all_repository_access(monkeypatch):
    monkeypatch.setattr("app.routers.api.user_can_access_repository", _always_allowed)


class StubTaskDispatcher:
    def __init__(self):
        self.calls = []

    def apply_async(self, args=None, queue=None, **kwargs):
        self.calls.append({"args": args, "queue": queue})


@pytest.fixture(autouse=True)
def _stub_override_comment_dispatch(monkeypatch):
    dispatcher = StubTaskDispatcher()
    monkeypatch.setattr("app.routers.api.post_human_override_comment", dispatcher)
    return dispatcher


@pytest.fixture
def escalated_conflict():
    session = SessionLocal()
    repository = upsert_repository(
        session, github_repo_id=TEST_GITHUB_REPO_ID, owner=TEST_OWNER, name=TEST_REPO,
        full_name=f"{TEST_OWNER}/{TEST_REPO}", webhook_secret="test-secret",
    )
    job = enqueue_review_job(
        session, repository_id=repository.id, pr_number=1, pr_title="t", head_sha="sha-1", base_sha="base",
    )
    finding_a = Finding(
        review_job_id=job.id, agent_name="security", category="SECURITY", severity="high", confidence=0.7,
        file_path="a.py", line_start=10, line_end=10, title="a", description="d", status="escalated",
        suggested_diff="left original suggestion",
    )
    finding_b = Finding(
        review_job_id=job.id, agent_name="performance", category="PERFORMANCE", severity="medium", confidence=0.6,
        file_path="a.py", line_start=10, line_end=10, title="b", description="d", status="escalated",
        suggested_diff="right original suggestion",
    )
    session.add_all([finding_a, finding_b])
    session.commit()
    session.refresh(finding_a)
    session.refresh(finding_b)

    conflict = ConflictVerdict(
        review_job_id=job.id, finding_a_id=finding_a.id, finding_b_id=finding_b.id,
        winning_agent=None, confidence=0.3, trade_off_summary="unclear", escalate_to_human=True,
        debate_log=[{}, {}, {}],
    )
    session.add(conflict)
    session.commit()
    session.refresh(conflict)
    session.refresh(repository)
    session.close()

    yield repository, conflict

    cleanup = SessionLocal()
    cleanup.execute(delete(ReviewSignal).where(ReviewSignal.repository_id == repository.id))
    cleanup.execute(delete(ConflictVerdict).where(ConflictVerdict.review_job_id == job.id))
    cleanup.execute(delete(Finding).where(Finding.review_job_id == job.id))
    cleanup.execute(delete(ReviewJob).where(ReviewJob.id == job.id))
    cleanup.execute(delete(Repository).where(Repository.github_repo_id == TEST_GITHUB_REPO_ID))
    cleanup.commit()
    cleanup.close()


def test_resolve_requires_auth(escalated_conflict):
    _, conflict = escalated_conflict
    response = client.post(f"/api/conflicts/{conflict.id}/resolve", json={"choice": "left"})
    assert response.status_code == 401


def test_resolve_403s_when_the_user_cannot_access_the_repository(escalated_conflict, monkeypatch):
    monkeypatch.setattr("app.routers.api.user_can_access_repository", _never_allowed)
    _, conflict = escalated_conflict

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "left"}
    )

    assert response.status_code == 403


def test_resolve_404s_for_an_unknown_conflict():
    response = client.post(
        "/api/conflicts/00000000-0000-0000-0000-000000000000/resolve",
        headers=_auth_headers(),
        json={"choice": "left"},
    )
    assert response.status_code == 404


def test_resolve_left_choice_returns_200_and_updates_the_conflict(escalated_conflict, _stub_override_comment_dispatch):
    _, conflict = escalated_conflict

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "left"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(conflict.id)
    assert body["human_override_choice"] == "left"
    assert body["resolved_by_human_at"] is not None


def test_resolve_dispatches_the_post_human_override_comment_task(escalated_conflict, _stub_override_comment_dispatch):
    _, conflict = escalated_conflict

    client.post(f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "right"})

    assert len(_stub_override_comment_dispatch.calls) == 1
    assert _stub_override_comment_dispatch.calls[0]["args"] == [str(conflict.id), "right"]


def test_resolve_409s_for_an_invalid_choice(escalated_conflict):
    _, conflict = escalated_conflict

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "top"}
    )

    assert response.status_code == 409


def test_resolve_409s_when_already_overridden(escalated_conflict, _stub_override_comment_dispatch):
    _, conflict = escalated_conflict
    client.post(f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "left"})

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "right"}
    )

    assert response.status_code == 409


def test_resolve_409s_for_a_conflict_that_was_never_escalated(escalated_conflict):
    repository, conflict = escalated_conflict
    session = SessionLocal()
    row = session.get(ConflictVerdict, conflict.id)
    row.escalate_to_human = False
    session.commit()
    session.close()

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve", headers=_auth_headers(), json={"choice": "left"}
    )

    assert response.status_code == 409


def test_resolve_merged_choice_accepts_a_patch_override(escalated_conflict, _stub_override_comment_dispatch):
    _, conflict = escalated_conflict

    response = client.post(
        f"/api/conflicts/{conflict.id}/resolve",
        headers=_auth_headers(),
        json={"choice": "merged", "patch_override": "hand-typed merge"},
    )

    assert response.status_code == 200
    assert response.json()["human_override_patch"] == "hand-typed merge"
