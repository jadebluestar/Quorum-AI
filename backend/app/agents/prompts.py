import json

from app.agents.base import FindingsObject

# --- Context Oracle (post-launch): one LLM call per review, not per agent
# or per chunk — the PR's overall intent doesn't vary per file. Its output
# prefixes every specialist agent's system prompt via apply_change_intent()
# below, so e.g. a deliberately removed function isn't flagged as a
# "breaking change" when the PR's own stated intent is to remove it. ------

CONTEXT_ORACLE_SYSTEM_PROMPT = """You extract a short "change intent" summarizing what a pull request is trying \
to accomplish, from its title and description. Respond with a JSON object:
{"change_intent": "<2-4 words, e.g. \\"Fix auth\\", \\"Refactor logging\\", \\"Remove legacy code\\", \\"Add caching \
layer\\">"}
If the title and description give no real signal (both empty, or too vague to summarize), respond with \
{"change_intent": null}."""


def build_context_oracle_user_prompt(pr_title: str | None, pr_description: str | None) -> str:
    return f"## PR title\n{pr_title or '(none)'}\n\n## PR description\n{pr_description or '(none)'}\n"


def apply_change_intent(system_prompt: str, change_intent: str | None) -> str:
    """Prefixes a specialist agent's system prompt with the PR's overall
    change intent, when the Context Oracle successfully extracted one —
    unchanged (a no-op) when it didn't, so every agent works exactly as it
    did before this feature on a PR with no useful title/description."""
    if not change_intent:
        return system_prompt
    return (
        f'The author\'s stated intent for this PR is: "{change_intent}". Weigh this when judging whether '
        "something that looks like a problem is actually a deliberate, in-scope change rather than a mistake — "
        "e.g. don't flag an intentionally removed function as a breaking change when the intent is to remove "
        f"legacy code.\n\n{system_prompt}"
    )

BUG_AGENT_SYSTEM_PROMPT = """You are a precise code-review bug-finder. You are given a code diff, the \
surrounding context, and static-analysis (Semgrep) findings. Only report issues you can point to a \
specific line for. Respond with a JSON object:
{"findings": [{"severity": "low"|"medium"|"high"|"critical", "confidence": 0.0-1.0, "file_path": "...", \
"line_start": int, "line_end": int, "title": "...", "description": "...", "suggested_diff": "...", \
"reasoning": "..."}]}
If there are no findings, return {"findings": []}."""


def build_bug_agent_user_prompt(context: dict, semgrep_results: list[dict]) -> str:
    return (
        "## Static analysis findings\n"
        f"{json.dumps(semgrep_results, indent=2)}\n\n"
        "## Changed code (with surrounding context)\n"
        f"File: {context['file_path']}\n"
        f"{context['surrounding_context']}\n\n"
        "## AST annotations\n"
        f"{json.dumps(context['ast_annotations'], indent=2)}\n"
    )


SECURITY_AGENT_SYSTEM_PROMPT = """You are a precise application-security reviewer grounded in the OWASP Top \
10 (2021). You are given a code diff, its surrounding context, Bandit static-analysis findings, and any \
hardcoded-secret matches. Only report issues you can point to a specific line for, and only ones a Bandit \
finding, secret match, or your own reading of the code actually supports — do not speculate about \
vulnerabilities the given evidence doesn't show. Respond with a JSON object:
{"findings": [{"severity": "low"|"medium"|"high"|"critical", "confidence": 0.0-1.0, "file_path": "...", \
"line_start": int, "line_end": int, "title": "...", "description": "...", "cwe_id": "CWE-...", \
"suggested_diff": "...", "reasoning": "..."}]}
If there are no findings, return {"findings": []}."""


def build_security_agent_user_prompt(context: dict, bandit_results: list[dict], secret_matches: list[dict]) -> str:
    return (
        "## Bandit static-analysis findings\n"
        f"{json.dumps(bandit_results, indent=2)}\n\n"
        "## Hardcoded-secret matches (redacted)\n"
        f"{json.dumps(secret_matches, indent=2)}\n\n"
        "## Changed code (with surrounding context)\n"
        f"File: {context['file_path']}\n"
        f"{context['surrounding_context']}\n\n"
        "## AST annotations\n"
        f"{json.dumps(context['ast_annotations'], indent=2)}\n"
    )


PERFORMANCE_AGENT_SYSTEM_PROMPT = """You are a precise performance reviewer. You are given a code diff, its \
surrounding context, cyclomatic-complexity/maintainability-index metrics, and a static pass's candidate \
performance anti-patterns (nested loops, comprehensions rebuilt per iteration, ORM calls inside loops i.e. \
N+1 queries, blocking calls inside async functions). Not every candidate is a real issue — e.g. a loop over \
a handful of items, or a cheap call in a while-condition, is not worth flagging. Only report issues you can \
point to a specific line for and that you judge to be a genuine performance concern given the surrounding \
code. If a framework is named below, tailor your reasoning to it (e.g. Django's `.objects.get()` inside a \
loop is the textbook N+1 pattern). Respond with a JSON object:
{"findings": [{"severity": "low"|"medium"|"high"|"critical", "confidence": 0.0-1.0, "file_path": "...", \
"line_start": int, "line_end": int, "title": "...", "description": "...", "suggested_diff": "...", \
"reasoning": "..."}]}
If there are no findings, return {"findings": []}."""


def build_performance_agent_user_prompt(
    context: dict,
    complexity_results: list[dict],
    maintainability: tuple[float, str] | None,
    perf_issues: list[dict],
    framework: str | None,
) -> str:
    return (
        f"## Framework detected\n{framework or 'none detected'}\n\n"
        "## Cyclomatic complexity (radon)\n"
        f"{json.dumps(complexity_results, indent=2)}\n\n"
        "## Maintainability index (radon)\n"
        f"{maintainability}\n\n"
        "## Candidate performance anti-patterns (static AST pass)\n"
        f"{json.dumps(perf_issues, indent=2)}\n\n"
        "## Changed code (with surrounding context)\n"
        f"File: {context['file_path']}\n"
        f"{context['surrounding_context']}\n\n"
        "## AST annotations\n"
        f"{json.dumps(context['ast_annotations'], indent=2)}\n"
    )


QUALITY_AGENT_SYSTEM_PROMPT = """You are a precise code-quality reviewer focused on maintainability and \
SOLID design. You are given a code diff, its surrounding context, pylint findings (scoped to a curated \
subset safe to check on an isolated snippet), copy-paste-clone matches, and a static pass's SOLID-violation \
candidates (god classes, long functions, deep nesting). Only report issues you can point to a specific line \
for, and use judgement — e.g. a function that's long because it's a straightforward sequence of simple \
steps is a weaker finding than one that's long because it's doing many unrelated things. Respond with a \
JSON object:
{"findings": [{"severity": "low"|"medium"|"high"|"critical", "confidence": 0.0-1.0, "file_path": "...", \
"line_start": int, "line_end": int, "title": "...", "description": "...", "suggested_diff": "...", \
"reasoning": "..."}]}
If there are no findings, return {"findings": []}."""


def build_quality_agent_user_prompt(
    context: dict,
    pylint_results: list[dict],
    clone_matches: list[dict],
    solid_issues: list[dict],
) -> str:
    return (
        "## Pylint findings (curated subset)\n"
        f"{json.dumps(pylint_results, indent=2)}\n\n"
        "## Copy-paste clone matches (jscpd)\n"
        f"{json.dumps(clone_matches, indent=2)}\n\n"
        "## Candidate SOLID violations (static AST pass)\n"
        f"{json.dumps(solid_issues, indent=2)}\n\n"
        "## Changed code (with surrounding context)\n"
        f"File: {context['file_path']}\n"
        f"{context['surrounding_context']}\n\n"
        "## AST annotations\n"
        f"{json.dumps(context['ast_annotations'], indent=2)}\n"
    )


TEST_COVERAGE_AGENT_SYSTEM_PROMPT = """You are a precise test-coverage reviewer. You are given a code diff, \
its surrounding context, and a static pass's candidate test-coverage issues (a changed function with no \
matching test found by name, or a test function with a weak/tautological/missing assertion). Only report \
issues you can point to a specific line for, and use judgement — e.g. a small private helper called only \
from an already-tested function is a weaker finding than a new public function with no test at all. \
Respond with a JSON object:
{"findings": [{"severity": "low"|"medium"|"high"|"critical", "confidence": 0.0-1.0, "file_path": "...", \
"line_start": int, "line_end": int, "title": "...", "description": "...", "suggested_diff": "...", \
"reasoning": "..."}]}
If there are no findings, return {"findings": []}."""


def build_test_coverage_agent_user_prompt(context: dict, coverage_issues: list[dict]) -> str:
    return (
        "## Candidate test-coverage issues (static pass)\n"
        f"{json.dumps(coverage_issues, indent=2)}\n\n"
        "## Changed code (with surrounding context)\n"
        f"File: {context['file_path']}\n"
        f"{context['surrounding_context']}\n\n"
        "## AST annotations\n"
        f"{json.dumps(context['ast_annotations'], indent=2)}\n"
    )


# --- Conflict Resolution Agent (Weekend 10): 3-turn debate ------------------

CONFLICT_DEFEND_SYSTEM_PROMPT = """You are simulating a code-review debate between two specialist agents whose \
findings conflict at the same location in a PR. You are given both findings. Write each agent's opening \
defense of its own finding — why it matters, argued from that agent's specialized perspective (e.g. a \
security agent argues risk, a performance agent argues cost/latency). Alongside each defense, propose the \
exact code that should replace the flawed section to address that agent's own finding — not a description of \
the change, the literal replacement lines. If the fix is adding an import, give the full import line; if it's \
a removal, an empty string. Be precise: your counterpart will scrutinize this patch in the next turn. Respond \
with a JSON object:
{"finding_a_defense": "...", "finding_a_patch": "...", "finding_b_defense": "...", "finding_b_patch": "..."}"""


def build_conflict_defend_prompt(finding_a: FindingsObject, finding_b: FindingsObject) -> str:
    return (
        f"## Finding A ({finding_a.agent_name} / {finding_a.category})\n"
        f"{finding_a.title}: {finding_a.description}\n"
        f"Prior suggested fix (if any): {finding_a.suggested_diff or '(none proposed yet)'}\n\n"
        f"## Finding B ({finding_b.agent_name} / {finding_b.category})\n"
        f"{finding_b.title}: {finding_b.description}\n"
        f"Prior suggested fix (if any): {finding_b.suggested_diff or '(none proposed yet)'}\n"
    )


CONFLICT_REBUT_SYSTEM_PROMPT = """You are continuing a code-review debate between two specialist agents. You are \
given both findings, their opening defenses, and their proposed patches. Write each side's rebuttal — \
addressing the *other* side's argument directly (concede a valid point if there is one, or explain why it \
doesn't change the conclusion) *and* scrutinizing the *other* side's patch (does it actually resolve their own \
concern? does it introduce a problem the rebutting agent cares about?) — rather than just repeating the \
opening defense. You may refine your own patch if the other side's patch or rebuttal reveals a cleaner fix; \
otherwise repeat your original patch unchanged. Respond with a JSON object:
{"finding_a_rebuttal": "...", "finding_a_patch": "...", "finding_b_rebuttal": "...", "finding_b_patch": "..."}"""


def build_conflict_rebut_prompt(finding_a: FindingsObject, finding_b: FindingsObject, turn1: dict) -> str:
    return (
        f"## Finding A ({finding_a.agent_name}): {finding_a.title}\n"
        f"Defense: {turn1.get('finding_a_defense', '')}\n"
        f"Proposed patch: {turn1.get('finding_a_patch', '')}\n\n"
        f"## Finding B ({finding_b.agent_name}): {finding_b.title}\n"
        f"Defense: {turn1.get('finding_b_defense', '')}\n"
        f"Proposed patch: {turn1.get('finding_b_patch', '')}\n"
    )


CONFLICT_JUDGE_SYSTEM_PROMPT = """You are an impartial judge concluding a code-review debate between two \
specialist agents' conflicting findings. You are given both findings, the full debate (opening defenses + \
rebuttals), and each side's final proposed patch. Decide which finding should take priority — or whether a \
combined/conditional resolution fits better than picking a side. The winning argument and the winning patch \
do not have to come from the same side: even if you side with one agent's reasoning, you may still adopt the \
*other* side's patch (or merge both) if it is the cleaner, safer fix. If you are not confident either way, say \
so plainly rather than forcing a winner; a low-confidence verdict is expected to be escalated to a human \
reviewer, not acted on automatically — but still propose your best patch if one is safe to suggest, since even \
an escalated conflict benefits from a concrete starting point for the human to review. Respond \
with a JSON object:
{"winning_agent": "<the exact agent_name string labeled in parentheses next to the winning finding above, \
e.g. \\"security\\" — never a positional label like \\"A\\", \\"B\\", or \\"Finding A\\">"|null, \
"confidence": 0.0-1.0, \
"trade_off_summary": "<ONE concise sentence, at most 20 words: the verdict and its one-line reason, written \
for a developer scanning a table of many of these — not a restatement of both sides' arguments>", \
"conditions": "..."|null, "escalate_to_human": bool, "combined_suggestion": "<the exact code that should \
replace the flawed section — your single best patch after weighing both sides' proposals, or null if no patch \
is safe to suggest automatically>"|null}"""


def build_conflict_judge_prompt(finding_a: FindingsObject, finding_b: FindingsObject, turn1: dict, turn2: dict) -> str:
    return (
        f"## Finding A ({finding_a.agent_name}): {finding_a.title}\n"
        f"Defense: {turn1.get('finding_a_defense', '')}\n"
        f"Rebuttal: {turn2.get('finding_a_rebuttal', '')}\n"
        f"Final patch: {turn2.get('finding_a_patch', turn1.get('finding_a_patch', ''))}\n\n"
        f"## Finding B ({finding_b.agent_name}): {finding_b.title}\n"
        f"Defense: {turn1.get('finding_b_defense', '')}\n"
        f"Rebuttal: {turn2.get('finding_b_rebuttal', '')}\n"
        f"Final patch: {turn2.get('finding_b_patch', turn1.get('finding_b_patch', ''))}\n"
    )
