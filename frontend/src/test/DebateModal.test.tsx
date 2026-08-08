import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { DebateModal } from "../components/DebateModal";
import type { Conflict, Finding } from "../types";

function makeFinding(overrides: Partial<Finding> = {}): Finding {
  return {
    id: "fa",
    agent_name: "security",
    category: "SECURITY",
    severity: "high",
    confidence: 0.8,
    cvss_score: 7.0,
    cwe_id: null,
    impact_score: null,
    file_path: "app.py",
    line_start: 2,
    line_end: 2,
    title: "finding",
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
    finding_a_id: "fa",
    finding_b_id: "fb",
    winning_agent: "security",
    confidence: 0.75,
    trade_off_summary: "Security risk outweighs the performance cost here.",
    conditions: "Only if the endpoint is public-facing.",
    escalate_to_human: false,
    combined_suggestion: null,
    debate_log: [
      { finding_a_defense: "This is a real credential leak.", finding_b_defense: "This loop is O(n^2) under load." },
      { finding_a_rebuttal: "The perf cost is negligible next to a credential leak.", finding_b_rebuttal: "Fair, but still worth a follow-up." },
      { trade_off_summary: "Security risk outweighs the performance cost here." },
    ],
    ...overrides,
  };
}

describe("DebateModal", () => {
  it("renders all 3 turns as a chat-style thread", () => {
    const findingA = makeFinding({ agent_name: "security" });
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    render(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getByText("This is a real credential leak.")).toBeInTheDocument();
    expect(screen.getByText("This loop is O(n^2) under load.")).toBeInTheDocument();
    expect(screen.getByText("The perf cost is negligible next to a credential leak.")).toBeInTheDocument();
    expect(screen.getByText("Fair, but still worth a follow-up.")).toBeInTheDocument();
    expect(screen.getByText("Judge's verdict")).toBeInTheDocument();
    expect(screen.getAllByText("Security risk outweighs the performance cost here.").length).toBeGreaterThan(0);
    expect(screen.getByText(/Conditions: Only if the endpoint is public-facing\./)).toBeInTheDocument();
  });

  it("shows the winner and confidence when not escalated", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    render(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getByText(/Winner: security \(confidence 75%\)/)).toBeInTheDocument();
  });

  it("shows an escalation message instead of a winner when escalated", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    render(
      <DebateModal
        conflict={makeConflict({ escalate_to_human: true })}
        findingA={findingA}
        findingB={findingB}
        onClose={() => {}}
      />
    );

    expect(screen.getByText(/Escalated to human review/)).toBeInTheDocument();
  });

  it("falls back to 'No response recorded' for a missing turn field", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });
    const conflict = makeConflict({ debate_log: [{}, {}, {}] });

    render(<DebateModal conflict={conflict} findingA={findingA} findingB={findingB} onClose={() => {}} />);

    expect(screen.getAllByText("No response recorded").length).toBeGreaterThan(0);
  });

  it("calls onClose when the close button is clicked", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    render(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={onClose} />);
    await user.click(screen.getByLabelText("Close"));

    expect(onClose).toHaveBeenCalledOnce();
  });

  it("calls onClose when the backdrop is clicked", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb" });

    render(<DebateModal conflict={makeConflict()} findingA={findingA} findingB={findingB} onClose={onClose} />);
    await user.click(screen.getByRole("dialog"));

    expect(onClose).toHaveBeenCalledOnce();
  });
});
