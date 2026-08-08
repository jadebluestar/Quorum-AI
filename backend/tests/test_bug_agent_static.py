import pytest

from app.agents.bug_agent import BugAgentV0

KNOWN_BUGGY_SNIPPETS = {
    "eval_usage.py": """def run_command(user_input):
    eval(user_input)
    return None
""",
    "shell_true.py": """import subprocess


def run(cmd):
    subprocess.call(cmd, shell=True)
""",
    "unsafe_pickle.py": """import pickle


def load_data(raw_bytes):
    return pickle.loads(raw_bytes)
""",
}


def _context(file_path: str, source: str) -> dict:
    return {
        "file_path": file_path,
        "surrounding_context": source,
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }


@pytest.mark.parametrize("file_path,source", KNOWN_BUGGY_SNIPPETS.items())
def test_static_stage_flags_known_buggy_snippet(file_path, source):
    agent = BugAgentV0()
    findings = agent.run_static_stage(_context(file_path, source))

    assert len(findings) >= 1
    for finding in findings:
        assert finding.agent_name == "bug"
        assert finding.category == "BUG"
        assert finding.severity in {"low", "medium", "high", "critical"}
        assert 0.0 <= finding.confidence <= 1.0
        assert finding.file_path == file_path
        assert finding.line_start >= 1
        assert finding.line_end >= finding.line_start
        assert finding.title
        assert finding.description


def test_static_stage_no_findings_on_clean_snippet():
    clean_source = "def add(a, b):\n    return a + b\n"
    agent = BugAgentV0()
    findings = agent.run_static_stage(_context("clean.py", clean_source))

    assert findings == []
