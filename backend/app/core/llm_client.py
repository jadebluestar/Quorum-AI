import asyncio
import json
import logging

import httpx

from app.core.config import settings

logger = logging.getLogger("quorum.llm")

INITIAL_BACKOFF_SECONDS = 1.0


class LLMError(Exception):
    """Raised when an LLM call fails after exhausting retries, or fails in
    a way retrying can't fix (bad request, auth error)."""


class LLMClient:
    """Async wrapper around a GPT-4o-mini chat completion call with JSON
    schema enforcement and exponential-backoff retry (see ARCHITECTURE.md §5).
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = 3,
        base_url: str | None = None,
    ):
        self.api_key = api_key or settings.openai_api_key
        self.model = model or settings.openai_model
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(base_url=base_url or settings.openai_base_url, timeout=30.0)

    async def complete_json(self, system_prompt: str, user_prompt: str) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        delay = INITIAL_BACKOFF_SECONDS
        last_exc: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response = await self._client.post("/chat/completions", headers=headers, json=payload)
                response.raise_for_status()
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                return json.loads(content)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status != 429 and status < 500:
                    # a definite client error (bad request, bad key, ...);
                    # retrying the identical request won't help.
                    raise LLMError(f"Non-retryable LLM error ({status}): {exc}") from exc
                last_exc = exc
            except (httpx.TransportError, json.JSONDecodeError, KeyError, IndexError) as exc:
                last_exc = exc

            if attempt < self.max_retries:
                logger.warning(
                    "LLM call failed, retrying", extra={"attempt": attempt, "max_retries": self.max_retries}
                )
                await asyncio.sleep(delay)
                delay *= 2

        raise LLMError(f"LLM call failed after {self.max_retries} attempts") from last_exc

    async def aclose(self) -> None:
        await self._client.aclose()
