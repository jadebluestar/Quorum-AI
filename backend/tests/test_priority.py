from app.services.priority import classify_queue_priority, total_changed_lines

SMALL_DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
"""


def _build_large_diff(num_functions: int = 60, lines_per_hunk: int = 20) -> str:
    parts = ["--- a/sample.py\n+++ b/sample.py\n"]
    line_cursor = 1
    for i in range(num_functions):
        body = [f" def func_{i}():"]
        for j in range(lines_per_hunk - 3):
            body.append(f"     step_{j} = {j}")
        body.append(f"-    return {i}")
        body.append(f"+    return {i} + 1")
        count = 1 + (lines_per_hunk - 3) + 1
        header = f"@@ -{line_cursor},{count} +{line_cursor},{count} @@ def func_{i}():\n"
        parts.append(header + "\n".join(body) + "\n")
        line_cursor += lines_per_hunk
    return "".join(parts)


def test_total_changed_lines_counts_added_and_removed():
    assert total_changed_lines(SMALL_DIFF) == 2


def test_small_diff_classified_high_priority():
    assert classify_queue_priority(SMALL_DIFF) == "high"


def test_large_diff_classified_normal_priority():
    large_diff = _build_large_diff()
    assert total_changed_lines(large_diff) >= 100
    assert classify_queue_priority(large_diff) == "normal"


def test_custom_threshold_is_respected():
    assert classify_queue_priority(SMALL_DIFF, max_lines=1) == "normal"
