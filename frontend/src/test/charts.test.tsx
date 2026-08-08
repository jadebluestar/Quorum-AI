import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AcceptanceLineChart } from "../components/AcceptanceLineChart";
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
