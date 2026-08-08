import json
import os
import tempfile

from eval import (
    EvalResult,
    SampleResult,
    build_context,
    evaluate,
    precision_at_confidence,
    recall_at_precision,
    top_false_positive_titles,
)

EVAL_SNIPPET = """def run_command(user_input):
    eval(user_input)
    return None
"""


def _tmp_dataset(samples: list[dict]) -> str:
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(samples, f)
    return path


def test_build_context_shapes_a_valid_agent_context():
    sample = {"file_path": "sample.py", "source": "def f():\n    return 1\n"}
    context = build_context(sample)

    assert context["file_path"] == "sample.py"
    assert context["surrounding_context"] == sample["source"]
    assert context["surrounding_context_start_line"] == 1
    assert context["changed_lines"] == [1, 2]
    assert context["ast_annotations"] == []


def test_evaluate_true_positive_on_real_bug_agent():
    dataset_path = _tmp_dataset(
        [
            {
                "id": "eval_usage",
                "file_path": "eval_usage.py",
                "source": EVAL_SNIPPET,
                "expected": {"category": "BUG", "line": 2},
            }
        ]
    )
    try:
        result = evaluate(["bug"], dataset_path, stage="static")
    finally:
        os.unlink(dataset_path)

    assert result.true_positives == 1
    assert result.false_negatives == 0
    assert result.recall == 1.0


def test_evaluate_false_negative_on_clean_sample_expecting_a_finding():
    dataset_path = _tmp_dataset(
        [
            {
                "id": "clean_but_expected",
                "file_path": "clean.py",
                "source": "def add(a, b):\n    return a + b\n",
                "expected": {"category": "BUG", "line": 2},
            }
        ]
    )
    try:
        result = evaluate(["bug"], dataset_path, stage="static")
    finally:
        os.unlink(dataset_path)

    assert result.true_positives == 0
    assert result.false_negatives == 1
    assert result.recall == 0.0


def test_evaluate_negative_sample_with_no_findings_has_no_false_positive():
    dataset_path = _tmp_dataset(
        [{"id": "clean", "file_path": "clean.py", "source": "def add(a, b):\n    return a + b\n", "expected": None}]
    )
    try:
        result = evaluate(["bug"], dataset_path, stage="static")
    finally:
        os.unlink(dataset_path)

    assert result.false_positives == 0
    assert result.samples[0].num_findings == 0


def _make_result(samples: list[SampleResult]) -> EvalResult:
    return EvalResult(agent_names=["bug"], dataset_path="dummy.json", samples=samples)


def test_precision_recall_f1_aggregate_properties():
    result = _make_result(
        [
            SampleResult("s1", "BUG", 1, found=True, matched_confidence=0.9, num_findings=1, num_false_positives=0),
            SampleResult("s2", "BUG", 1, found=False, matched_confidence=None, num_findings=1, num_false_positives=1),
            SampleResult("s3", "BUG", 1, found=True, matched_confidence=0.6, num_findings=1, num_false_positives=0),
        ]
    )

    assert result.true_positives == 2
    assert result.false_negatives == 1
    assert result.false_positives == 1
    assert round(result.precision, 3) == round(2 / 3, 3)
    assert round(result.recall, 3) == round(2 / 3, 3)


def test_recall_at_precision_finds_best_threshold_meeting_target():
    result = _make_result(
        [
            SampleResult("s1", "SECURITY", 1, found=True, matched_confidence=0.9, num_findings=1, num_false_positives=0),
            # s2's own true positive (confidence 0.6) is unrelated to its false
            # positive's own (lower) confidence 0.5 — thresholding one must not
            # silently exempt the other from precision.
            SampleResult(
                "s2", "SECURITY", 1, found=True, matched_confidence=0.6, num_findings=2, num_false_positives=1,
                false_positive_confidences=[0.5],
            ),
            SampleResult("s3", "SECURITY", 1, found=False, matched_confidence=None, num_findings=0, num_false_positives=0),
        ]
    )

    operating_point = recall_at_precision(result, target_precision=1.0)

    # at threshold=0.6, both s1 and s2's true positives qualify (tp=2) while
    # s2's false positive (confidence 0.5) falls below the threshold and
    # doesn't count against precision — precision=1.0, recall=2/3. Raising
    # the threshold to 0.9 only drops recall (to 1/3) for the same
    # precision, so 0.6 is the best operating point.
    assert operating_point["threshold"] == 0.6
    assert operating_point["precision"] == 1.0
    assert round(operating_point["recall"], 3) == round(2 / 3, 3)


def test_precision_at_confidence_excludes_findings_below_threshold():
    result = _make_result(
        [SampleResult("s1", "BUG", 1, found=True, matched_confidence=0.5, num_findings=1, num_false_positives=0)]
    )

    tp, fp, fn = precision_at_confidence(result, threshold=0.9)

    assert tp == 0
    assert fn == 1


def test_top_false_positive_titles_counts_and_ranks():
    result = _make_result(
        [
            SampleResult(
                "s1", None, None, found=False, matched_confidence=None, num_findings=2, num_false_positives=2,
                false_positive_titles=["noisy-check", "noisy-check"],
            ),
            SampleResult(
                "s2", None, None, found=False, matched_confidence=None, num_findings=1, num_false_positives=1,
                false_positive_titles=["rare-check"],
            ),
        ]
    )

    top = top_false_positive_titles(result, n=2)

    assert top[0] == ("noisy-check", 2)
    assert top[1] == ("rare-check", 1)
