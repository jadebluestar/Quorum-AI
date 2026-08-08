from celery.schedules import crontab, schedule

from app.core.celery_app import celery_app

# Weekend 13: the signal collector and Learning Agent are periodic, not
# triggered by a webhook (see app/services/signal_collector.py's module
# docstring for why). Pinning the schedule here catches an accidental
# removal/typo in celery_app.py's beat_schedule that a unit test on the
# task functions themselves wouldn't.


def test_signal_collection_runs_every_15_minutes():
    entry = celery_app.conf.beat_schedule["collect-github-signals"]
    assert entry["task"] == "app.agents.collect_github_signals"
    assert isinstance(entry["schedule"], (int, float, schedule))
    assert float(entry["schedule"]) == 900.0


def test_learning_update_runs_nightly_at_3am():
    entry = celery_app.conf.beat_schedule["update-repository-preferences"]
    assert entry["task"] == "app.agents.update_repository_preferences"
    assert isinstance(entry["schedule"], crontab)
    assert entry["schedule"].hour == {3}
    assert entry["schedule"].minute == {0}


def test_both_periodic_tasks_are_registered_with_the_celery_app():
    assert "app.agents.collect_github_signals" in celery_app.tasks
    assert "app.agents.update_repository_preferences" in celery_app.tasks
