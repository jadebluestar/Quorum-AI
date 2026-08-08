import hashlib
import json
import logging

import redis

from app.core.config import settings

logger = logging.getLogger("quorum.cache")

_client: redis.Redis | None = None


def _get_client() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    return _client


def cache_key_for_chunk(agent_name: str, code_chunk: str) -> str:
    """MD5-keyed cache key for one agent's LLM response on one code chunk.

    Namespaced by agent_name so different specialist agents analyzing the
    same code (e.g. bug vs security, Weekend 5+) never share a cache entry.
    """
    digest = hashlib.md5(code_chunk.encode()).hexdigest()
    return f"llm_response:{agent_name}:{digest}"


def get_cached_response(key: str) -> dict | None:
    """Best-effort cache read: a Redis outage should degrade to "always call
    the LLM", never crash the review pipeline.
    """
    try:
        raw = _get_client().get(key)
    except redis.RedisError:
        logger.warning("cache read failed, falling back to LLM call", extra={"key": key})
        return None
    return json.loads(raw) if raw else None


def set_cached_response(key: str, value: dict, ttl_seconds: int | None = None) -> None:
    try:
        _get_client().set(key, json.dumps(value), ex=ttl_seconds or settings.cache_ttl_seconds)
    except redis.RedisError:
        logger.warning("cache write failed", extra={"key": key})
