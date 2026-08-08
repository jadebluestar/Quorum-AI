import logging

from app.agents.base import BaseAgent, FindingsObject, llm_unavailable_finding
from app.agents.prompts import PERFORMANCE_AGENT_SYSTEM_PROMPT, build_performance_agent_user_prompt
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError
from app.services.framework_detector import detect_framework
from app.services.impact import compute_impact_score
from app.services.perf_ast_visitor import PerfIssue, analyze_performance_patterns
from app.services.radon_runner import ComplexityResult, analyze_complexity, analyze_maintainability

logger = logging.getLogger("quorum.agents.performance")

# radon's own letter grades (A best .. F worst); C and below is where a
# function's complexity is worth a reviewer's attention.
_FLAGGED_CC_RANKS = {"C": "low", "D": "medium", "E": "high", "F": "critical"}
_FLAGGED_MI_RANKS = {"C": "medium"}  # radon MI: A/B fine, C is genuinely hard to maintain

_PERF_ISSUE_SEVERITY = {
    "nested_loop": "medium",
    "list_comp_in_loop": "low",
    "recomputed_loop_condition": "low",
    "n_plus_one_query": "high",
    "blocking_call_in_async": "high",
}


class PerformanceAgentV0(BaseAgent):
    agent_name = "performance"
    category = "PERFORMANCE"

    def __init__(self, llm_client: LLMClient | None = None):
        self.llm_client = llm_client

    def _complexity_results(self, context: dict) -> list[ComplexityResult]:
        return analyze_complexity(context["surrounding_context"])

    def _maintainability(self, context: dict) -> tuple[float, str] | None:
        return analyze_maintainability(context["surrounding_context"])

    def _perf_issues(self, context: dict) -> list[PerfIssue]:
        return analyze_performance_patterns(context["surrounding_context"])

    def _static_findings(
        self,
        context: dict,
        complexity_results: list[ComplexityResult],
        maintainability: tuple[float, str] | None,
        perf_issues: list[PerfIssue],
    ) -> list[FindingsObject]:
        start_line = context.get("surrounding_context_start_line", 1)
        findings = []

        for block in complexity_results:
            severity = _FLAGGED_CC_RANKS.get(block.rank)
            if severity is None:
                continue
            confidence = 0.6
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=severity,
                    confidence=confidence,
                    file_path=context["file_path"],
                    line_start=start_line + block.line_start - 1,
                    line_end=start_line + block.line_end - 1,
                    title=f"High cyclomatic complexity in '{block.name}' ({block.complexity}, rank {block.rank})",
                    description=(
                        f"radon measured cyclomatic complexity {block.complexity} (rank {block.rank}) "
                        f"for '{block.name}' — consider splitting into smaller functions."
                    ),
                    complexity_score=float(block.complexity),
                    impact_score=compute_impact_score(severity, confidence, float(block.complexity)),
                )
            )

        if maintainability is not None:
            mi_value, mi_rank_letter = maintainability
            severity = _FLAGGED_MI_RANKS.get(mi_rank_letter)
            if severity is not None:
                confidence = 0.5  # MI is computed over the whole snippet, not one function — coarser signal
                findings.append(
                    FindingsObject(
                        agent_name=self.agent_name,
                        category=self.category,
                        severity=severity,
                        confidence=confidence,
                        file_path=context["file_path"],
                        line_start=start_line,
                        line_end=start_line + len(context["surrounding_context"].splitlines()) - 1,
                        title=f"Low maintainability index ({mi_value:.1f}, rank {mi_rank_letter})",
                        description=f"radon's maintainability index for this snippet is {mi_value:.1f} (rank {mi_rank_letter}).",
                        impact_score=compute_impact_score(severity, confidence),
                    )
                )

        for issue in perf_issues:
            severity = _PERF_ISSUE_SEVERITY.get(issue.kind, "low")
            confidence = 0.6
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=severity,
                    confidence=confidence,
                    file_path=context["file_path"],
                    line_start=start_line + issue.line - 1,
                    line_end=start_line + issue.line - 1,
                    title=issue.kind.replace("_", " "),
                    description=issue.message,
                    impact_score=compute_impact_score(severity, confidence),
                )
            )

        return findings

    def run_static_stage(self, context: dict) -> list[FindingsObject]:
        """radon (complexity + maintainability) + the AST anti-pattern
        visitor: deterministic, no LLM call involved. Mirrors BugAgentV0's
        Semgrep-only stage.
        """
        return self._static_findings(
            context,
            self._complexity_results(context),
            self._maintainability(context),
            self._perf_issues(context),
        )

    async def analyze(self, context: dict) -> list[FindingsObject]:
        """Full pipeline: static findings (radon + AST heuristics) are
        emitted directly — same rationale as SecurityAgentV0, they're
        complete findings on their own — *and* fed to an LLM stage that can
        dismiss a weak static candidate or add reasoning/suggested fixes a
        static pass can't produce, with framework detection injected as
        prompt context.

        Static-first filter (Weekend 4/6 cost control): the LLM call is
        skipped when static analysis found nothing at all.
        """
        complexity_results = self._complexity_results(context)
        maintainability = self._maintainability(context)
        perf_issues = self._perf_issues(context)
        static_findings = self._static_findings(context, complexity_results, maintainability, perf_issues)

        if not static_findings:
            return []

        cache_key = cache_key_for_chunk(self.agent_name, context["surrounding_context"])
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            response = cached_response
        else:
            self.llm_client = self.llm_client or LLMClient()
            framework = detect_framework(context["surrounding_context"])
            complexity_payload = [
                {"name": b.name, "complexity": b.complexity, "rank": b.rank} for b in complexity_results
            ]
            perf_issues_payload = [{"kind": i.kind, "line": i.line, "message": i.message} for i in perf_issues]
            user_prompt = build_performance_agent_user_prompt(
                context, complexity_payload, maintainability, perf_issues_payload, framework
            )
            try:
                response = await self.llm_client.complete_json(PERFORMANCE_AGENT_SYSTEM_PROMPT, user_prompt)
            except LLMError:
                logger.warning("LLM call failed after retries, degrading gracefully", exc_info=True)
                return static_findings + [llm_unavailable_finding(self.agent_name, self.category, context)]
            set_cached_response(cache_key, response)

        llm_findings = []
        for raw in response.get("findings", []):
            line_start = int(raw.get("line_start", 1))
            severity = raw.get("severity", "medium")
            confidence = float(raw.get("confidence", 0.5))
            llm_findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=severity,
                    confidence=confidence,
                    # Trust context, not the LLM's echo — see
                    # test_coverage_agent.py's fuller comment / ARCHITECTURE.md §5p.
                    file_path=context["file_path"],
                    line_start=line_start,
                    line_end=int(raw.get("line_end", line_start)),
                    title=raw.get("title", "Untitled finding"),
                    description=raw.get("description", ""),
                    suggested_diff=raw.get("suggested_diff"),
                    reasoning=raw.get("reasoning"),
                    impact_score=compute_impact_score(severity, confidence),
                )
            )

        return static_findings + llm_findings
