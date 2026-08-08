import type { Severity } from "../types";

// Status colors are reserved for state, never a categorical slot — and
// per the dataviz skill, a status color always ships with an icon + label,
// never color alone, since several of these steps sit under 3:1 contrast
// on the light surface by design.
const SEVERITY_STYLE: Record<Severity, { var: string; icon: string }> = {
  low: { var: "var(--status-good)", icon: "●" },
  medium: { var: "var(--status-warning)", icon: "▲" },
  high: { var: "var(--status-serious)", icon: "▲" },
  critical: { var: "var(--status-critical)", icon: "■" },
};

export function SeverityChip({ severity }: { severity: Severity }) {
  const style = SEVERITY_STYLE[severity];
  return (
    <span
      className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-semibold uppercase tracking-wide"
      style={{ color: style.var, border: `1px solid ${style.var}` }}
    >
      <span aria-hidden="true">{style.icon}</span>
      {severity}
    </span>
  );
}
