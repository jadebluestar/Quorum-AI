"""Draft Detector (post-launch): Redis storage for one draft PR's cached
static-analysis output, bridging the gap between "PR opened as a draft"
(app.agents.tasks.run_draft_static_pass) and "PR marked ready for review"
(app.agents.tasks.run_llm_stage_from_draft_cache).

What's cached, per review_job_id, is exactly what the LLM stage needs to
resume without recomputing anything static: the PR's raw diff (needed to
compute GitHub comment positions when posting) and, per agent, a list of
`{"context": <sub_context dict>, "llm_payload": <dict>}` pairs — one per
chunk that agent's run_draft_stage() decided actually needs an LLM call
(chunks with nothing found are simply absent, mirroring each agent's own
static-first filter).

Redis, not Postgres: this is exactly the kind of ephemeral working-state
Redis already holds for the LLM response cache (app/core/cache.py) — it
only needs to survive from "draft" to "ready for review", never gets
queried/joined against other data, and (unlike a Finding row) never has a
database id of its own.
"""

import json
import logging

import redis

from app.core.config import settings

logger = logging.getLogger("quorum.draft_cache")

_client: redis.Redis | None = None


def _get_client() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    return _client


def draft_pipeline_key(review_job_id: str) -> str:
    return f"draft_pipeline:{review_job_id}"


def store_draft_pipeline(review_job_id: str, *, raw_diff: str, per_agent: dict[str, list[dict]]) -> bool:
    """Best-effort write: a Redis outage shouldn't crash the draft static
    pass, it should just mean "ready for review" later falls back to a
    full re-run (see run_llm_stage_from_draft_cache's own fallback).
    Returns whether the write actually succeeded, so the caller can decide
    whether it's still safe to mark the job "draft" (see tasks.py)."""
    payload = {"raw_diff": raw_diff, "per_agent": per_agent}
    try:
        _get_client().set(draft_pipeline_key(review_job_id), json.dumps(payload), ex=settings.draft_cache_ttl_seconds)
        return True
    except redis.RedisError:
        logger.warning("draft pipeline cache write failed", extra={"review_job_id": review_job_id})
        return False


def load_draft_pipeline(review_job_id: str) -> dict | None:
    """None on a cache miss *or* a Redis outage — both mean the same thing
    to the caller: there's nothing to resume from, fall back to a full run."""
    try:
        raw = _get_client().get(draft_pipeline_key(review_job_id))
    except redis.RedisError:
        logger.warning("draft pipeline cache read failed, falling back to a full run", extra={"review_job_id": review_job_id})
        return None
    return json.loads(raw) if raw else None


def delete_draft_pipeline(review_job_id: str) -> None:
    try:
        _get_client().delete(draft_pipeline_key(review_job_id))
    except redis.RedisError:
        logger.warning("draft pipeline cache cleanup failed (harmless — TTL will expire it)", extra={"review_job_id": review_job_id})
