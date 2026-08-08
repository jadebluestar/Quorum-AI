import type { Conflict, Finding } from "../types";

interface VerdictBannerProps {
  activeFindings: Finding[];
  conflicts: Conflict[];
}

/** The single "what am I looking at" answer a developer wants before
 * reading anything else: a plain-language verdict, not a pile of finding
 * cards to form your own opinion from. Severity counts drive the color/
 * message (status palette, same convention as SeverityChip); an escalated
 * conflict is called out separately since it's a "needs your judgment"
 * signal independent of how severe the underlying findings are. */
export function VerdictBanner({ activeFindings, conflicts }: VerdictBannerProps) {
  const counts = { critical: 0, high: 0, medium: 0, low: 0 };
  for (const finding of activeFindings) {
    counts[finding.severity] += 1;
  }
  const escalatedCount = conflicts.filter((c) => c.escalate_to_human).length;

  let statusVar: string;
  let icon: string;
  let headline: string;

  if (counts.critical > 0) {
    statusVar = "var(--status-critical)";
    icon = "■";
    headline = `${counts.critical} critical issue${counts.critical === 1 ? "" : "s"} found — don't merge until these are addressed`;
  } else if (counts.high > 0) {
    statusVar = "var(--status-serious)";
    icon = "▲";
    headline = `${counts.high} high-severity issue${counts.high === 1 ? "" : "s"} — review before merging`;
  } else if (counts.medium > 0) {
    statusVar = "var(--status-warning)";
    icon = "▲";
    headline = `${counts.medium} medium-severity item${counts.medium === 1 ? "" : "s"} to consider — nothing blocking`;
  } else if (counts.low > 0) {
    statusVar = "var(--status-good)";
    icon = "●";
    headline = `Only minor (low-severity) notes — looks safe to merge`;
  } else {
    statusVar = "var(--status-good)";
    icon = "●";
    headline = "No open findings — looks safe to merge";
  }

  return (
    <div
      className="mt-4 flex items-center justify-between rounded px-4 py-3"
      style={{ border: `1px solid ${statusVar}`, backgroundColor: "var(--surface-2)" }}
      data-testid="verdict-banner"
    >
      <div className="flex items-center gap-2">
        <span aria-hidden="true" style={{ color: statusVar }}>
          {icon}
        </span>
        <span className="text-sm font-medium" style={{ color: "var(--text-primary)" }}>
          {headline}
        </span>
      </div>
      {escalatedCount > 0 && (
        <span className="text-xs" style={{ color: "var(--status-warning)" }}>
          {escalatedCount} conflict{escalatedCount === 1 ? "" : "s"} escalated for your judgment ↓
        </span>
      )}
    </div>
  );
}
