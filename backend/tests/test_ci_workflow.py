"""Sanity checks on .github/workflows/ci.yml — this can't be executed here
(no GitHub Actions runner in this environment), so this at least catches a
YAML syntax break or an accidentally-removed step on every local test run,
rather than only discovering a broken workflow file on the next real push.
"""

import os

import yaml

CI_WORKFLOW_PATH = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "ci.yml")


def _load_workflow() -> dict:
    with open(CI_WORKFLOW_PATH) as f:
        return yaml.safe_load(f)


def test_ci_workflow_is_valid_yaml_with_expected_triggers():
    workflow = _load_workflow()

    # PyYAML parses the bare `on:` key as the boolean True in YAML 1.1
    triggers = workflow.get(True) or workflow.get("on")
    assert "push" in triggers
    assert triggers["push"]["branches"] == ["main"]
    assert "pull_request" in triggers


def test_ci_workflow_runs_pytest_against_backend():
    workflow = _load_workflow()
    steps = workflow["jobs"]["test"]["steps"]

    pytest_steps = [s for s in steps if "pytest" in s.get("run", "")]
    assert len(pytest_steps) == 1
    assert pytest_steps[0]["working-directory"] == "backend"


def test_ci_workflow_declares_postgres_and_redis_services():
    workflow = _load_workflow()
    services = workflow["jobs"]["test"]["services"]

    assert "timescale/timescaledb-ha" in services["postgres"]["image"]
    assert services["redis"]["image"].startswith("redis:")


def test_ci_workflow_initializes_database_schema_before_tests():
    workflow = _load_workflow()
    steps = workflow["jobs"]["test"]["steps"]
    step_names = [s.get("name", "") for s in steps]

    assert "Initialize database schema" in step_names
    assert step_names.index("Initialize database schema") < step_names.index("Run backend test suite")


def test_ci_workflow_runs_frontend_tests_after_backend():
    workflow = _load_workflow()
    steps = workflow["jobs"]["test"]["steps"]
    step_names = [s.get("name", "") for s in steps]

    assert "Run frontend test suite" in step_names
    assert step_names.index("Run backend test suite") < step_names.index("Run frontend test suite")

    frontend_steps = [s for s in steps if s.get("working-directory") == "frontend"]
    assert len(frontend_steps) == 3  # install, typecheck, test
