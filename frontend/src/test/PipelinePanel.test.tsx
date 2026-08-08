import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PipelinePanel } from "../components/PipelinePanel";

describe("PipelinePanel", () => {
  it("renders nothing when there's no latency data yet", () => {
    const { container } = render(<PipelinePanel latencyBreakdown={null} queuePriority={null} />);
    expect(container.firstChild).toBeNull();
  });

  it("shows total time in the collapsed summary and expands to per-stage detail on click", async () => {
    const user = userEvent.setup();
    render(
      <PipelinePanel
        latencyBreakdown={{
          ingest_seconds: 1.2,
          per_agent_seconds: { bug: 3.1, security: 4.5 },
          agents_wall_seconds: 4.5,
          conflict_seconds: 2.0,
          synthesis_seconds: 0.3,
          posting_seconds: 0.8,
          total_seconds: 8.8,
        }}
        queuePriority="high"
      />
    );

    expect(screen.getByText(/ran in 8.8s on the high-priority background queue/)).toBeInTheDocument();
    expect(screen.queryByText("agent: bug")).not.toBeInTheDocument();

    await user.click(screen.getByText(/Show pipeline details/));

    expect(screen.getByText("agent: bug")).toBeInTheDocument();
    expect(screen.getByText("agent: security")).toBeInTheDocument();
  });
});
