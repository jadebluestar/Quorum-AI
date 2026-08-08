#!/usr/bin/env python3
"""Benchmark harness: agent(s) + a labeled dataset -> precision/recall/F1.

    python eval.py --agent security --dataset benchmarks/datasets/cvefixes_style.json \
        --output benchmarks/results/security_cvefixes.csv
    python eval.py --agent bug --dataset benchmarks/datasets/defects4j_style.json \
        --output benchmarks/results/bug_defects4j.csv
    python eval.py --agent all --dataset benchmarks/datasets/defects4j_style.json \
        --output benchmarks/results/baseline_B.csv

Dataset format (JSON): a list of samples —
    {"id": str, "file_path": str, "source": str,
     "expected": {"category": "BUG"|"SECURITY"|..., "line": int, "cwe_id": optional str} | null}
`expected: null` marks a clean/negative sample (nothing should be flagged there).

Default `--stage static` runs each agent's `run_static_stage()` — deterministic,
no LLM/network call, so this always runs in any environment. `--stage full`
runs the async `analyze()` (static + LLM) instead and needs a real
OPENAI_API_KEY; see TASKS.md W08 for why that isn't exercised by default here.

Reused as-is for the Weekend 16 ablation study (A/B/C/D configurations are
just different `--agent`/dataset combinations through this same tool).
"""

import argparse
import asyncio
import csv
import json
import sys
from collections import Counter
from dataclasses import dataclass, field

from app.agents.base import FindingsObject
from app.agents.bug_agent import BugAgentV0
from app.agents.performance_agent import PerformanceAgentV0
from app.agents.quality_agent import CodeQualityAgent
from app.agents.security_agent import SecurityAgentV0
from app.agents.test_coverage_agent import TestCoverageAgent

LINE_TOLERANCE = 2  # a finding "overlaps" expected['line'] within +/- this many lines

AGENT_REGISTRY = {
    "bug": BugAgentV0,
    "security": SecurityAgentV0,
    "performance": PerformanceAgentV0,
    "quality": CodeQualityAgent,
    "test_coverage": TestCoverageAgent,
}


@dataclass
class SampleResult:
    sample_id: str
    expected_category: str | None
    expected_line: int | None
    found: bool
    matched_confidence: float | None
    num_findings: int
    num_false_positives: int
    false_positive_titles: list[str] = field(default_factory=list)
    false_positive_confidences: list[float] = field(default_factory=list)


@dataclass
class EvalResult:
    agent_names: list[str]
    dataset_path: str
    samples: list[SampleResult]

    @property
    def true_positives(self) -> int:
        return sum(1 for s in self.samples if s.expected_line is not None and s.found)

    @property
    def false_negatives(self) -> int:
        return sum(1 for s in self.samples if s.expected_line is not None and not s.found)

    @property
    def false_positives(self) -> int:
        return sum(s.num_false_positives for s in self.samples)

    @property
    def precision(self) -> float:
        denom = self.true_positives + self.false_positives
        return self.true_positives / denom if denom else 0.0

    @property
    def recall(self) -> float:
        denom = self.true_positives + self.false_negatives
        return self.true_positives / denom if denom else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0


def load_dataset(path: str) -> list[dict]:
    with open(path) as f:
        return json.load(f)


def build_context(sample: dict) -> dict:
    source = sample["source"]
    return {
        "file_path": sample["file_path"],
        "surrounding_context": source,
        "surrounding_context_start_line": 1,
        "changed_lines": list(range(1, len(source.splitlines()) + 1)),
        "patch_text": "",
        "ast_annotations": [],
    }


def _overlaps(finding: FindingsObject, expected_line: int) -> bool:
    return finding.line_start - LINE_TOLERANCE <= expected_line <= finding.line_end + LINE_TOLERANCE


def _build_agents(agent_names: list[str]):
    return [AGENT_REGISTRY[name]() for name in agent_names]


def run_static(agents, context: dict) -> list[FindingsObject]:
    findings = []
    for agent in agents:
        findings.extend(agent.run_static_stage(context))
    return findings


async def run_full(agents, context: dict) -> list[FindingsObject]:
    results = await asyncio.gather(*(agent.analyze(context) for agent in agents))
    findings = []
    for r in results:
        findings.extend(r)
    return findings


def evaluate(agent_names: list[str], dataset_path: str, stage: str = "static") -> EvalResult:
    dataset = load_dataset(dataset_path)
    agents = _build_agents(agent_names)
    sample_results = []

    for sample in dataset:
        context = build_context(sample)
        if stage == "static":
            findings = run_static(agents, context)
        else:
            findings = asyncio.run(run_full(agents, context))

        expected = sample.get("expected")
        expected_category = expected["category"] if expected else None
        expected_line = expected["line"] if expected else None

        matching = [
            f
            for f in findings
            if expected_line is not None and f.category == expected_category and _overlaps(f, expected_line)
        ]
        false_positives = [f for f in findings if f not in matching]

        sample_results.append(
            SampleResult(
                sample_id=sample["id"],
                expected_category=expected_category,
                expected_line=expected_line,
                found=bool(matching),
                matched_confidence=max((f.confidence for f in matching), default=None),
                num_findings=len(findings),
                num_false_positives=len(false_positives),
                false_positive_titles=[f.title for f in false_positives],
                false_positive_confidences=[f.confidence for f in false_positives],
            )
        )

    return EvalResult(agent_names=agent_names, dataset_path=dataset_path, samples=sample_results)


def precision_at_confidence(result: EvalResult, threshold: float) -> tuple[int, int, int]:
    """(tp, fp, fn) counting only true positives whose matched_confidence
    clears `threshold`, and only false positives whose own confidence
    clears it too — a false positive in a sample that *also* has a
    qualifying true positive still counts against precision; it isn't
    excused just because that sample "counts as found" at this threshold.
    """
    tp = sum(
        1
        for s in result.samples
        if s.expected_line is not None and s.found and s.matched_confidence is not None and s.matched_confidence >= threshold
    )
    fn = sum(1 for s in result.samples if s.expected_line is not None) - tp
    fp = sum(sum(1 for c in s.false_positive_confidences if c >= threshold) for s in result.samples)
    return tp, fp, fn


def recall_at_precision(result: EvalResult, target_precision: float = 0.7) -> dict:
    """Sweep every distinct confidence value present as a threshold, and
    report the best recall achieved at a threshold whose precision is >=
    target_precision (the standard "recall at a precision operating point"
    read of a PR curve). Confidence values in this codebase are coarse
    (mostly one fixed value per static tool), so this is a small step
    function, not a smooth curve — reported as such rather than
    interpolated.
    """
    thresholds = sorted({s.matched_confidence for s in result.samples if s.matched_confidence is not None}, reverse=True)
    thresholds.append(0.0)

    best = {"threshold": None, "precision": 0.0, "recall": 0.0}
    for t in thresholds:
        tp, fp, fn = precision_at_confidence(result, t)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        if precision >= target_precision and recall > best["recall"]:
            best = {"threshold": t, "precision": precision, "recall": recall}

    return best


def top_false_positive_titles(result: EvalResult, n: int = 3) -> list[tuple[str, int]]:
    counter = Counter()
    for sample in result.samples:
        counter.update(sample.false_positive_titles)
    return counter.most_common(n)


def write_csv(result: EvalResult, output_path: str) -> None:
    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["sample_id", "expected_category", "expected_line", "found", "matched_confidence", "num_findings", "num_false_positives"])
        for s in result.samples:
            writer.writerow([s.sample_id, s.expected_category, s.expected_line, s.found, s.matched_confidence, s.num_findings, s.num_false_positives])
        writer.writerow([])
        writer.writerow(["SUMMARY", "agents", ",".join(result.agent_names)])
        writer.writerow(["", "true_positives", result.true_positives])
        writer.writerow(["", "false_negatives", result.false_negatives])
        writer.writerow(["", "false_positives", result.false_positives])
        writer.writerow(["", "precision", round(result.precision, 3)])
        writer.writerow(["", "recall", round(result.recall, 3)])
        writer.writerow(["", "f1", round(result.f1, 3)])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", required=True, choices=[*AGENT_REGISTRY.keys(), "all"])
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stage", default="static", choices=["static", "full"])
    parser.add_argument("--precision-target", type=float, default=0.7)
    args = parser.parse_args()

    agent_names = list(AGENT_REGISTRY.keys()) if args.agent == "all" else [args.agent]
    result = evaluate(agent_names, args.dataset, stage=args.stage)
    write_csv(result, args.output)

    print(f"agents={result.agent_names} dataset={args.dataset} stage={args.stage}")
    print(f"TP={result.true_positives} FN={result.false_negatives} FP={result.false_positives}")
    print(f"precision={result.precision:.3f} recall={result.recall:.3f} f1={result.f1:.3f}")

    operating_point = recall_at_precision(result, args.precision_target)
    print(f"recall @ precision>={args.precision_target}: {operating_point}")

    print("top false-positive titles:", top_false_positive_titles(result))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
