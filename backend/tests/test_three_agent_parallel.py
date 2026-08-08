import asyncio
import time

import pytest

from app.agents.bug_agent import BugAgentV0
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.security_agent import SecurityAgentV0

# A single ~200-line function (padded with harmless, individually-cheap
# statements) so the 3 real static stages (Semgrep subprocess, Bandit
# subprocess, radon+AST in-process) each run once over a realistically
# large chunk, the way the Celery task actually calls them.
_PADDING_LINES = "\n".join(f"    step_{i} = {i}" for i in range(190))
LARGE_CLEAN_CONTEXT = {
    "file_path": "large_module.py",
    "surrounding_context": f"def process(items):\n{_PADDING_LINES}\n    return items\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [2],
    "patch_text": "",
    "ast_annotations": [],
}

# Combines a Bug-agent-flaggable issue (subprocess shell=True, also a known
# Bandit/Security hit — deliberately overlapping so this test exercises
# "two agents flag the same line" without either silently overwriting the
# other), a SQL-injection (Security), and an N+1 query loop (Performance).
COMBINED_SOURCE = """import subprocess


def run_and_query(conn, user_ids, cmd):
    subprocess.call(cmd, shell=True)
    query = "SELECT * FROM users WHERE id IN (%s)" % ",".join(map(str, user_ids))
    cursor = conn.cursor()
    cursor.execute(query)
    results = []
    for user_id in user_ids:
        user = User.objects.get(id=user_id)
        results.append(user.name)
    return results
"""

COMBINED_CONTEXT = {
    "file_path": "combined.py",
    "surrounding_context": COMBINED_SOURCE,
    "surrounding_context_start_line": 1,
    "changed_lines": [5],
    "patch_text": "",
    "ast_annotations": [],
}


class StubLLMClient:
    async def complete_json(self, system_prompt, user_prompt):
        return {"findings": []}

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_three_agents_in_parallel_complete_within_budget_on_200_line_pr():
    agents = [
        BugAgentV0(llm_client=StubLLMClient()),
        SecurityAgentV0(llm_client=StubLLMClient()),
        PerformanceAgentV0(llm_client=StubLLMClient()),
    ]

    start = time.monotonic()
    results = await asyncio.gather(*(agent.analyze(LARGE_CLEAN_CONTEXT) for agent in agents))
    elapsed = time.monotonic() - start

    assert elapsed < 45, f"3-agent parallel run took {elapsed:.1f}s, over the 45s budget"
    assert len(results) == 3


def test_three_agent_static_run_on_bug_sqli_n_plus_one_pr_has_no_cross_agent_duplicates():
    bug_findings = BugAgentV0().run_static_stage(COMBINED_CONTEXT)
    security_findings = SecurityAgentV0().run_static_stage(COMBINED_CONTEXT)
    performance_findings = PerformanceAgentV0().run_static_stage(COMBINED_CONTEXT)

    assert bug_findings, "Semgrep should flag the subprocess(shell=True) call"
    assert any(f.cwe_id == "CWE-78" for f in security_findings), "Bandit should flag the same command injection"
    assert any(f.cwe_id == "CWE-89" for f in security_findings), "Bandit should flag the SQL injection"
    assert any(f.title == "n plus one query" for f in performance_findings), "the ORM-in-loop should be flagged"

    # Two different agents independently flagging the same line (the
    # subprocess call) is expected and fine at this stage of the pipeline —
    # deduping across agents is Weekend 11's Synthesis job, not this one's.
    # What must hold *now* is that merging all three agents' findings never
    # collides/overwrites: every finding is distinguishable by its
    # (agent_name, file_path, line_start, line_end, title) tuple.
    all_findings = bug_findings + security_findings + performance_findings
    identities = [(f.agent_name, f.file_path, f.line_start, f.line_end, f.title) for f in all_findings]
    assert len(identities) == len(set(identities)), "no two findings should be fully identical"

    categories = {f.category for f in all_findings}
    assert categories == {"BUG", "SECURITY", "PERFORMANCE"}
