import logging

from app.agents.prompts import CONTEXT_ORACLE_SYSTEM_PROMPT, build_context_oracle_user_prompt
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError

logger = logging.getLogger("quorum.agents.context_oracle")


class ContextOracle:
    """Context Oracle (post-launch): extracts a short "change intent" (e.g.
    "Fix auth", "Refactor logging", "Remove legacy code") from a PR's
    title/description — one LLM call per review, not per agent or per
    chunk, since the PR's overall intent doesn't vary per file. The result
    prefixes every specialist agent's system prompt (see prompts.py's
    apply_change_intent()), so an agent can tell a deliberate, in-scope
    change apart from an actual mistake — e.g. not flagging an
    intentionally removed function as a "breaking change" when the PR's
    own stated intent is to remove legacy code.
    """

    def __init__(self, llm_client: LLMClient | None = None):
        # Injectable for the same reason as every other agent: tests supply
        # a stub instead of needing a real OPENAI_API_KEY.
        self.llm_client = llm_client

    async def extract_change_intent(self, pr_title: str | None, pr_description: str | None) -> str | None:
        """None if there's nothing to work with (no title or description),
        or if the LLM call fails after retries — both degrade to "no
        intent available", which apply_change_intent() treats as a no-op,
        so a PR with no useful metadata just gets today's unprefixed
        prompts rather than blocking the review.
        """
        if not pr_title and not pr_description:
            return None

        cache_key = cache_key_for_chunk("context_oracle", f"{pr_title or ''}\n{pr_description or ''}")
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            return cached_response.get("change_intent")

        self.llm_client = self.llm_client or LLMClient()
        user_prompt = build_context_oracle_user_prompt(pr_title, pr_description)
        try:
            response = await self.llm_client.complete_json(CONTEXT_ORACLE_SYSTEM_PROMPT, user_prompt)
        except LLMError:
            logger.warning("Context Oracle LLM call failed after retries, continuing without a change intent", exc_info=True)
            return None
        set_cached_response(cache_key, response)
        return response.get("change_intent")
