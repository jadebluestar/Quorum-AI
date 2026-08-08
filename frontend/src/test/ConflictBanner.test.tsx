import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ConflictBanner } from "../components/ConflictBanner";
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
    conditions: null,
    escalate_to_human: false,
    combined_suggestion: null,
    debate_log: [
      { finding_a_defense: "defense A", finding_b_defense: "defense B" },
      { finding_a_rebuttal: "rebuttal A", finding_b_rebuttal: "rebuttal B" },
      { trade_off_summary: "Security risk outweighs the performance cost here." },
    ],
    human_override_choice: null,
    human_override_patch: null,
    resolved_by_human_at: null,
    ...overrides,
  };
}

describe("ConflictBanner", () => {
  it("renders a summary of which agents disagreed and where", () => {
    const findingA = makeFinding({ agent_name: "security" });
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    render(<ConflictBanner conflict={makeConflict()} findingA={findingA} findingB={findingB} />);

    expect(screen.getByText(/security and performance disagreed on app.py:2/)).toBeInTheDocument();
    expect(screen.getByText(/Resolved: security \(confidence 75%\)/)).toBeInTheDocument();
  });

  it("shows an escalated message instead of a winner when escalate_to_human is true", () => {
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    render(
      <ConflictBanner
        conflict={makeConflict({ escalate_to_human: true, winning_agent: null })}
        findingA={findingA}
        findingB={findingB}
      />
    );

    expect(screen.getByText("Escalated to human review")).toBeInTheDocument();
  });

  it("opens the debate modal when 'View debate' is clicked", async () => {
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    render(<ConflictBanner conflict={makeConflict()} findingA={findingA} findingB={findingB} />);

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(screen.getByText("View debate"));
    expect(screen.getByRole("dialog", { name: "Conflict debate" })).toBeInTheDocument();
  });

  it("closes the debate modal when the close button is clicked", async () => {
    const user = userEvent.setup();
    const findingA = makeFinding();
    const findingB = makeFinding({ id: "fb", agent_name: "performance" });

    render(<ConflictBanner conflict={makeConflict()} findingA={findingA} findingB={findingB} />);

    await user.click(screen.getByText("View debate"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await user.click(screen.getByLabelText("Close"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
