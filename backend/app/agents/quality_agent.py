import logging
from dataclasses import asdict

from app.agents.base import BaseAgent, DraftStageResult, FindingsObject, llm_unavailable_finding
from app.agents.prompts import QUALITY_AGENT_SYSTEM_PROMPT, apply_change_intent, build_quality_agent_user_prompt
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError
from app.services.impact import compute_impact_score
from app.services.jscpd_runner import run_jscpd
from app.services.pylint_runner import run_pylint
from app.services.solid_ast_visitor import SolidIssue, analyze_solid_violations

logger = logging.getLogger("quorum.agents.quality")

_PYLINT_TYPE_SEVERITY = {"error": "high", "warning": "medium", "refactor": "medium", "convention": "low"}
_SOLID_ISSUE_SEVERITY = {"god_class": "high", "long_function": "medium", "deep_nesting": "medium"}


class CodeQualityAgent(BaseAgent):
    agent_name = "quality"
    category = "QUALITY"

    def __init__(self, llm_client: LLMClient | None = None):
        self.llm_client = llm_client

    def _pylint_results(self, context: dict) -> list[dict]:
        return run_pylint(context["surrounding_context"], filename_hint=context["file_path"])

    def _clone_matches(self, context: dict) -> list[dict]:
        return run_jscpd(context["surrounding_context"], filename_hint=context["file_path"])

    def _solid_issues(self, context: dict) -> list[SolidIssue]:
        return analyze_solid_violations(context["surrounding_context"])

    def _static_findings(
        self,
        context: dict,
        pylint_results: list[dict],
        clone_matches: list[dict],
        solid_issues: list[SolidIssue],
    ) -> list[FindingsObject]:
        start_line = context.get("surrounding_context_start_line", 1)
        findings = []

        for result in pylint_results:
            severity = _PYLINT_TYPE_SEVERITY.get(result.get("type"), "low")
            confidence = 0.6
            line = result.get("line", 1)
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=severity,
                    confidence=confidence,
                    file_path=context["file_path"],
                    line_start=start_line + line - 1,
                    line_end=start_line + (result.get("endLine") or line) - 1,
                    title=result.get("symbol", "pylint finding"),
                    description=result.get("message", ""),
                    impact_score=compute_impact_score(severity, confidence),
                )
            )

        for clone in clone_matches:
            severity = "medium"
            confidence = 0.6
            first = clone.get("firstFile", {})
            second = clone.get("secondFile", {})
            first_start = first.get("startLoc", {}).get("line", 1)
            first_end = first.get("endLoc", {}).get("line", first_start)
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=severity,
                    confidence=confidence,
                    file_path=context["file_path"],
                    line_start=start_line + first_start - 1,
                    line_end=start_line + first_end - 1,
                    title="duplicated code block",
                    description=(
                        f"{clone.get('lines', 0)}-line clone of lines "
                        f"{second.get('startLoc', {}).get('line')}-{second.get('endLoc', {}).get('line')} "
                        "in the same snippet."
                    ),
                    impact_score=compute_impact_score(severity, confidence),
                )
            )

        for issue in solid_issues:
            severity = _SOLID_ISSUE_SEVERITY.get(issue.kind, "medium")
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
        """pylint (curated subset) + jscpd + the SOLID AST visitor:
        deterministic, no LLM call involved. Mirrors BugAgentV0's
        Semgrep-only stage.
        """
        return self._static_findings(
            context,
            self._pylint_results(context),
            self._clone_matches(context),
            self._solid_issues(context),
        )

    async def run_draft_stage(self, context: dict) -> DraftStageResult:
        """Draft Detector (post-launch): pylint + jscpd + SOLID AST pass
        only, no LLM/network call. These static findings are already
        complete/postable on their own (same rationale as SecurityAgentV0)
        — a draft author sees them immediately; only the LLM's additional
        reasoning/dismissals wait for "ready for review".
        """
        pylint_results = self._pylint_results(context)
        clone_matches = self._clone_matches(context)
        solid_issues = self._solid_issues(context)
        static_findings = self._static_findings(context, pylint_results, clone_matches, solid_issues)

        if not static_findings:
            return DraftStageResult(findings=[], llm_needed=False)

        solid_payload = [{"kind": i.kind, "line": i.line, "message": i.message} for i in solid_issues]
        return DraftStageResult(
            findings=static_findings,
            llm_needed=True,
            llm_payload={
                "static_findings": [asdict(f) for f in static_findings],
                "pylint_results": pylint_results,
                "clone_matches": clone_matches,
                "solid_payload": solid_payload,
            },
        )

    async def run_llm_stage(
        self, context: dict, llm_payload: dict, change_intent: str | None = None
    ) -> list[FindingsObject]:
        """The LLM half of analyze(), parameterized on a cached llm_payload
        (from run_draft_stage()) instead of recomputing pylint/jscpd/SOLID
        results — shared by analyze() itself (cold path, below) and the
        Draft Detector's resume-from-cache path (app/orchestrator/graph.py).

        `change_intent` (Context Oracle, post-launch) is folded into the
        cache key alongside the code chunk — see bug_agent.py's
        run_llm_stage() for why a cache key that ignored it would risk
        serving a stale, wrongly-intent-scoped response.
        """
        static_findings = [FindingsObject(**d) for d in llm_payload["static_findings"]]

        cache_key = cache_key_for_chunk(self.agent_name, f"{context['surrounding_context']}|intent={change_intent or ''}")
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            response = cached_response
        else:
            self.llm_client = self.llm_client or LLMClient()
            user_prompt = build_quality_agent_user_prompt(
                context, llm_payload["pylint_results"], llm_payload["clone_matches"], llm_payload["solid_payload"]
            )
            system_prompt = apply_change_intent(QUALITY_AGENT_SYSTEM_PROMPT, change_intent)
            try:
                response = await self.llm_client.complete_json(system_prompt, user_prompt)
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

    async def analyze(self, context: dict, change_intent: str | None = None) -> list[FindingsObject]:
        """Full pipeline: static findings (pylint + jscpd + SOLID AST pass)
        are emitted directly — same rationale as SecurityAgentV0 and
        PerformanceAgentV0 — and fed to an LLM stage that can add
        reasoning/dismiss a weak candidate.

        Static-first filter (Weekend 4/7 cost control): the LLM call is
        skipped when static analysis found nothing at all. Implemented as
        run_draft_stage() + run_llm_stage() so the Draft Detector can run
        the first half ahead of time and the second half later without
        duplicating either.

        `change_intent` (Context Oracle, post-launch): see prompts.py's
        apply_change_intent().
        """
        draft_result = await self.run_draft_stage(context)
        if not draft_result.llm_needed:
            return draft_result.findings
        return await self.run_llm_stage(context, draft_result.llm_payload, change_intent)
