#!/usr/bin/env python3
"""Weekend 16 ablation study: A -> B -> C -> D, each stage adding one more
capability, all measured against the same 20-sample Defects4J-style
dataset (benchmarks/datasets/defects4j_style.json, 10 samples added this
weekend to reach the plan's "20 Defects4J samples" target) for a true
apples-to-apples chain.

    A: BugAgentV0 only, static stage.
    B: all 5 agents, static stage, no conflict detection/synthesis -- raw
       findings from asyncio.gather-style parallel agents (reuses eval.py's
       own "--agent all" path).
    C: B + real conflict detection (spatial+MiniLM, no LLM involved) and
       conflict *resolution* via a deterministic heuristic stub, not the
       real 3-turn LLM debate (app/agents/conflict_resolver.py) -- no
       OPENAI_API_KEY in this environment, same limitation Weekend 8 and
       every LLM-stage benchmark since have documented. The heuristic
       (higher static confidence wins; a near-tie escalates) measures what
       *excluding a conflict's loser* contributes to precision, not debate
       quality, which needs a real LLM to assess.
    D: C + a simulated Learning-Agent weight adaptation (Weekend 13's real
       compute_ema_weight, not a new formula) from hand-picked simulated
       accept/reject signals -- shows the reranking effect on posting
       order, not new detections: category weights only reorder Synthesis's
       posting_order, they never filter it (only severity_thresholds does
       that), so D's precision/recall/F1 are identical to C's by
       construction. That's a real finding, not a bug in this script --
       see the printed summary's own note.

Every agent's LLM reasoning stage is off throughout (static stage only),
consistent with every other benchmark in this project run without a live
OPENAI_API_KEY -- see TASKS.md's W08/W16 entries.
"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents.base import FindingsObject  # noqa: E402
from app.agents.bug_agent import BugAgentV0  # noqa: E402
from app.agents.conflict_resolver import ConflictVerdictResult  # noqa: E402
from app.agents.learning_agent import compute_ema_weight  # noqa: E402
from app.agents.performance_agent import PerformanceAgentV0  # noqa: E402
from app.agents.quality_agent import CodeQualityAgent  # noqa: E402
from app.agents.security_agent import SecurityAgentV0  # noqa: E402
from app.agents.test_coverage_agent import TestCoverageAgent  # noqa: E402
from app.services.conflict_detection import detect_conflicts  # noqa: E402
from app.services.synthesis import DEFAULT_CATEGORY_WEIGHTS, synthesize  # noqa: E402
from eval import LINE_TOLERANCE, build_context, load_dataset  # noqa: E402

DATASET_PATH = str(Path(__file__).parent / "datasets" / "defects4j_style.json")

# Hand-picked, clearly synthetic (not real reviewer behavior) accept/reject
# counts feeding Ablation D's simulated weight adaptation -- SECURITY
# consistently accepted, PERFORMANCE consistently rejected, matching the
# same shape as Weekend 13's own 30-signal simulation test.
SIMULATED_SIGNALS = {"SECURITY": (10, 2), "PERFORMANCE": (2, 10)}


def _overlaps(finding: FindingsObject, expected_line: int) -> bool:
    return finding.line_start - LINE_TOLERANCE <= expected_line <= finding.line_end + LINE_TOLERANCE


def _make_agents():
    return [BugAgentV0(), SecurityAgentV0(), PerformanceAgentV0(), CodeQualityAgent(), TestCoverageAgent()]


def _static_findings(context: dict) -> list[FindingsObject]:
    findings = []
    for agent in _make_agents():
        findings.extend(agent.run_static_stage(context))
    return findings


def _heuristic_resolve(finding_a: FindingsObject, finding_b: FindingsObject) -> ConflictVerdictResult:
    """Deterministic stand-in for the real 3-turn LLM debate (Weekend 10)
    -- see module docstring. Not a quality measurement of resolution
    itself, only of what excluding *a* loser contributes."""
    if abs(finding_a.confidence - finding_b.confidence) < 0.05:
        return ConflictVerdictResult(
            winning_agent=None, confidence=0.5, trade_off_summary="heuristic stub: too close to call",
            conditions=None, escalate_to_human=True, combined_suggestion=None, debate_log=[],
        )
    winner = finding_a if finding_a.confidence > finding_b.confidence else finding_b
    return ConflictVerdictResult(
        winning_agent=winner.agent_name, confidence=max(finding_a.confidence, finding_b.confidence),
        trade_off_summary="heuristic stub: higher static confidence wins", conditions=None,
        escalate_to_human=False, combined_suggestion=None, debate_log=[],
    )


def _score(samples_findings: list[list[FindingsObject]], dataset: list[dict]) -> dict:
    tp = fp = fn = 0
    for sample, findings in zip(dataset, samples_findings):
        expected = sample.get("expected")
        expected_category = expected["category"] if expected else None
        expected_line = expected["line"] if expected else None
        matching = [
            f for f in findings
            if expected_line is not None and f.category == expected_category and _overlaps(f, expected_line)
        ]
        if expected_line is not None:
            tp += 1 if matching else 0
            fn += 0 if matching else 1
        fp += len(findings) - len(matching)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3)}


def run_ablation_a(dataset: list[dict]) -> dict:
    agent = BugAgentV0()
    all_findings = [agent.run_static_stage(build_context(s)) for s in dataset]
    return _score(all_findings, dataset)


def run_ablation_b(dataset: list[dict]) -> tuple[dict, list[list[FindingsObject]]]:
    all_findings = [_static_findings(build_context(s)) for s in dataset]
    return _score(all_findings, dataset), all_findings


def run_ablation_c(dataset: list[dict], b_findings: list[list[FindingsObject]]):
    total_conflicts = 0
    total_escalated = 0
    filtered_findings = []

    for findings in b_findings:
        conflicts = detect_conflicts(findings)
        total_conflicts += len(conflicts)
        losing_indices: set[int] = set()

        for pair in conflicts:
            finding_a = findings[pair.finding_a_index]
            finding_b = findings[pair.finding_b_index]
            verdict = _heuristic_resolve(finding_a, finding_b)
            if verdict.escalate_to_human:
                total_escalated += 1
                continue
            loser_index = pair.finding_b_index if verdict.winning_agent == finding_a.agent_name else pair.finding_a_index
            losing_indices.add(loser_index)

        filtered_findings.append([f for i, f in enumerate(findings) if i not in losing_indices])

    stats = {"conflicts_detected": total_conflicts, "escalated_to_human": total_escalated}
    return _score(filtered_findings, dataset), stats, filtered_findings


def run_ablation_d(dataset: list[dict], c_findings: list[list[FindingsObject]]):
    weights = dict(DEFAULT_CATEGORY_WEIGHTS)
    for category, (accept, reject) in SIMULATED_SIGNALS.items():
        acceptance_rate = accept / (accept + reject)
        weights[category] = round(compute_ema_weight(weights[category], acceptance_rate, alpha=0.3), 3)

    default_top_category = Counter()
    reweighted_top_category = Counter()
    for findings in c_findings:
        if not findings:
            continue
        default_order = synthesize(findings, category_weights=DEFAULT_CATEGORY_WEIGHTS).posting_order
        reweighted_order = synthesize(findings, category_weights=weights).posting_order
        if default_order:
            default_top_category[findings[default_order[0]].category] += 1
        if reweighted_order:
            reweighted_top_category[findings[reweighted_order[0]].category] += 1

    stats = {
        "adapted_weights": weights,
        "default_top_category_distribution": dict(default_top_category),
        "reweighted_top_category_distribution": dict(reweighted_top_category),
    }
    # Same findings as C -- weighting reorders posting_order, it never
    # filters it, so the detection score is unchanged by construction.
    return _score(c_findings, dataset), stats


def _demo_finding(agent_name: str, category: str, title: str, *, confidence: float, impact_score: float | None = None) -> FindingsObject:
    return FindingsObject(
        agent_name=agent_name, category=category, severity="high", confidence=confidence,
        file_path="app.py", line_start=10, line_end=10, title=title, description="", impact_score=impact_score,
    )


def demonstrate_conflict_and_learning_mechanics() -> None:
    """The Defects4J-style dataset's samples are each a single minimal
    function with one seeded bug -- by design (see benchmarks/datasets/
    defects4j_style.json), they essentially never produce multiple agents'
    findings landing on the *same* location, so C/D's real chain above
    reports 0 detected conflicts and identical top-category distributions
    -- an honest property of that dataset, not a broken mechanism. This
    demonstrates C and D's actual mechanics separately, reusing the exact
    calibrated conflict pair from tests/test_conflict_detection.py's
    DIFFERENT_TOPIC_PAIRS (real MiniLM similarity, not hand-waved).
    """
    print("\n--- Mechanism demonstration (not part of the A-D scoring above) ---")
    print("Two co-located findings from different agents, calibrated as a real conflict:")

    # impact_score=8.0 makes PERFORMANCE outrank SECURITY under equal
    # weights (rank_key: 8.0 vs the SECURITY severity/confidence fallback,
    # 7.5*0.6=4.5) -- picked so the reweighting loop below has an actual
    # order to flip, the same way test_synthesis.py's own preference-weight
    # test is set up.
    security_finding = _demo_finding("security", "SECURITY", "Hardcoded AWS access key detected.", confidence=0.6)
    performance_finding = _demo_finding(
        "performance", "PERFORMANCE", "This loop could be optimized to avoid O(n^2) behavior.",
        confidence=0.9, impact_score=8.0,
    )
    findings = [security_finding, performance_finding]

    conflicts = detect_conflicts(findings)
    print(f"  conflicts detected: {len(conflicts)} (expected 1 -- these two are calibrated to disagree)")

    if conflicts:
        verdict = _heuristic_resolve(security_finding, performance_finding)
        print(f"  heuristic verdict: winner={verdict.winning_agent!r}, escalate={verdict.escalate_to_human}")
        print("  (the real system would run a 3-turn LLM debate here -- app/agents/conflict_resolver.py --")
        print("   not available without OPENAI_API_KEY; this heuristic only demonstrates exclusion mechanics)")

    default_order = synthesize(findings, category_weights=DEFAULT_CATEGORY_WEIGHTS).posting_order
    print(f"  default posting order (by category): {[findings[i].category for i in default_order]}")

    # A single simulated night's signals only *nudges* the weight (Weekend
    # 13's EMA is deliberately conservative -- see ARCHITECTURE.md §5l) --
    # showing one round "flip" the order would misrepresent how gradual the
    # real system actually is. Instead, simulate the *same* nightly signal
    # pattern repeating (a team consistently accepting SECURITY findings
    # and rejecting PERFORMANCE ones night after night) and report which
    # night, if any, the posting order actually flips -- the honest,
    # realistic way this would play out in production.
    weights = dict(DEFAULT_CATEGORY_WEIGHTS)
    flipped_on_night = None
    for night in range(1, 11):
        weights["SECURITY"] = compute_ema_weight(weights["SECURITY"], 10 / 12, alpha=0.3)
        weights["PERFORMANCE"] = compute_ema_weight(weights["PERFORMANCE"], 2 / 12, alpha=0.3)
        order = synthesize(findings, category_weights=weights).posting_order
        if findings[order[0]].category == "SECURITY" and flipped_on_night is None:
            flipped_on_night = night

    rounded_weights = {k: round(v, 3) for k, v in weights.items()}
    if flipped_on_night:
        print(
            f"  simulating the same accept/reject pattern nightly: posting order flips to SECURITY-first "
            f"on night {flipped_on_night} of consistent signal"
        )
    else:
        print("  simulating 10 nights of the same accept/reject pattern: order never flips (weights move too slowly)")
    print(f"  weights after 10 simulated nights: SECURITY={rounded_weights['SECURITY']}, PERFORMANCE={rounded_weights['PERFORMANCE']}")


def main() -> int:
    dataset = load_dataset(DATASET_PATH)
    print(f"dataset={DATASET_PATH} ({len(dataset)} samples)\n")

    score_a = run_ablation_a(dataset)
    print(f"A (Bug agent only):        {score_a}")

    score_b, b_findings = run_ablation_b(dataset)
    print(f"B (5 agents, no conflict): {score_b}")

    score_c, stats_c, c_findings = run_ablation_c(dataset, b_findings)
    print(f"C (+ conflict resolution): {score_c}  {stats_c}")

    score_d, stats_d = run_ablation_d(dataset, c_findings)
    print(f"D (+ learning loop):       {score_d}")
    print(f"  adapted_weights: {stats_d['adapted_weights']}")
    print(f"  top-category distribution, default weights:    {stats_d['default_top_category_distribution']}")
    print(f"  top-category distribution, reweighted:          {stats_d['reweighted_top_category_distribution']}")

    print("\n| Config | Precision | Recall | F1 | Notes |")
    print("|---|---|---|---|---|")
    print(f"| A: Bug agent only | {score_a['precision']} | {score_a['recall']} | {score_a['f1']} | static-only, no LLM |")
    print(f"| B: 5 agents | {score_b['precision']} | {score_b['recall']} | {score_b['f1']} | raw findings, unfiltered |")
    print(
        f"| C: + conflict resolution | {score_c['precision']} | {score_c['recall']} | {score_c['f1']} "
        f"| {stats_c['conflicts_detected']} conflicts detected, {stats_c['escalated_to_human']} escalated |"
    )
    print(
        f"| D: + learning loop | {score_d['precision']} | {score_d['recall']} | {score_d['f1']} "
        f"| ranking only — see adapted_weights above |"
    )

    demonstrate_conflict_and_learning_mechanics()
    return 0


if __name__ == "__main__":
    sys.exit(main())
