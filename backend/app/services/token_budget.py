import tiktoken

_ENCODING = tiktoken.get_encoding("cl100k_base")
MAX_CONTEXT_TOKENS = 3000


def _token_count(text: str) -> int:
    return len(_ENCODING.encode(text))


def split_context_by_function(context: dict, max_tokens: int = MAX_CONTEXT_TOKENS) -> list[dict]:
    """If a context's surrounding_context busts the token budget (possible
    when DiffChunker emits an oversized single-hunk chunk, see
    diff_chunker.py), split it into one sub-context per AST-extracted
    function so no single LLM call ever receives more than max_tokens of
    code. Falls back to a line-based split when there's no AST annotation
    to split on (e.g. a non-Python/JS file).

    Returns [context] unchanged when it's already within budget, so callers
    can always iterate the result instead of branching on whether a split
    happened.
    """
    surrounding = context["surrounding_context"]
    if _token_count(surrounding) <= max_tokens:
        return [context]

    sub_contexts = []
    for annotation in context.get("ast_annotations") or []:
        source = annotation.get("source")
        if not source:
            continue
        function_context = {
            **context,
            "surrounding_context": source,
            "surrounding_context_start_line": annotation.get(
                "start_line", context.get("surrounding_context_start_line", 1)
            ),
            "ast_annotations": [annotation],
        }
        # A single function can itself still bust the budget; fall back to a
        # line split for just that function rather than sending an
        # oversized prompt.
        if _token_count(source) <= max_tokens:
            sub_contexts.append(function_context)
        else:
            sub_contexts.extend(_split_by_lines(function_context, max_tokens))

    return sub_contexts or _split_by_lines(context, max_tokens)


def _split_by_lines(context: dict, max_tokens: int) -> list[dict]:
    lines = context["surrounding_context"].splitlines(keepends=True)
    start_line = context.get("surrounding_context_start_line", 1)

    sub_contexts: list[dict] = []
    buffer: list[str] = []
    buffer_tokens = 0
    buffer_start = start_line

    for offset, line in enumerate(lines):
        line_tokens = _token_count(line)
        if buffer and buffer_tokens + line_tokens > max_tokens:
            sub_contexts.append(
                {**context, "surrounding_context": "".join(buffer), "surrounding_context_start_line": buffer_start}
            )
            buffer, buffer_tokens = [], 0
            buffer_start = start_line + offset

        buffer.append(line)
        buffer_tokens += line_tokens

    if buffer:
        sub_contexts.append(
            {**context, "surrounding_context": "".join(buffer), "surrounding_context_start_line": buffer_start}
        )

    # Only the first sub-chunk actually contains the annotated function's
    # declaration; the rest are just more of its body. Carrying the same
    # ast_annotations entry on every continuation chunk would make any
    # annotation-driven check (e.g. TestCoverageAgent's untested-function
    # detector) fire once per sub-chunk instead of once for the function.
    for sub_context in sub_contexts[1:]:
        sub_context["ast_annotations"] = []

    return sub_contexts
