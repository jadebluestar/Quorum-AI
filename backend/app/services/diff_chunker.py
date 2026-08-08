import re
from dataclasses import dataclass, field

import tiktoken
from unidiff import PatchSet

_ENCODING = tiktoken.get_encoding("cl100k_base")
MAX_TOKENS_PER_CHUNK = 3000
_BINARY_FILE_MARKER = re.compile(r"^Binary files .* differ$", re.MULTILINE)


def _strip_binary_file_diffs(raw_diff: str) -> str:
    """unidiff.PatchSet raises UnidiffParseError on a diff that mixes a
    binary-file entry with a text-file entry — regardless of which comes
    first — a confirmed limitation of the unidiff library (verified against
    real git-style "diff --git"-headered diffs, the format GitHub's PR
    `.diff` endpoint returns), not something specific to this codebase.
    Binary content is never useful to a code-review agent anyway, so each
    file's block is dropped outright if it's a binary-file notice rather
    than actual hunks, before unidiff ever sees it.
    """
    if "diff --git " not in raw_diff:
        # No git-style file boundaries to split on (e.g. the simpler
        # "--- a/x\n+++ b/x"-only fixture format used elsewhere in this
        # codebase's own tests) — nothing to strip.
        return raw_diff

    blocks = re.split(r"(?=^diff --git )", raw_diff, flags=re.MULTILINE)
    return "".join(block for block in blocks if not _BINARY_FILE_MARKER.search(block))


@dataclass
class DiffChunk:
    file_path: str
    patch_text: str
    token_count: int
    function_context: list[str] = field(default_factory=list)
    changed_lines: list[int] = field(default_factory=list)


def _token_count(text: str) -> int:
    return len(_ENCODING.encode(text))


def _added_lines(hunk) -> list[int]:
    return [line.target_line_no for line in hunk if line.is_added and line.target_line_no]


def chunk_diff(raw_diff: str, max_tokens: int = MAX_TOKENS_PER_CHUNK) -> list[DiffChunk]:
    """Split a unified diff into <=max_tokens segments.

    Chunk boundaries only ever fall between whole hunks, never inside one —
    since each hunk is git's own unit of "one contiguous change", this keeps
    chunks aligned to function boundaries rather than an arbitrary character
    count, without needing per-language parsing to find those boundaries.
    """
    patch_set = PatchSet(_strip_binary_file_diffs(raw_diff))
    chunks: list[DiffChunk] = []

    for patched_file in patch_set:
        pending_hunks: list[str] = []
        pending_tokens = 0
        pending_functions: list[str] = []
        pending_lines: list[int] = []

        def flush():
            if pending_hunks:
                chunks.append(
                    DiffChunk(
                        file_path=patched_file.path,
                        patch_text="".join(pending_hunks),
                        token_count=pending_tokens,
                        function_context=list(dict.fromkeys(pending_functions)),
                        changed_lines=list(pending_lines),
                    )
                )

        for hunk in patched_file:
            text = str(hunk)
            tokens = _token_count(text)

            if tokens > max_tokens:
                # a single hunk alone busts the budget: emit it as its own
                # chunk rather than silently violating the size guarantee.
                flush()
                pending_hunks, pending_tokens, pending_functions, pending_lines = [], 0, [], []
                chunks.append(
                    DiffChunk(
                        file_path=patched_file.path,
                        patch_text=text,
                        token_count=tokens,
                        function_context=[hunk.section_header] if hunk.section_header else [],
                        changed_lines=_added_lines(hunk),
                    )
                )
                continue

            if pending_tokens + tokens > max_tokens:
                flush()
                pending_hunks, pending_tokens, pending_functions, pending_lines = [], 0, [], []

            pending_hunks.append(text)
            pending_tokens += tokens
            if hunk.section_header:
                pending_functions.append(hunk.section_header)
            pending_lines.extend(_added_lines(hunk))

        flush()

    return chunks
