from app.services.diff_position import compute_diff_positions

DIFF = """--- a/billing.py
+++ b/billing.py
@@ -1,5 +1,5 @@ def compute_total(items):
 def compute_total(items):
     total = 0
     for item in items:
-        total += item.price
+        total += item.price * item.quantity
     return total
--- a/util.py
+++ b/util.py
@@ -10,3 +10,4 @@ def helper():
 def helper():
     x = 1
+    y = 2
     return x
"""


def test_position_counts_every_line_in_the_hunk():
    positions = compute_diff_positions(DIFF)

    # billing.py's hunk body: " def compute_total(items):" (pos1, target
    # line 1), " total = 0" (pos2, target line 2), " for item..." (pos3,
    # target line 3), "-  total += item.price" (pos4, no target line),
    # "+  total += ... quantity" (pos5, target line 4), " return total"
    # (pos6, target line 5).
    billing_positions = positions["billing.py"]
    assert billing_positions[1] == 1
    assert billing_positions[2] == 2
    assert billing_positions[3] == 3
    assert billing_positions[4] == 5  # the added line
    assert billing_positions[5] == 6


def test_position_resets_per_file():
    positions = compute_diff_positions(DIFF)

    util_positions = positions["util.py"]
    # util.py's own hunk starts a fresh position count at 1, independent of
    # billing.py's count ending at 6.
    assert util_positions[10] == 1
    assert util_positions[11] == 2
    assert util_positions[12] == 3
    assert util_positions[13] == 4


def test_unmapped_removed_only_line_has_no_target_position():
    positions = compute_diff_positions(DIFF)
    # the removed line ("total += item.price") has no target_line_no, so
    # it must not appear as a key anywhere in billing.py's mapping values
    # pointing at a line that doesn't exist in the new file.
    billing_positions = positions["billing.py"]
    assert sorted(billing_positions.keys()) == [1, 2, 3, 4, 5]
