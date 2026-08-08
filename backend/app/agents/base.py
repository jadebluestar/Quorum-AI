from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class FindingsObject:
    """The common shape every agent returns, regardless of which static
    tool or LLM produced it — see ARCHITECTURE.md §4.
    """

    agent_name: str  # "bug" | "security" | "performance" | "quality" | "test_coverage"
    category: str  # BUG | SECURITY | PERFORMANCE | QUALITY | TEST
    severity: str  # low | medium | high | critical
    confidence: float  # 0..1
    file_path: str
    line_start: int
    line_end: int
    title: str
    description: str
    cvss_score: float | None = None
    cwe_id: str | None = None
    impact_score: float | None = None
    complexity_score: float | None = None
    suggested_diff: str | None = None
    reasoning: str | None = None
    embedding: list[float] | None = None


@dataclass
class DraftStageResult:
    """Draft Detector (post-launch): the non-LLM half of one agent's
    analyze() for one context — everything that's deterministic (static
    tools) or at worst network-but-free (Security's NVD lookup), split out
    so it can run while a PR is still a GitHub draft, without ever calling
    the LLM. See app/services/draft_cache.py and each agent's
    run_draft_stage()/run_llm_stage() for how the two halves reconnect.
    """

    # What a draft-mode author sees immediately — exactly what analyze()
    # would return right now if the LLM stage were skipped for good,
    # per-agent (some agents include static findings in their final output,
    # some don't — see each agent's run_draft_stage() docstring).
    findings: list[FindingsObject]
    # Whether analyze() would go on to call the LLM at all — mirrors each
    # agent's own static-first-filter check. False means there is nothing
    # to cache for a later LLM pass; `llm_payload` is None in that case.
    llm_needed: bool
    # Everything run_llm_stage() needs to reproduce analyze()'s LLM-calling
    # half exactly, with nothing recomputed — a JSON-serializable dict (see
    # each agent's run_draft_stage()) so it can round-trip through Redis.
    llm_payload: dict | None = None


class BaseAgent(ABC):
    agent_name: str
    category: str

    @abstractmethod
    async def analyze(self, context: dict, change_intent: str | None = None) -> list[FindingsObject]:
        """context is the dict produced by ContextAssembler.assemble_context:
        file_path, patch_text, changed_lines, surrounding_context,
        surrounding_context_start_line, ast_annotations.

        change_intent (Context Oracle, post-launch) is the PR-wide "change
        intent" string extracted once per review from the PR's title/
        description (app/agents/context_oracle.py), or None for a PR with
        no useful title/description — see prompts.py's apply_change_intent().
        """
        ...


def llm_unavailable_finding(agent_name: str, category: str, context: dict) -> FindingsObject:
    """Weekend 12 graceful degradation: when an agent's LLM stage fails
    after LLMClient's own retries (app/core/llm_client.py), each agent
    catches the resulting LLMError and falls back to this low-confidence
    advisory finding instead of either crashing (pre-Weekend-12: the
    static-first filter already ran, static findings are real — only the
    LLM's *additional* reasoning is missing) or silently dropping the fact
    that the LLM stage didn't run at all.
    """
    start_line = context.get("surrounding_context_start_line", 1)
    return FindingsObject(
        agent_name=agent_name,
        category=category,
        severity="low",
        confidence=0.1,
        file_path=context["file_path"],
        line_start=start_line,
        line_end=start_line,
        title="LLM analysis unavailable for this chunk",
        description=(
            "The LLM reasoning stage failed after retries (see logs) — only this agent's "
            "static-analysis findings for this chunk are included; the LLM's additional "
            "reasoning/suggestions were not generated."
        ),
    )
