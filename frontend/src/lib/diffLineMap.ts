export interface DiffLineInfo {
  /** 0-indexed row within the raw diff text as Monaco will render it —
   * this is what deltaDecorations needs, not a GitHub "position" or an
   * original-file line number. */
  row: number;
  filePath: string;
  /** The line's line number in the *new* file version, when this row is
   * a `+` or unchanged context line (unified diff hunks only advance the
   * new-file counter for those two line kinds, not for `-` removals). */
  newLineNumber: number;
}

const FILE_HEADER_RE = /^\+\+\+ b\/(.+)$/;
const HUNK_HEADER_RE = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

/** Walks a unified diff (as returned by GET /api/reviews/:id's raw_diff,
 * itself GitHub's `.diff` format) and records, per row, which file and
 * new-file line number that row corresponds to — mirrors the same
 * new-file line-counting rules as the backend's
 * app/services/diff_position.py, just keyed by editor row instead of
 * GitHub's own "position" value, since Monaco decorations are addressed
 * by line number in the displayed text.
 */
export function buildDiffLineMap(rawDiff: string): DiffLineInfo[] {
  const lines = rawDiff.split("\n");
  const map: DiffLineInfo[] = [];

  let currentFile = "";
  let newLineNumber = 0;

  lines.forEach((line, row) => {
    const fileMatch = line.match(FILE_HEADER_RE);
    if (fileMatch) {
      currentFile = fileMatch[1];
      return;
    }

    const hunkMatch = line.match(HUNK_HEADER_RE);
    if (hunkMatch) {
      newLineNumber = parseInt(hunkMatch[1], 10);
      return;
    }

    if (!currentFile) {
      return;
    }

    if (line.startsWith("+") && !line.startsWith("+++")) {
      map.push({ row, filePath: currentFile, newLineNumber });
      newLineNumber += 1;
    } else if (line.startsWith("-") && !line.startsWith("---")) {
      // removed line — doesn't exist in the new file, no new-file line number to record
    } else if (!line.startsWith("@@")) {
      map.push({ row, filePath: currentFile, newLineNumber });
      newLineNumber += 1;
    }
  });

  return map;
}

/** Rows (within the diff text) that fall inside [lineStart, lineEnd] of
 * filePath's new-file line numbers — a finding can span multiple rows. */
export function rowsForFinding(
  diffLineMap: DiffLineInfo[],
  filePath: string,
  lineStart: number,
  lineEnd: number
): number[] {
  return diffLineMap
    .filter((info) => info.filePath === filePath && info.newLineNumber >= lineStart && info.newLineNumber <= lineEnd)
    .map((info) => info.row);
}
