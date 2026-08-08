"""Substring-heuristic framework detection [designed — no upstream spec],
used to inject framework-specific context into the Performance agent's LLM
prompt (e.g. "this is Django, `.objects.get()` in a loop is a known N+1
pattern" reads differently than the same shape in unrelated code).
"""

_FRAMEWORK_MARKERS: dict[str, list[str]] = {
    "django": ["from django", "import django", "django.db", "models.Model", ".objects."],
    "flask": ["from flask", "import flask", "Flask(__name__)"],
    "express": ["require('express')", 'require("express")', "from 'express'", 'from "express"', "express()"],
    "spring": ["@RestController", "@Controller", "@Autowired", "org.springframework"],
}


def detect_framework(source: str) -> str | None:
    for framework, markers in _FRAMEWORK_MARKERS.items():
        if any(marker in source for marker in markers):
            return framework
    return None
