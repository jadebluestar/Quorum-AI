import { Link } from "react-router-dom";

import type { ConflictTableRow } from "../types";

export function ConflictTable({ conflicts }: { conflicts: ConflictTableRow[] }) {
  if (conflicts.length === 0) {
    return (
      <p className="p-4 text-sm" style={{ color: "var(--text-muted)" }}>
        No conflicts recorded yet.
      </p>
    );
  }

  return (
    // table-fixed + explicit column widths, not just `truncate` on the td:
    // a <table> with the default `table-layout: auto` sizes columns to fit
    // their content regardless of any max-width on a cell, so `truncate`
    // alone never actually clips a long paragraph — this is why the
    // Summary column was rendering full walls of text instead of one line.
    <table className="w-full table-fixed border-collapse text-sm" data-testid="conflict-table">
      <colgroup>
        <col className="w-16" />
        <col className="w-24" />
        <col className="w-24" />
        <col />
      </colgroup>
      <thead>
        <tr className="border-b text-left" style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)" }}>
          <th className="px-3 py-2 text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>PR</th>
          <th
            className="px-3 py-2 text-xs font-medium uppercase tracking-wide"
            style={{ color: "var(--text-muted)" }}
            title="Which finding the judge sided with, or 'Escalated' if it deferred to a human instead"
          >
            Outcome
          </th>
          <th
            className="px-3 py-2 text-xs font-medium uppercase tracking-wide"
            style={{ color: "var(--text-muted)" }}
            title="How sure the judge was in this call — below 50% always escalates to a human regardless of what the judge itself claims"
          >
            Confidence
          </th>
          <th className="px-3 py-2 text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>Summary</th>
        </tr>
      </thead>
      <tbody>
        {conflicts.map((conflict) => (
          <tr key={conflict.id} className="border-b" style={{ borderColor: "var(--border)" }}>
            <td className="px-3 py-2">
              <Link to={`/reviews/${conflict.review_job_id}`} className="font-mono" style={{ color: "var(--seq-500)" }}>
                #{conflict.pr_number}
              </Link>
            </td>
            <td className="px-3 py-2 truncate" style={{ color: conflict.escalate_to_human ? "var(--status-warning)" : "var(--text-secondary)" }}>
              {conflict.escalate_to_human ? "Escalated" : conflict.winning_agent ?? "combined"}
            </td>
            <td className="px-3 py-2" style={{ color: "var(--text-secondary)" }}>
              {Math.round(conflict.confidence * 100)}%
            </td>
            <td className="px-3 py-2 truncate" style={{ color: "var(--text-secondary)" }} title={conflict.trade_off_summary ?? ""}>
              {conflict.trade_off_summary ?? "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
