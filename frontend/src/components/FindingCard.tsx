import type { Finding } from "../types";
import { CategoryBadge } from "./CategoryBadge";
import { ConfidenceBar } from "./ConfidenceBar";
import { SeverityChip } from "./SeverityChip";

export function FindingCard({ finding }: { finding: Finding }) {
  return (
    <div
      className="rounded-lg border p-4"
      style={{ borderColor: "var(--border)" }}
      data-testid="finding-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <CategoryBadge category={finding.category} />
        <SeverityChip severity={finding.severity} />
        <span className="text-xs" style={{ color: "var(--text-muted)" }}>
          {finding.agent_name}
        </span>
        <span className="text-xs" style={{ color: "var(--text-muted)" }}>
          {finding.file_path}:{finding.line_start}
          {finding.line_end !== finding.line_start ? `-${finding.line_end}` : ""}
        </span>
      </div>

      <h3 className="mt-2 font-semibold" style={{ color: "var(--text-primary)" }}>
        {finding.title}
      </h3>
      <p className="mt-1 text-sm" style={{ color: "var(--text-secondary)" }}>
        {finding.description}
      </p>

      <div className="mt-3 flex items-center justify-between">
        <ConfidenceBar confidence={finding.confidence} />
        {finding.cvss_score !== null && (
          <span className="text-xs" style={{ color: "var(--text-muted)" }}>
            CVSS {finding.cvss_score}
            {finding.cwe_id ? ` · ${finding.cwe_id}` : ""}
          </span>
        )}
      </div>

      {finding.suggested_diff && (
        <div className="mt-3">
          <p className="text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
            Suggested fix
          </p>
          <pre
            className="mt-1 overflow-x-auto rounded p-2 text-xs"
            style={{ backgroundColor: "var(--seq-track)", color: "var(--text-primary)" }}
          >
            {finding.suggested_diff}
          </pre>
        </div>
      )}

      {finding.reasoning && (
        <div className="mt-3">
          <p className="text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
            {finding.suggested_diff ? "Why" : "How to fix"}
          </p>
          <p className="mt-1 text-sm" style={{ color: "var(--text-secondary)" }}>
            {finding.reasoning}
          </p>
        </div>
      )}
    </div>
  );
}
