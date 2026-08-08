from unidiff import PatchSet


def compute_diff_positions(raw_diff: str) -> dict[str, dict[int, int]]:
    """Map each file's target-line numbers to their GitHub review-comment
    `position`: the 1-indexed distance from that file's first "@@" hunk
    header, counting every line in the hunk body — added, removed, and
    context alike (GitHub's own definition of `position`).
    """
    positions: dict[str, dict[int, int]] = {}
    patch_set = PatchSet(raw_diff)

    for patched_file in patch_set:
        file_positions: dict[int, int] = {}
        position = 0
        for hunk in patched_file:
            for line in hunk:
                position += 1
                if line.target_line_no is not None:
                    file_positions[line.target_line_no] = position
        positions[patched_file.path] = file_positions

    return positions
