"""Weekend 13: the two Celery task wrappers themselves
(app/agents/signal_tasks.py, app/agents/learning_tasks.py) are thin —
session lifecycle + exception-to-log-not-crash, same shape as
app/agents/tasks.py's own outer try/except (Weekend 12). These tests stub
out the actual collection/update functions to isolate that wrapper
behavior from the DB/GitHub-backed logic already covered in
test_signal_collector.py and test_learning_agent.py.
"""

import pytest

from app.agents import learning_tasks, signal_tasks


@pytest.mark.asyncio
async def test_collect_github_signals_task_logs_and_swallows_exceptions(monkeypatch):
    async def exploding_collect(session, github):
        raise RuntimeError("GitHub is down")

    monkeypatch.setattr("app.agents.signal_tasks.collect_new_signals", exploding_collect)

    # Should not raise -- a periodic task failing must not crash the beat
    # scheduler's worker process.
    await signal_tasks._collect_github_signals()


def test_update_repository_preferences_task_logs_and_swallows_exceptions(monkeypatch):
    def exploding_update(session):
        raise RuntimeError("DB is down")

    monkeypatch.setattr("app.agents.learning_tasks.run_nightly_learning_update", exploding_update)

    learning_tasks.update_repository_preferences_task()


def test_collect_github_signals_celery_task_is_registered():
    assert signal_tasks.collect_github_signals.name == "app.agents.collect_github_signals"


def test_update_repository_preferences_celery_task_is_registered():
    assert learning_tasks.update_repository_preferences_task.name == "app.agents.update_repository_preferences"
