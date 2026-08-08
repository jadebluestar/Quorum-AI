import logging

from app.agents.base import BaseAgent, DraftStageResult, FindingsObject, llm_unavailable_finding
from app.agents.prompts import BUG_AGENT_SYSTEM_PROMPT, apply_change_intent, build_bug_agent_user_prompt
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError
from app.services.semgrep_runner import run_semgrep

logger = logging.getLogger("quorum.agents.bug")

_SEVERITY_MAP = {"INFO": "low", "WARNING": "medium", "ERROR": "high"}


def _map_severity(semgrep_severity: str) -> str:
    return _SEVERITY_MAP.get(semgrep_severity, "medium")


class BugAgentV0(BaseAgent):
    agent_name = "bug"
    category = "BUG"

    def __init__(self, llm_client: LLMClient | None = None):
        # Injectable so static-stage-only tests never need to touch this,
        # and so the LLM stage's tests can supply a stub instead of a real
        # OPENAI_API_KEY / network access.
        self.llm_client = llm_client

    def _semgrep_results(self, context: dict) -> list[dict]:
        return run_semgrep(context["surrounding_context"], filename_hint=context["file_path"])

    def run_static_stage(self, context: dict) -> list[FindingsObject]:
        """Semgrep-only stage: deterministic, no LLM call involved. This is
        the Weekend 3 Saturday deliverable; `analyze()` (Sunday) layers an
        LLM reasoning stage on top of these same results.
        """
        start_line = context.get("surrounding_context_start_line", 1)
        findings = []

        for result in self._semgrep_results(context):
            local_start = result["start"]["line"]
            local_end = result["end"]["line"]
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=_map_severity(result["extra"].get("severity", "WARNING")),
                    confidence=0.6,
                    file_path=context["file_path"],
                    line_start=start_line + local_start - 1,
                    line_end=start_line + local_end - 1,
                    title=result["check_id"].rsplit(".", 1)[-1],
                    description=result["extra"].get("message", ""),
                )
            )

        return findings

    async def run_draft_stage(self, context: dict) -> DraftStageResult:
        """Draft Detector (post-launch): Semgrep only, no LLM/network call —
        the exact static-first-filter check analyze() uses to decide
        whether it would call the LLM at all. bug_agent's final analyze()
        output has always been LLM-only (see run_llm_stage()'s docstring),
        so this stage's visible `findings` stays empty either way — a
        draft's early signal from this agent is "will there be a finding
        here at all" (llm_needed), not the Semgrep hits themselves.
        """
        semgrep_results = self._semgrep_results(context)
        if not semgrep_results:
            return DraftStageResult(findings=[], llm_needed=False)
        return DraftStageResult(findings=[], llm_needed=True, llm_payload={"semgrep_results": semgrep_results})

    async def run_llm_stage(
        self, context: dict, llm_payload: dict, change_intent: str | None = None
    ) -> list[FindingsObject]:
        """The LLM half of analyze(), parameterized on a cached llm_payload
        (from run_draft_stage()) instead of recomputing Semgrep results —
        shared by analyze() itself (cold path, below) and the Draft
        Detector's resume-from-cache path (app/orchestrator/graph.py).

        `change_intent` (Context Oracle, post-launch) is folded into the
        cache key alongside the code chunk itself — the same chunk can
        legitimately get a different LLM response depending on the PR's
        stated intent (see prompts.py's apply_change_intent()), so a cache
        key that ignored it could serve a stale, wrongly-intent-scoped
        response for a different PR that happens to touch the same code.
        """
        semgrep_results = llm_payload["semgrep_results"]
        cache_key = cache_key_for_chunk(self.agent_name, f"{context['surrounding_context']}|intent={change_intent or ''}")
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            response = cached_response
        else:
            self.llm_client = self.llm_client or LLMClient()
            user_prompt = build_bug_agent_user_prompt(context, semgrep_results)
            system_prompt = apply_change_intent(BUG_AGENT_SYSTEM_PROMPT, change_intent)
            try:
                response = await self.llm_client.complete_json(system_prompt, user_prompt)
            except LLMError:
                logger.warning("LLM call failed after retries, degrading gracefully", exc_info=True)
                return [llm_unavailable_finding(self.agent_name, self.category, context)]
            set_cached_response(cache_key, response)

        findings = []
        for raw in response.get("findings", []):
            line_start = int(raw.get("line_start", 1))
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=raw.get("severity", "medium"),
                    confidence=float(raw.get("confidence", 0.5)),
                    # Trust context, not the LLM's echo — see
                    # test_coverage_agent.py's fuller comment / ARCHITECTURE.md §5p.
                    file_path=context["file_path"],
                    line_start=line_start,
                    line_end=int(raw.get("line_end", line_start)),
                    title=raw.get("title", "Untitled finding"),
                    description=raw.get("description", ""),
                    suggested_diff=raw.get("suggested_diff"),
                    reasoning=raw.get("reasoning"),
                )
            )

        return findings

    async def analyze(self, context: dict, change_intent: str | None = None) -> list[FindingsObject]:
        """Full pipeline: static Semgrep results feed an LLM reasoning stage
        (see ARCHITECTURE.md §5 for the prompt template) whose JSON response
        is the agent's final output.

        Static-first filter (Weekend 4 cost control): when Semgrep reports
        zero findings, the LLM call is skipped entirely rather than asking
        it to find something from a clean static pass — this is BugAgentV0's
        only static tool for now; Weekend 5 layers Bandit in for the
        Security agent the same way. Implemented as run_draft_stage() +
        run_llm_stage() so the Draft Detector can run the first half ahead
        of time and the second half later without duplicating either.

        `change_intent` (Context Oracle, post-launch) is the PR-wide
        "change intent" string, or None for a PR with no useful
        title/description — see prompts.py's apply_change_intent().
        """
        draft_result = await self.run_draft_stage(context)
        if not draft_result.llm_needed:
            return draft_result.findings
        return await self.run_llm_stage(context, draft_result.llm_payload, change_intent)
