import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AcceptanceLineChart } from "../components/AcceptanceLineChart";
import { computeMergeTimeBadge, MergeTimeChart } from "../components/MergeTimeChart";
import { SeverityPieChart } from "../components/SeverityPieChart";
import { TopCategoriesBarChart } from "../components/TopCategoriesBarChart";

// jsdom has no real layout engine, so Recharts' ResponsiveContainer mounts
// at 0x0 and never renders its SVG internals (see src/test/setup.ts's
// ResizeObserver stub) — these tests cover what's actually verifiable
// under jsdom: the empty-state fallback (no chart library involved at
// all) and that the chart mounts without throwing given real data.
// Deep rendering (are the right slices/bars present) isn't practically
// testable here; that's a manual/visual check, same as Monaco (Weekend 14).

describe("SeverityPieChart", () => {
  it("shows an empty-state message when there are no findings", () => {
    render(<SeverityPieChart counts={[]} />);
    expect(screen.getByText("No active findings yet.")).toBeInTheDocument();
  });

  it("mounts the chart container without crashing given data", () => {
    const { getByTestId } = render(
      <SeverityPieChart counts={[{ severity: "high", count: 3 }, { severity: "low", count: 1 }]} />
    );
    expect(getByTestId("severity-pie-chart")).toBeInTheDocument();
  });
});

describe("TopCategoriesBarChart", () => {
  it("shows an empty-state message when there are no findings", () => {
    render(<TopCategoriesBarChart counts={[]} />);
    expect(screen.getByText("No active findings yet.")).toBeInTheDocument();
  });

  it("mounts the chart container without crashing given data", () => {
    const { getByTestId } = render(<TopCategoriesBarChart counts={[{ category: "SECURITY", count: 5 }]} />);
    expect(getByTestId("top-categories-chart")).toBeInTheDocument();
  });
});

describe("AcceptanceLineChart", () => {
  it("mounts the chart container without crashing given data with gaps", () => {
    const { getByTestId } = render(
      <AcceptanceLineChart
        points={[
          { date: "2026-07-01", accepted: 1, rejected: 0, rate: 1 },
          { date: "2026-07-02", accepted: 0, rejected: 0, rate: null },
        ]}
      />
    );
    expect(getByTestId("acceptance-line-chart")).toBeInTheDocument();
  });
});

describe("MergeTimeChart", () => {
  it("mounts the chart container without crashing given data with gaps", () => {
    const { getByTestId } = render(
      <MergeTimeChart
        points={[
          { date: "2026-07-01", reviewed_avg_hours: 4, not_reviewed_avg_hours: 10 },
          { date: "2026-07-02", reviewed_avg_hours: null, not_reviewed_avg_hours: null },
        ]}
      />
    );
    expect(getByTestId("merge-time-chart")).toBeInTheDocument();
    expect(screen.getByText("Quorum reviewed")).toBeInTheDocument();
    expect(screen.getByText("Not reviewed")).toBeInTheDocument();
  });
});

describe("computeMergeTimeBadge", () => {
  it("returns a 'good' badge when reviewed PRs merge faster on average", () => {
    const badge = computeMergeTimeBadge([
      { date: "2026-07-01", reviewed_avg_hours: 4, not_reviewed_avg_hours: 10 },
    ]);

    expect(badge?.tone).toBe("good");
    expect(badge?.message).toContain("saves");
    expect(badge?.message).toContain("6");
  });

  it("returns a 'warning' badge when reviewed PRs merge slower on average", () => {
    const badge = computeMergeTimeBadge([
      { date: "2026-07-01", reviewed_avg_hours: 12, not_reviewed_avg_hours: 5 },
    ]);

    expect(badge?.tone).toBe("warning");
    expect(badge?.message).toContain("Warning");
  });

  it("averages across every non-null point in the window, not just the last one", () => {
    const badge = computeMergeTimeBadge([
      { date: "2026-07-01", reviewed_avg_hours: 2, not_reviewed_avg_hours: 10 },
      { date: "2026-07-02", reviewed_avg_hours: 6, not_reviewed_avg_hours: 10 },
      { date: "2026-07-03", reviewed_avg_hours: null, not_reviewed_avg_hours: null },
    ]);

    // reviewed avg = 4, not_reviewed avg = 10 -> saves 6h
    expect(badge?.message).toContain("6");
  });

  it("returns null when there isn't at least one data point in each series", () => {
    expect(computeMergeTimeBadge([{ date: "2026-07-01", reviewed_avg_hours: null, not_reviewed_avg_hours: null }])).toBeNull();
    expect(computeMergeTimeBadge([{ date: "2026-07-01", reviewed_avg_hours: 4, not_reviewed_avg_hours: null }])).toBeNull();
    expect(computeMergeTimeBadge([])).toBeNull();
  });
});
