import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../lib/useAuth";
import { ThemeProvider } from "../lib/useTheme";
import { PRReviewDetail } from "../pages/PRReviewDetail";
import type { ReviewDetail } from "../types";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

vi.mock("../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../lib/api")>("../lib/api");
  return { ...actual, apiFetch: apiFetchMock };
});

// Regression: a resolved conflict's two findings are never both "active"
// (the loser becomes "superseded", or both become "escalated" on
// escalation — see app/services/dashboard.py's get_review_detail comment
// and ARCHITECTURE.md §5p) — found via a real PR run where every conflict
// banner silently failed to render because of this. raw_diff is "" here
// on purpose so Monaco never mounts (see Weekend 14: Monaco isn't under
// RTL test).
const REVIEW_DETAIL: ReviewDetail = {
  id: "job-1",
  repository: { id: "repo-1", owner: "acme", name: "widgets", full_name: "acme/widgets" },
  pr_number: 7,
  pr_title: "Add caching",
  status: "completed",
  head_sha: "sha1",
  base_sha: "sha0",
  queue_priority: "normal",
  latency_breakdown: null,
  raw_diff: "",
  findings: [
    {
      id: "winner",
      agent_name: "security",
      category: "SECURITY",
      severity: "high",
      confidence: 0.9,
      cvss_score: 7.5,
      cwe_id: null,
      impact_score: null,
      file_path: "a.py",
      line_start: 1,
      line_end: 1,
      title: "Winner finding",
      description: "d",
      suggested_diff: null,
      reasoning: null,
      status: "active",
    },
    {
      id: "loser",
      agent_name: "quality",
      category: "QUALITY",
      severity: "low",
      confidence: 0.6,
      cvss_score: null,
      cwe_id: null,
      impact_score: 2.0,
      file_path: "a.py",
      line_start: 1,
      line_end: 1,
      title: "Loser finding",
      description: "d",
      suggested_diff: null,
      reasoning: null,
      status: "superseded",
    },
  ],
  conflicts: [
    {
      id: "conflict-1",
      finding_a_id: "winner",
      finding_b_id: "loser",
      winning_agent: "security",
      confidence: 0.8,
      trade_off_summary: "security wins",
      conditions: null,
      escalate_to_human: false,
      combined_suggestion: null,
      debate_log: [{}, {}, {}],
      human_override_choice: null,
      human_override_patch: null,
      resolved_by_human_at: null,
    },
  ],
};

function renderReviewDetail() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <MemoryRouter initialEntries={["/reviews/job-1"]}>
            <Routes>
              <Route path="/reviews/:reviewJobId" element={<PRReviewDetail />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

describe("PRReviewDetail conflict visibility", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiFetchMock.mockResolvedValue(REVIEW_DETAIL);
  });

  it("renders the conflict banner even though the loser isn't 'active'", async () => {
    renderReviewDetail();

    expect(await screen.findByTestId("conflict-banner")).toBeInTheDocument();
    expect(screen.getByText(/security and quality disagreed on a\.py:1/)).toBeInTheDocument();
  });

  it("only lists the active finding as a card, not the superseded one", async () => {
    renderReviewDetail();

    await screen.findByTestId("conflict-banner");
    expect(screen.getByText("Winner finding")).toBeInTheDocument();
    expect(screen.queryByText("Loser finding")).not.toBeInTheDocument();
  });
});
