/** Acceptance rate as a status pill — good/warning/critical thresholds are
 * a meaningful health read here, so this rides the status palette (fixed,
 * icon+label, never color alone) rather than the sequential ramp. */
export function AcceptanceBadge({ rate }: { rate: number | null }) {
  if (rate === null) {
    return (
      <span className="text-xs" style={{ color: "var(--text-muted)" }}>
        No signal yet
      </span>
    );
  }

  const percent = Math.round(rate * 100);
  const statusVar = rate >= 0.7 ? "var(--status-good)" : rate >= 0.4 ? "var(--status-warning)" : "var(--status-critical)";
  const icon = rate >= 0.7 ? "●" : rate >= 0.4 ? "▲" : "■";

  return (
    <span
      className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-semibold"
      style={{ color: statusVar, border: `1px solid ${statusVar}` }}
    >
      <span aria-hidden="true">{icon}</span>
      {percent}% accepted
    </span>
  );
}
