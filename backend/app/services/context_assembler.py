from app.services.ast_extractor import FunctionFragment
from app.services.diff_chunker import DiffChunk

CONTEXT_RADIUS = 20


def assemble_context(
    chunk: DiffChunk,
    file_source: str,
    fragments: list[FunctionFragment],
    context_radius: int = CONTEXT_RADIUS,
) -> dict:
    """Combine a diff chunk with its AST fragments into the context dict
    agents consume: changed_lines, surrounding_context (±context_radius
    lines around the change), and ast_annotations.
    """
    lines = file_source.splitlines()

    if chunk.changed_lines and lines:
        lo = max(1, min(chunk.changed_lines) - context_radius)
        hi = min(len(lines), max(chunk.changed_lines) + context_radius)
        surrounding_context = "\n".join(lines[lo - 1 : hi])
    else:
        lo = 1
        surrounding_context = ""

    return {
        "file_path": chunk.file_path,
        "patch_text": chunk.patch_text,
        "changed_lines": chunk.changed_lines,
        "surrounding_context": surrounding_context,
        # 1-indexed line number of surrounding_context's first line in the
        # original file — needed to map a static tool's/LLM's line numbers
        # (relative to this snippet) back to real file line numbers.
        "surrounding_context_start_line": lo,
        "ast_annotations": [
            {
                "name": fragment.name,
                "language": fragment.language,
                "start_line": fragment.start_line,
                "end_line": fragment.end_line,
                "source": fragment.source,
            }
            for fragment in fragments
        ],
    }
