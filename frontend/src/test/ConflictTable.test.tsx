import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { ConflictTable } from "../components/ConflictTable";
import type { ConflictTableRow } from "../types";

function makeConflict(overrides: Partial<ConflictTableRow> = {}): ConflictTableRow {
  return {
    id: "c1",
    review_job_id: "job1",
    pr_number: 42,
    winning_agent: "security",
    confidence: 0.82,
    escalate_to_human: false,
    trade_off_summary: "Security risk outweighs the performance cost.",
    created_at: "2026-07-01T00:00:00Z",
    ...overrides,
  };
}

function renderWithRouter(ui: React.ReactElement) {
  return render(<MemoryRouter>{ui}</MemoryRouter>);
}

describe("ConflictTable", () => {
  it("shows an empty state when there are no conflicts", () => {
    renderWithRouter(<ConflictTable conflicts={[]} />);
    expect(screen.getByText("No conflicts recorded yet.")).toBeInTheDocument();
  });

  it("renders a row per conflict with PR link, outcome, and confidence", () => {
    renderWithRouter(<ConflictTable conflicts={[makeConflict()]} />);

    const link = screen.getByText("#42");
    expect(link).toBeInTheDocument();
    expect(link.closest("a")).toHaveAttribute("href", "/reviews/job1");
    expect(screen.getByText("security")).toBeInTheDocument();
    expect(screen.getByText("82%")).toBeInTheDocument();
    expect(screen.getByText("Security risk outweighs the performance cost.")).toBeInTheDocument();
  });

  it("shows 'Escalated' instead of a winning agent when escalate_to_human is true", () => {
    renderWithRouter(<ConflictTable conflicts={[makeConflict({ escalate_to_human: true, winning_agent: null })]} />);

    expect(screen.getByText("Escalated")).toBeInTheDocument();
    expect(screen.queryByText("security")).not.toBeInTheDocument();
  });

  it("shows 'combined' when there's no winning agent and it wasn't escalated", () => {
    renderWithRouter(<ConflictTable conflicts={[makeConflict({ winning_agent: null })]} />);
    expect(screen.getByText("combined")).toBeInTheDocument();
  });
});
