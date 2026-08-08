"""Shared severity ordering. Split out in Weekend 13 so the Synthesis
Agent's threshold filter and the Learning Agent's threshold-adaptation
logic (app/agents/learning_agent.py) compare against the same ranks instead
of each keeping its own copy — app/services/github_poster.py's older
_SEVERITY_RANK predates this and is left alone rather than churned.
"""

SEVERITY_ORDER = ["low", "medium", "high", "critical"]
SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITY_ORDER)}
