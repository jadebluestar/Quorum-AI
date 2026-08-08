from app.services.diff_chunker import chunk_diff

# W08 edge-case review finding: unidiff.PatchSet raises UnidiffParseError on
# any diff mixing a binary-file entry with a text-file entry, regardless of
# ordering — confirmed against real git-style "diff --git"-headered diffs
# (the format GitHub's PR `.diff` endpoint returns). Any real PR touching
# even one binary file alongside text files used to crash the whole
# ingestion pipeline before this fix.
BINARY_THEN_TEXT = """diff --git a/image.png b/image.png
index 1234567..89abcde 100644
Binary files a/image.png and b/image.png differ
diff --git a/billing.py b/billing.py
index abc1234..def5678 100644
--- a/billing.py
+++ b/billing.py
@@ -1,2 +1,2 @@ def f():
 def f():
-    return 1
+    return 2
"""

TEXT_THEN_BINARY = """diff --git a/billing.py b/billing.py
index abc1234..def5678 100644
--- a/billing.py
+++ b/billing.py
@@ -1,2 +1,2 @@ def f():
 def f():
-    return 1
+    return 2
diff --git a/image.png b/image.png
index 1234567..89abcde 100644
Binary files a/image.png and b/image.png differ
"""

BINARY_ONLY = """diff --git a/image.png b/image.png
index 1234567..89abcde 100644
Binary files a/image.png and b/image.png differ
"""


def test_empty_diff_returns_no_chunks():
    assert chunk_diff("") == []


def test_binary_then_text_diff_does_not_crash_and_skips_the_binary_file():
    chunks = chunk_diff(BINARY_THEN_TEXT)

    assert [c.file_path for c in chunks] == ["billing.py"]
    assert chunks[0].changed_lines == [2]


def test_text_then_binary_diff_does_not_crash_and_skips_the_binary_file():
    chunks = chunk_diff(TEXT_THEN_BINARY)

    assert [c.file_path for c in chunks] == ["billing.py"]
    assert chunks[0].changed_lines == [2]


def test_binary_only_diff_produces_no_chunks():
    assert chunk_diff(BINARY_ONLY) == []


def test_plain_unified_diff_without_git_headers_is_unaffected():
    # the simpler "--- a/x\n+++ b/x"-only format (no "diff --git" line) used
    # throughout this codebase's other tests must keep working unchanged.
    diff_text = "--- a/billing.py\n+++ b/billing.py\n@@ -1,2 +1,2 @@ def f():\n def f():\n-    return 1\n+    return 2\n"
    chunks = chunk_diff(diff_text)

    assert [c.file_path for c in chunks] == ["billing.py"]
