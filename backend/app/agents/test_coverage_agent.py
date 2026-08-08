import logging
from dataclasses import asdict

from app.agents.base import BaseAgent, DraftStageResult, FindingsObject, llm_unavailable_finding
from app.agents.prompts import (
    TEST_COVERAGE_AGENT_SYSTEM_PROMPT,
    apply_change_intent,
    build_test_coverage_agent_user_prompt,
)
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError
from app.services.assertion_quality import AssertionIssue, check_assertion_quality
from app.services.impact import compute_impact_score
from app.services.test_file_detector import is_test_file

logger = logging.getLogger("quorum.agents.test_coverage")

_ASSERTION_ISSUE_SEVERITY = {
    "no_assertions": "high",
    "assert_true_true": "medium",
    "tautological_assert": "medium",
}


class TestCoverageAgent(BaseAgent):
    __test__ = False  # not a pytest test class — pytest's collector matches on the "Test" prefix
    agent_name = "test_coverage"
    category = "TEST"

    def __init__(self, llm_client: LLMClient | None = None, known_test_names: frozenset[str] = frozenset()):
        self.llm_client = llm_client
        # Precomputed once per review job (see app/services/pytest_collector.py
        # and its call site in app/agents/tasks.py) by running `pytest
        # --collect-only` over every test-file context in the same PR — this
        # agent's per-chunk analyze() only ever *reads* this set, it never
        # runs pytest itself, so it stays a plain per-context BaseAgent like
        # the other four.
        self.known_test_names = known_test_names

    def _assertion_issues(self, context: dict) -> list[AssertionIssue]:
        return check_assertion_quality(context["surrounding_context"])

    def _is_tested(self, function_name: str) -> bool:
        return any(function_name in test_name for test_name in self.known_test_names)

    def _untested_functions(self, context: dict) -> list[dict]:
        untested = []
        for annotation in context.get("ast_annotations") or []:
            name = annotation["name"]
            if name.startswith("test") or name.startswith("_") or name == "<anonymous>":
                continue
            if not self._is_tested(name):
                untested.append(annotation)
        return untested

    def _static_findings(self, context: dict) -> list[FindingsObject]:
        findings = []

        if is_test_file(context["file_path"], context["surrounding_context"]):
            start_line = context.get("surrounding_context_start_line", 1)
            for issue in self._assertion_issues(context):
                severity = _ASSERTION_ISSUE_SEVERITY.get(issue.kind, "medium")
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
        else:
            # ast_annotations' start_line/end_line are already absolute file
            # line numbers (see app/services/context_assembler.py) — unlike
            # Bandit/pylint/radon findings above, no surrounding_context_start_line
            # offset is needed here.
            for annotation in self._untested_functions(context):
                severity = "medium"
                confidence = 0.5  # name-matching against collected tests is a coarse heuristic
                findings.append(
                    FindingsObject(
                        agent_name=self.agent_name,
                        category=self.category,
                        severity=severity,
                        confidence=confidence,
                        file_path=context["file_path"],
                        line_start=annotation["start_line"],
                        line_end=annotation["end_line"],
                        title="untested changed function",
                        description=(
                            f"No collected test name references '{annotation['name']}' by name in this PR."
                        ),
                        impact_score=compute_impact_score(severity, confidence),
                    )
                )

        return findings

    def run_static_stage(self, context: dict) -> list[FindingsObject]:
        """Assertion-quality checks (on test-file contexts) + untested-
        changed-function detection (on source contexts, via the PR-wide
        `known_test_names` set): deterministic, no LLM call involved.
        """
        return self._static_findings(context)

    async def run_draft_stage(self, context: dict) -> DraftStageResult:
        """Draft Detector (post-launch): assertion-quality + untested-
        changed-function checks only, no LLM call. These static findings
        are already complete/postable on their own (same rationale as the
        other Weekend 5-7 agents) — a draft author sees them immediately;
        only the LLM's judgement of which candidates matter waits for
        "ready for review".
        """
        static_findings = self._static_findings(context)

        if not static_findings:
            return DraftStageResult(findings=[], llm_needed=False)

        coverage_payload = [
            {"title": f.title, "description": f.description, "line": f.line_start} for f in static_findings
        ]
        return DraftStageResult(
            findings=static_findings,
            llm_needed=True,
            llm_payload={
                "static_findings": [asdict(f) for f in static_findings],
                "coverage_payload": coverage_payload,
            },
        )

    async def run_llm_stage(
        self, context: dict, llm_payload: dict, change_intent: str | None = None
    ) -> list[FindingsObject]:
        """The LLM half of analyze(), parameterized on a cached llm_payload
        (from run_draft_stage()) instead of recomputing static findings —
        shared by analyze() itself (cold path, below) and the Draft
        Detector's resume-from-cache path (app/orchestrator/graph.py).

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
            user_prompt = build_test_coverage_agent_user_prompt(context, llm_payload["coverage_payload"])
            system_prompt = apply_change_intent(TEST_COVERAGE_AGENT_SYSTEM_PROMPT, change_intent)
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
                    # context["file_path"] always wins, never the LLM's own
                    # echo: this call is already scoped to exactly one file,
                    # so there's no legitimate case where the model's value
                    # should differ — and it's been observed copying a
                    # scratch/temp path out of embedded static-tool JSON in
                    # its own prompt instead (see ARCHITECTURE.md §5p).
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
        """Full pipeline: static findings are emitted directly (same
        rationale as the other Weekend 5-7 agents) and fed to an LLM stage
        that can judge which candidates are worth a reviewer's attention.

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
