import { useState } from "react";

import type { LatencyBreakdown } from "../types";

/** Proof this review actually ran through the async pipeline (webhook →
 * Celery/Redis queue → worker → Postgres), not just a description of the
 * architecture — real per-stage timing recorded by the worker process that
 * did the work (app/agents/tasks.py), not fabricated for display. */
export function PipelinePanel({
  latencyBreakdown,
  queuePriority,
}: {
  latencyBreakdown: LatencyBreakdown | null;
  queuePriority: string | null;
}) {
  const [open, setOpen] = useState(false);
  if (!latencyBreakdown || latencyBreakdown.total_seconds === undefined) return null;

  const agentTimes = Object.entries(latencyBreakdown.per_agent_seconds ?? {});

  return (
    <div className="mt-4 border-t pt-3" style={{ borderColor: "var(--border)" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-xs"
        style={{ color: "var(--text-muted)" }}
        aria-expanded={open}
      >
        {open ? "Hide" : "Show"} pipeline details — ran in {latencyBreakdown.total_seconds.toFixed(1)}s on the{" "}
        {queuePriority ?? "normal"}-priority background queue ▾
      </button>
      {open && (
        <div className="mt-2 font-mono text-xs" style={{ color: "var(--text-secondary)" }}>
          <p>
            Posted via GitHub's webhook → queued in Redis → picked up by a Celery worker process (not this dashboard's
            web server) → results written to Postgres. Nothing here ran synchronously in your browser's request.
          </p>
          <table className="mt-2 w-full max-w-md border-collapse">
            <tbody>
              {latencyBreakdown.ingest_seconds !== undefined && (
                <Row label="ingest (fetch PR + diff from GitHub)" seconds={latencyBreakdown.ingest_seconds} />
              )}
              {agentTimes.map(([agent, seconds]) => (
                <Row key={agent} label={`agent: ${agent}`} seconds={seconds} indent />
              ))}
              {latencyBreakdown.agents_wall_seconds !== undefined && (
                <Row
                  label="5 agents, run in parallel (wall time = slowest one)"
                  seconds={latencyBreakdown.agents_wall_seconds}
                />
              )}
              {latencyBreakdown.conflict_seconds !== undefined && (
                <Row label="conflict detection + debate" seconds={latencyBreakdown.conflict_seconds} />
              )}
              {latencyBreakdown.synthesis_seconds !== undefined && (
                <Row label="synthesis (dedup, rank, filter)" seconds={latencyBreakdown.synthesis_seconds} />
              )}
              {latencyBreakdown.posting_seconds !== undefined && (
                <Row label="posting to GitHub" seconds={latencyBreakdown.posting_seconds} />
              )}
              <Row label="total" seconds={latencyBreakdown.total_seconds} bold />
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Row({ label, seconds, indent, bold }: { label: string; seconds: number; indent?: boolean; bold?: boolean }) {
  return (
    <tr>
      <td className={indent ? "pl-4" : ""} style={{ fontWeight: bold ? 600 : 400 }}>
        {label}
      </td>
      <td className="pl-4 text-right" style={{ fontWeight: bold ? 600 : 400 }}>
        {seconds.toFixed(2)}s
      </td>
    </tr>
  );
}
