import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { FindingCard } from "../components/FindingCard";
import type { Finding } from "../types";

function makeFinding(overrides: Partial<Finding> = {}): Finding {
  return {
    id: "f1",
    agent_name: "security",
    category: "SECURITY",
    severity: "high",
    confidence: 0.82,
    cvss_score: 7.5,
    cwe_id: "CWE-798",
    impact_score: null,
    file_path: "app/auth.py",
    line_start: 10,
    line_end: 12,
    title: "Hardcoded AWS access key",
    description: "This looks like a hardcoded AWS credential in the source.",
    suggested_diff: null,
    reasoning: null,
    status: "active",
    ...overrides,
  };
}

describe("FindingCard", () => {
  it("renders category, severity, title, description, and confidence", () => {
    render(<FindingCard finding={makeFinding()} />);

    expect(screen.getByText("SECURITY")).toBeInTheDocument();
    expect(screen.getByText("high")).toBeInTheDocument();
    expect(screen.getByText("Hardcoded AWS access key")).toBeInTheDocument();
    expect(screen.getByText(/hardcoded AWS credential/)).toBeInTheDocument();
    expect(screen.getByText("82% confidence")).toBeInTheDocument();
    expect(screen.getByText("CVSS 7.5 · CWE-798")).toBeInTheDocument();
    expect(screen.getByText("app/auth.py:10-12")).toBeInTheDocument();
  });

  it("shows a single line location without a range when line_start equals line_end", () => {
    render(<FindingCard finding={makeFinding({ line_start: 5, line_end: 5 })} />);
    expect(screen.getByText("app/auth.py:5")).toBeInTheDocument();
  });

  it("renders the suggested diff when present", () => {
    render(<FindingCard finding={makeFinding({ suggested_diff: "hashlib.sha256(x)" })} />);
    expect(screen.getByText("hashlib.sha256(x)")).toBeInTheDocument();
  });

  it("does not render a 'How to fix' section when there is no reasoning", () => {
    render(<FindingCard finding={makeFinding({ reasoning: null })} />);
    expect(screen.queryByText("How to fix")).not.toBeInTheDocument();
    expect(screen.queryByText("Why")).not.toBeInTheDocument();
  });

  it("shows reasoning directly, labeled 'How to fix', when there is no suggested diff", () => {
    render(<FindingCard finding={makeFinding({ reasoning: "This key matches AWS's known access-key prefix." })} />);

    expect(screen.getByText("How to fix")).toBeInTheDocument();
    expect(screen.getByText(/matches AWS's known access-key prefix/)).toBeInTheDocument();
  });

  it("labels reasoning 'Why' (not 'How to fix') when a suggested diff is already shown", () => {
    render(
      <FindingCard
        finding={makeFinding({
          suggested_diff: "hashlib.sha256(x)",
          reasoning: "This key matches AWS's known access-key prefix.",
        })}
      />
    );

    expect(screen.getByText("Suggested fix")).toBeInTheDocument();
    expect(screen.getByText("Why")).toBeInTheDocument();
    expect(screen.queryByText("How to fix")).not.toBeInTheDocument();
  });
});
