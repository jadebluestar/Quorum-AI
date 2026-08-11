"""Audit fix: a deliberately cheap, language-agnostic sanity check for an
LLM- or human-produced code patch before it's stored as
Finding.suggested_diff / ConflictVerdict.human_override_patch and posted
verbatim inside a GitHub ```suggestion``` block (see
app/services/github_poster.py, app/agents/override_tasks.py).

This is not a parser. Patches here are line-level replacement snippets,
not complete files, in a PR whose language isn't guaranteed to be Python
— there's no reliable way to fully syntax-check one without knowing the
surrounding context a real compiler would need. What this does catch,
cheaply and reliably: an empty/whitespace-only response, a response that
embeds its own ``` fence markers (which corrupts the surrounding
suggestion block's own fencing once posted), and unbalanced
brackets/parens/braces — the signature of truncated or garbled LLM
output. It will not catch a patch that's syntactically well-formed but
semantically wrong; that is a different, much harder problem this module
makes no claim to solve.
"""

_OPENERS_TO_CLOSERS = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = set(_OPENERS_TO_CLOSERS.values())


def is_plausible_patch(text: str | None) -> bool:
    if text is None:
        return False
    stripped = text.strip()
    if not stripped:
        return False
    if "```" in stripped:
        return False
    return _brackets_balanced(stripped)


def _brackets_balanced(text: str) -> bool:
    stack: list[str] = []
    for char in text:
        if char in _OPENERS_TO_CLOSERS:
            stack.append(_OPENERS_TO_CLOSERS[char])
        elif char in _CLOSERS:
            if not stack or stack.pop() != char:
                return False
    return not stack
