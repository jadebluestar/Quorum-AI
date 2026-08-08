import { describe, expect, it } from "vitest";

import { buildDiffLineMap, rowsForFinding } from "../lib/diffLineMap";

const RAW_DIFF = [
  "diff --git a/app.py b/app.py",
  "--- a/app.py",
  "+++ b/app.py",
  "@@ -1,3 +1,4 @@",
  " def handler():",
  "-    return old()",
  "+    token = 'AKIAIOSFODNN7EXAMPLE'",
  "+    return new(token)",
  " ",
].join("\n");

describe("buildDiffLineMap", () => {
  it("maps each +/context row to its new-file line number", () => {
    const map = buildDiffLineMap(RAW_DIFF);

    const byRow = Object.fromEntries(map.map((info) => [info.row, info.newLineNumber]));
    // row 4 (" def handler():") is unchanged context -> new-file line 1
    expect(byRow[4]).toBe(1);
    // row 5 ("-    return old()") is a removal -> not present in the map
    expect(byRow[5]).toBeUndefined();
    // row 6 is the first added line -> new-file line 2
    expect(byRow[6]).toBe(2);
    // row 7 is the second added line -> new-file line 3
    expect(byRow[7]).toBe(3);
  });

  it("resets the new-file counter at each hunk header and file boundary", () => {
    const twoFileDiff = [
      "--- a/a.py",
      "+++ b/a.py",
      "@@ -1,1 +10,1 @@",
      "+first file line",
      "--- a/b.py",
      "+++ b/b.py",
      "@@ -1,1 +1,1 @@",
      "+second file line",
    ].join("\n");

    const map = buildDiffLineMap(twoFileDiff);

    expect(map.find((info) => info.filePath === "a.py")?.newLineNumber).toBe(10);
    expect(map.find((info) => info.filePath === "b.py")?.newLineNumber).toBe(1);
  });
});

describe("rowsForFinding", () => {
  it("returns every row within [lineStart, lineEnd] for the matching file", () => {
    const map = buildDiffLineMap(RAW_DIFF);

    const rows = rowsForFinding(map, "app.py", 2, 3);
    expect(rows).toEqual([6, 7]);
  });

  it("returns an empty array when the file doesn't appear in the diff", () => {
    const map = buildDiffLineMap(RAW_DIFF);
    expect(rowsForFinding(map, "other.py", 1, 1)).toEqual([]);
  });
});
