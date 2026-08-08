import logging
from dataclasses import asdict

from app.agents.base import BaseAgent, DraftStageResult, FindingsObject, llm_unavailable_finding
from app.agents.prompts import SECURITY_AGENT_SYSTEM_PROMPT, apply_change_intent, build_security_agent_user_prompt
from app.core.cache import cache_key_for_chunk, get_cached_response, set_cached_response
from app.core.llm_client import LLMClient, LLMError
from app.core.nvd_client import NVDClient
from app.services.bandit_runner import run_bandit
from app.services.cvss import score_bandit_finding, score_secret_finding
from app.services.deterministic_fixes import generate_deterministic_fix
from app.services.import_extractor import extract_new_imports
from app.services.secrets_detector import SecretMatch, detect_secrets

logger = logging.getLogger("quorum.agents.security")

_SEVERITY_MAP = {"LOW": "low", "MEDIUM": "medium", "HIGH": "high"}
_VALID_SEVERITIES = {"low", "medium", "high", "critical"}


def _finding_from_cve(vulnerability: dict, package_name: str, file_path: str, fallback_line: int) -> FindingsObject | None:
    """Parse one entry of the NVD CVE 2.0 API's `vulnerabilities` array (see
    https://nvd.nist.gov/developers/vulnerabilities) into a FindingsObject.
    Returns None for a malformed entry rather than raising — a lookup
    hiccup shouldn't crash the whole security pass.
    """
    cve = vulnerability.get("cve", {})
    cve_id = cve.get("id")
    if not cve_id:
        return None

    description = next(
        (d["value"] for d in cve.get("descriptions", []) if d.get("lang") == "en"), ""
    )

    cvss_score = None
    severity = "medium"
    metrics = cve.get("metrics", {})
    for metric_key in ("cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
        entries = metrics.get(metric_key)
        if entries:
            cvss_data = entries[0].get("cvssData", {})
            cvss_score = cvss_data.get("baseScore")
            base_severity = cvss_data.get("baseSeverity") or entries[0].get("baseSeverity")
            if base_severity and base_severity.lower() in _VALID_SEVERITIES:
                severity = base_severity.lower()
            break

    cwe_id = None
    weaknesses = cve.get("weaknesses", [])
    if weaknesses:
        cwe_id = next((d["value"] for d in weaknesses[0].get("description", []) if d.get("lang") == "en"), None)

    return FindingsObject(
        agent_name="security",
        category="SECURITY",
        severity=severity,
        confidence=0.7,
        file_path=file_path,
        line_start=fallback_line,
        line_end=fallback_line,
        title=f"Known vulnerability in '{package_name}': {cve_id}",
        description=description,
        cvss_score=cvss_score,
        cwe_id=cwe_id,
    )


class SecurityAgentV0(BaseAgent):
    agent_name = "security"
    category = "SECURITY"

    def __init__(self, llm_client: LLMClient | None = None, nvd_client: NVDClient | None = None):
        # Both injectable for the same reason as BugAgentV0: static-stage
        # tests need neither, LLM/NVD-stage tests supply stubs instead of
        # real network access.
        self.llm_client = llm_client
        self.nvd_client = nvd_client

    def _bandit_results(self, context: dict) -> list[dict]:
        return run_bandit(context["surrounding_context"], filename_hint=context["file_path"])

    def _secret_matches(self, context: dict) -> list[SecretMatch]:
        return detect_secrets(context["surrounding_context"])

    def _static_findings(
        self, context: dict, bandit_results: list[dict], secret_matches: list[SecretMatch]
    ) -> list[FindingsObject]:
        """Bandit + secrets-detector results, already CVSS/CWE-scored, as
        FindingsObjects. Unlike BugAgentV0 (whose raw Semgrep hits are only
        ever used as LLM context), these are complete, well-formed findings
        in their own right — Bandit's own severity/CWE plus our CVSS score
        is enough to post without an LLM pass, so `analyze()` includes them
        directly rather than only using them to prompt the LLM stage.
        """
        start_line = context.get("surrounding_context_start_line", 1)
        source_lines = context["surrounding_context"].splitlines()
        findings = []

        for result in bandit_results:
            local_line = result["line_number"]
            issue_severity = result["issue_severity"]
            suggested_diff = None
            if 0 < local_line <= len(source_lines):
                suggested_diff = generate_deterministic_fix(result["test_id"], source_lines[local_line - 1])
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity=_SEVERITY_MAP.get(issue_severity, "medium"),
                    confidence=0.6,
                    file_path=context["file_path"],
                    line_start=start_line + local_line - 1,
                    line_end=start_line + local_line - 1,
                    title=result["test_name"],
                    description=result["issue_text"],
                    cwe_id=f"CWE-{result['issue_cwe']['id']}" if result.get("issue_cwe") else None,
                    cvss_score=score_bandit_finding(result["test_id"], issue_severity, result["issue_confidence"]),
                    suggested_diff=suggested_diff,
                )
            )

        for match in secret_matches:
            findings.append(
                FindingsObject(
                    agent_name=self.agent_name,
                    category=self.category,
                    severity="critical" if match.confidence == "critical" else "high",
                    confidence=0.9 if match.confidence == "critical" else 0.6,
                    file_path=context["file_path"],
                    line_start=start_line + match.line_number - 1,
                    line_end=start_line + match.line_number - 1,
                    title=f"Possible hardcoded secret ({match.kind})",
                    description=f"Pattern/entropy match suggests a hardcoded credential: {match.redacted}",
                    cwe_id="CWE-798",
                    cvss_score=score_secret_finding(match.confidence),
                )
            )

        return findings

    def run_static_stage(self, context: dict) -> list[FindingsObject]:
        """Bandit + secrets-detector stage: deterministic, no LLM/network
        call involved. Mirrors BugAgentV0's Semgrep-only stage; CVE lookup
        is NVD-network-bound so it only runs from analyze(), not here.
        """
        return self._static_findings(context, self._bandit_results(context), self._secret_matches(context))

    async def _cve_findings(self, context: dict) -> list[FindingsObject]:
        """Best-effort NVD lookup for packages newly imported in this diff
        chunk. A lookup failure (including "no network in this
        environment", see app/core/nvd_client.py) degrades to no CVE
        findings rather than failing the whole agent.
        """
        packages = extract_new_imports(context.get("patch_text", ""))
        if not packages:
            return []

        self.nvd_client = self.nvd_client or NVDClient()
        fallback_line = min(context["changed_lines"]) if context.get("changed_lines") else 1

        findings = []
        for package in packages:
            vulnerabilities = await self.nvd_client.lookup_cves_for_package(package)
            for vulnerability in vulnerabilities:
                finding = _finding_from_cve(vulnerability, package, context["file_path"], fallback_line)
                if finding is not None:
                    findings.append(finding)
        return findings

    async def run_draft_stage(self, context: dict) -> DraftStageResult:
        """Draft Detector (post-launch): Bandit + secrets-detector + NVD CVE
        lookup — all non-LLM. The CVE lookup is a network call but it's
        free and not what this feature is trying to defer (only paid LLM
        calls are), so it still runs while the PR is a draft, same as
        analyze(). Bandit/secrets/CVE findings are already complete and
        postable on their own (see _static_findings()'s docstring) — a
        draft author sees these immediately; only the LLM's *additional*
        findings wait for "ready for review".
        """
        bandit_results = self._bandit_results(context)
        secret_matches = self._secret_matches(context)
        static_findings = self._static_findings(context, bandit_results, secret_matches)
        cve_findings = await self._cve_findings(context)
        visible_findings = static_findings + cve_findings

        if not bandit_results and not secret_matches:
            return DraftStageResult(findings=visible_findings, llm_needed=False)

        secret_payload = [
            {"kind": m.kind, "line_number": m.line_number, "redacted": m.redacted} for m in secret_matches
        ]
        return DraftStageResult(
            findings=visible_findings,
            llm_needed=True,
            llm_payload={
                "bandit_results": bandit_results,
                "secret_payload": secret_payload,
                "visible_findings": [asdict(f) for f in visible_findings],
            },
        )

    async def run_llm_stage(
        self, context: dict, llm_payload: dict, change_intent: str | None = None
    ) -> list[FindingsObject]:
        """The LLM half of analyze(), parameterized on a cached llm_payload
        (from run_draft_stage()) instead of recomputing Bandit/secrets/CVE
        results — shared by analyze() itself (cold path, below) and the
        Draft Detector's resume-from-cache path (app/orchestrator/graph.py).

        `change_intent` (Context Oracle, post-launch) is folded into the
        cache key alongside the code chunk — see bug_agent.py's
        run_llm_stage() for why a cache key that ignored it would risk
        serving a stale, wrongly-intent-scoped response.
        """
        visible_findings = [FindingsObject(**d) for d in llm_payload["visible_findings"]]
        bandit_results = llm_payload["bandit_results"]
        secret_payload = llm_payload["secret_payload"]

        cache_key = cache_key_for_chunk(self.agent_name, f"{context['surrounding_context']}|intent={change_intent or ''}")
        cached_response = get_cached_response(cache_key)
        if cached_response is not None:
            response = cached_response
        else:
            self.llm_client = self.llm_client or LLMClient()
            user_prompt = build_security_agent_user_prompt(context, bandit_results, secret_payload)
            system_prompt = apply_change_intent(SECURITY_AGENT_SYSTEM_PROMPT, change_intent)
            try:
                response = await self.llm_client.complete_json(system_prompt, user_prompt)
            except LLMError:
                logger.warning("LLM call failed after retries, degrading gracefully", exc_info=True)
                return visible_findings + [llm_unavailable_finding(self.agent_name, self.category, context)]
            set_cached_response(cache_key, response)

        llm_findings = []
        for raw in response.get("findings", []):
            line_start = int(raw.get("line_start", 1))
            llm_findings.append(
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
                    cwe_id=raw.get("cwe_id"),
                    suggested_diff=raw.get("suggested_diff"),
                    reasoning=raw.get("reasoning"),
                )
            )

        return visible_findings + llm_findings

    async def analyze(self, context: dict, change_intent: str | None = None) -> list[FindingsObject]:
        """Full pipeline: Bandit + secrets findings are emitted directly
        (already CVSS/CWE-scored — see _static_findings) *and* fed to an
        OWASP-Top-10-framed LLM reasoning stage that can add its own
        findings (cwe_id required in its schema) with reasoning/suggested
        diffs the static tools can't produce. A separate NVD CVE lookup
        runs independently since it can surface a finding even on an
        otherwise-clean diff (a newly imported package that's simply
        known-vulnerable).

        Static-first filter (Weekend 4/5 cost control): the LLM call is
        skipped when neither Bandit nor the secrets detector found
        anything — the static/CVE findings are unaffected by this filter.
        Implemented as run_draft_stage() + run_llm_stage() so the Draft
        Detector can run the first half ahead of time and the second half
        later without duplicating either.

        `change_intent` (Context Oracle, post-launch): see prompts.py's
        apply_change_intent().
        """
        draft_result = await self.run_draft_stage(context)
        if not draft_result.llm_needed:
            return draft_result.findings
        return await self.run_llm_stage(context, draft_result.llm_payload, change_intent)
