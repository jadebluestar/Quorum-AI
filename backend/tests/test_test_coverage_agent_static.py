from app.agents.test_coverage_agent import TestCoverageAgent

NO_ASSERTIONS_TEST_SOURCE = "def test_something():\n    x = compute()\n"

GOOD_TEST_SOURCE = "def test_add():\n    assert 1 + 1 == 2\n"

SOURCE_CONTEXT = {
    "file_path": "billing.py",
    "surrounding_context": "def compute_total(items):\n    return sum(i.price for i in items)\n",
    "surrounding_context_start_line": 1,
    "changed_lines": [1],
    "patch_text": "",
    "ast_annotations": [{"name": "compute_total", "language": "python", "start_line": 10, "end_line": 11, "source": "..."}],
}


def _test_context(source: str) -> dict:
    return {
        "file_path": "test_billing.py",
        "surrounding_context": source,
        "surrounding_context_start_line": 1,
        "changed_lines": [1],
        "patch_text": "",
        "ast_annotations": [],
    }


def test_flags_untested_changed_function_when_no_matching_test_collected():
    agent = TestCoverageAgent(known_test_names=frozenset({"test_unrelated_thing"}))
    findings = agent.run_static_stage(SOURCE_CONTEXT)

    assert any(f.title == "untested changed function" for f in findings)
    finding = findings[0]
    assert finding.line_start == 10
    assert finding.line_end == 11


def test_does_not_flag_changed_function_when_matching_test_collected():
    agent = TestCoverageAgent(known_test_names=frozenset({"test_compute_total_sums_prices"}))
    findings = agent.run_static_stage(SOURCE_CONTEXT)

    assert findings == []


def test_flags_test_with_no_assertions():
    agent = TestCoverageAgent()
    findings = agent.run_static_stage(_test_context(NO_ASSERTIONS_TEST_SOURCE))

    assert any(f.title == "no assertions" for f in findings)


def test_good_test_file_has_no_findings():
    agent = TestCoverageAgent()
    findings = agent.run_static_stage(_test_context(GOOD_TEST_SOURCE))

    assert findings == []


def test_static_findings_have_impact_score_not_cvss():
    agent = TestCoverageAgent(known_test_names=frozenset())
    findings = agent.run_static_stage(SOURCE_CONTEXT)

    assert len(findings) >= 1
    for finding in findings:
        assert finding.agent_name == "test_coverage"
        assert finding.category == "TEST"
        assert finding.impact_score is not None
        assert finding.cvss_score is None
