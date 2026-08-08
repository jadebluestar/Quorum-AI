from app.services.diff_chunker import MAX_TOKENS_PER_CHUNK, chunk_diff

NUM_FUNCTIONS = 20
LINES_PER_HUNK = 30


def _build_synthetic_diff(num_functions: int = NUM_FUNCTIONS, lines_per_hunk: int = LINES_PER_HUNK) -> str:
    """A single-file unified diff with `num_functions` independent hunks,
    each one representing a modified function, totalling
    num_functions * lines_per_hunk changed-file lines (600 by default).
    """
    parts = ["--- a/sample.py\n+++ b/sample.py\n"]
    line_cursor = 1

    for i in range(num_functions):
        func_name = f"func_{i}"
        step_count = lines_per_hunk - 3  # def line + removed + added take the other 3
        body_lines = [f" def {func_name}():"]
        for j in range(step_count):
            body_lines.append(f"     step_{j} = {j}")
        body_lines.append(f"-    return {i}")
        body_lines.append(f"+    return {i} + 1")

        old_count = 1 + step_count + 1
        new_count = 1 + step_count + 1
        header = f"@@ -{line_cursor},{old_count} +{line_cursor},{new_count} @@ def {func_name}():\n"
        parts.append(header + "\n".join(body_lines) + "\n")
        line_cursor += lines_per_hunk

    return "".join(parts)


def test_diff_chunker_respects_token_budget_and_hunk_boundaries():
    diff_text = _build_synthetic_diff()
    chunks = chunk_diff(diff_text)

    assert len(chunks) > 1, "a 600-line diff should not fit in a single chunk"

    total_hunks_seen = 0
    for chunk in chunks:
        assert chunk.token_count <= MAX_TOKENS_PER_CHUNK
        # every chunk boundary lands on a whole hunk: the "@@ -" hunk-start
        # markers in the chunk text equal the number of functions it claims
        # to cover (each header also contains a trailing "@@ " before the
        # function name, so we anchor on the "@@ -" that only opens a hunk).
        assert chunk.patch_text.count("@@ -") == len(chunk.function_context)
        total_hunks_seen += len(chunk.function_context)

    assert total_hunks_seen == NUM_FUNCTIONS


def test_diff_chunker_oversized_single_hunk_is_its_own_chunk():
    # one hunk alone exceeds a deliberately tiny budget
    diff_text = _build_synthetic_diff(num_functions=1, lines_per_hunk=50)
    chunks = chunk_diff(diff_text, max_tokens=10)

    assert len(chunks) == 1
    assert chunks[0].token_count > 10
