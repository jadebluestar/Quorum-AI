import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { VerdictBanner } from "../components/VerdictBanner";
import type { Conflict, Finding } from "../types";

function makeFinding(severity: Finding["severity"], overrides: Partial<Finding> = {}): Finding {
  return {
    id: `f-${severity}-${Math.random()}`,
    agent_name: "security",
    category: "SECURITY",
    severity,
    confidence: 0.8,
    cvss_score: null,
    cwe_id: null,
    impact_score: null,
    file_path: "a.py",
    line_start: 1,
    line_end: 1,
    title: "t",
    description: "d",
    suggested_diff: null,
    reasoning: null,
    status: "active",
    ...overrides,
  };
}

function makeConflict(overrides: Partial<Conflict> = {}): Conflict {
  return {
    id: "c1",
    finding_a_id: "a",
    finding_b_id: "b",
    winning_agent: "security",
    confidence: 0.8,
    trade_off_summary: "t",
    conditions: null,
    escalate_to_human: false,
    combined_suggestion: null,
    debate_log: null,
    human_override_choice: null,
    human_override_patch: null,
    resolved_by_human_at: null,
    ...overrides,
  };
}

describe("VerdictBanner", () => {
  it("leads with critical when any critical finding is present", () => {
    render(<VerdictBanner activeFindings={[makeFinding("critical"), makeFinding("low")]} conflicts={[]} />);
    expect(screen.getByText(/1 critical issue found — don't merge/)).toBeInTheDocument();
  });

  it("leads with high when no critical but high is present", () => {
    render(<VerdictBanner activeFindings={[makeFinding("high"), makeFinding("high"), makeFinding("medium")]} conflicts={[]} />);
    expect(screen.getByText(/2 high-severity issues — review before merging/)).toBeInTheDocument();
  });

  it("leads with medium when only medium/low present", () => {
    render(<VerdictBanner activeFindings={[makeFinding("medium")]} conflicts={[]} />);
    expect(screen.getByText(/1 medium-severity item to consider — nothing blocking/)).toBeInTheDocument();
  });

  it("says safe to merge when only low-severity findings exist", () => {
    render(<VerdictBanner activeFindings={[makeFinding("low")]} conflicts={[]} />);
    expect(screen.getByText(/Only minor \(low-severity\) notes — looks safe to merge/)).toBeInTheDocument();
  });

  it("says safe to merge when there are no findings at all", () => {
    render(<VerdictBanner activeFindings={[]} conflicts={[]} />);
    expect(screen.getByText("No open findings — looks safe to merge")).toBeInTheDocument();
  });

  it("calls out escalated conflicts separately from the severity verdict", () => {
    render(
      <VerdictBanner
        activeFindings={[makeFinding("low")]}
        conflicts={[makeConflict({ escalate_to_human: true }), makeConflict({ escalate_to_human: false })]}
      />
    );
    expect(screen.getByText(/1 conflict escalated for your judgment/)).toBeInTheDocument();
  });

  it("does not mention conflicts when none are escalated", () => {
    render(<VerdictBanner activeFindings={[]} conflicts={[makeConflict({ escalate_to_human: false })]} />);
    expect(screen.queryByText(/escalated for your judgment/)).not.toBeInTheDocument();
  });
});
