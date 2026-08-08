import Editor, { type OnMount } from "@monaco-editor/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { ConflictBanner } from "../components/ConflictBanner";
import { FindingCard } from "../components/FindingCard";
import { Layout } from "../components/Layout";
import { PipelinePanel } from "../components/PipelinePanel";
import { QueryState } from "../components/QueryState";
import { VerdictBanner } from "../components/VerdictBanner";
import { apiFetch, UnauthorizedError } from "../lib/api";
import { buildDiffLineMap, rowsForFinding } from "../lib/diffLineMap";
import { useAuth } from "../lib/useAuth";
import { SEVERITIES, type ReviewDetail, type Severity } from "../types";

const SEVERITY_DECORATION_CLASS: Record<string, string> = {
  low: "quorum-decoration-low",
  medium: "quorum-decoration-medium",
  high: "quorum-decoration-high",
  critical: "quorum-decoration-critical",
};

const CONFLICTS_COLLAPSED_LIMIT = 3;

export function PRReviewDetail() {
  const { reviewJobId } = useParams<{ reviewJobId: string }>();
  const { logout } = useAuth();
  const editorRef = useRef<Parameters<OnMount>[0] | null>(null);

  const { data, error, isLoading } = useQuery({
    queryKey: ["review", reviewJobId],
    queryFn: () => apiFetch<ReviewDetail>(`/api/reviews/${reviewJobId}`),
    enabled: Boolean(reviewJobId),
  });

  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);

  useEffect(() => {
    if (!data || !editorRef.current) return;
    const diffLineMap = buildDiffLineMap(data.raw_diff);
    // Active findings only — data.findings now includes every status (see
    // ReviewDetailContent's comment) so conflict lookups always resolve,
    // but decorating a superseded/escalated/merged finding's line would
    // misleadingly imply it's still a live comment on the diff.
    const decorations = data.findings
      .filter((finding) => finding.status === "active")
      .flatMap((finding) => {
        const rows = rowsForFinding(diffLineMap, finding.file_path, finding.line_start, finding.line_end);
        return rows.map((row) => ({
          range: { startLineNumber: row + 1, startColumn: 1, endLineNumber: row + 1, endColumn: 1 },
          options: {
            isWholeLine: true,
            className: SEVERITY_DECORATION_CLASS[finding.severity],
            glyphMarginClassName: SEVERITY_DECORATION_CLASS[finding.severity],
            hoverMessage: { value: `**[${finding.category}] ${finding.title}**\n\n${finding.description}` },
          },
        }));
      });
    editorRef.current.deltaDecorations([], decorations);
  }, [data]);

  const handleEditorMount: OnMount = (editor) => {
    editorRef.current = editor;
  };

  return (
    <Layout>
      <QueryState isLoading={isLoading} error={error} loadingMessage="Loading review…" errorMessage="Failed to load this review.">
        {data && <ReviewDetailContent data={data} onEditorMount={handleEditorMount} />}
      </QueryState>
    </Layout>
  );
}

function ReviewDetailContent({ data, onEditorMount }: { data: ReviewDetail; onEditorMount: OnMount }) {
  // Unfiltered — conflict lookups need both sides of a conflict even
  // though a resolved conflict's participants are never both "active"
  // (see app/services/dashboard.py's get_review_detail comment).
  const findingsById = new Map(data.findings.map((f) => [f.id, f]));
  const activeFindings = data.findings.filter((f) => f.status === "active");
  const belowThresholdCount = data.findings.filter((f) => f.status === "below_threshold").length;

  const [severityFilter, setSeverityFilter] = useState<Severity | "all">("all");
  const [showAllConflicts, setShowAllConflicts] = useState(false);

  const countBySeverity: Record<Severity, number> = { critical: 0, high: 0, medium: 0, low: 0 };
  for (const finding of activeFindings) countBySeverity[finding.severity] += 1;

  const filteredFindings =
    severityFilter === "all" ? activeFindings : activeFindings.filter((f) => f.severity === severityFilter);

  const resolvableConflicts = data.conflicts.filter(
    (c) => findingsById.has(c.finding_a_id) && findingsById.has(c.finding_b_id)
  );
  const visibleConflicts = showAllConflicts ? resolvableConflicts : resolvableConflicts.slice(0, CONFLICTS_COLLAPSED_LIMIT);

  return (
    <div className="mx-auto max-w-4xl p-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="font-mono text-lg font-semibold" style={{ color: "var(--text-primary)" }}>
            {data.repository.full_name} #{data.pr_number}
          </h1>
          <p className="text-sm" style={{ color: "var(--text-secondary)" }}>
            {data.pr_title} · {data.status}
          </p>
        </div>
        <div className="flex gap-3 text-xs">
          <Link to={`/repos/${data.repository.id}/analytics`} style={{ color: "var(--seq-500)" }}>
            Analytics
          </Link>
          <Link to={`/repos/${data.repository.id}/preferences`} style={{ color: "var(--seq-500)" }}>
            Preferences
          </Link>
        </div>
      </div>

      <VerdictBanner activeFindings={activeFindings} conflicts={data.conflicts} />
      <PipelinePanel latencyBreakdown={data.latency_breakdown} queuePriority={data.queue_priority} />

      {data.raw_diff && (
        <div className="mt-4 overflow-hidden border" style={{ borderColor: "var(--border)" }}>
          <Editor
            height="400px"
            language="diff"
            value={data.raw_diff}
            onMount={onEditorMount}
            options={{ readOnly: true, glyphMargin: true, minimap: { enabled: false }, fontSize: 13 }}
            theme="vs-dark"
          />
        </div>
      )}

      {resolvableConflicts.length > 0 && (
        <div className="mt-6">
          <SectionHeader
            label={`Conflicts (${resolvableConflicts.length})`}
            caption='Two agents flagged the same code with conflicting opinions — each was resolved by a 3-turn debate (defend → rebut → judge). "Escalated" means the judge deferred to you instead of guessing.'
          />
          <div className="mt-2 flex flex-col gap-2">
            {visibleConflicts.map((conflict) => {
              const findingA = findingsById.get(conflict.finding_a_id)!;
              const findingB = findingsById.get(conflict.finding_b_id)!;
              return <ConflictBanner key={conflict.id} conflict={conflict} findingA={findingA} findingB={findingB} />;
            })}
          </div>
          {resolvableConflicts.length > CONFLICTS_COLLAPSED_LIMIT && (
            <button
              type="button"
              onClick={() => setShowAllConflicts((v) => !v)}
              className="mt-2 text-xs"
              style={{ color: "var(--seq-500)" }}
            >
              {showAllConflicts
                ? "Show fewer"
                : `Show ${resolvableConflicts.length - CONFLICTS_COLLAPSED_LIMIT} more conflict${
                    resolvableConflicts.length - CONFLICTS_COLLAPSED_LIMIT === 1 ? "" : "s"
                  }`}
            </button>
          )}
        </div>
      )}

      <div className="mt-6">
        <SectionHeader
          label={`Findings (${filteredFindings.length}${severityFilter === "all" ? "" : ` of ${activeFindings.length}`})`}
          caption="Everything Quorum AI posted on this PR, ranked by severity. Filter to focus on what matters right now."
        />
        {belowThresholdCount > 0 && (
          <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>
            {belowThresholdCount} more finding{belowThresholdCount === 1 ? "" : "s"} hidden by this repo's{" "}
            <Link to={`/repos/${data.repository.id}/preferences`} style={{ color: "var(--seq-500)" }}>
              severity preferences
            </Link>
            .
          </p>
        )}
        <div className="mt-2 flex gap-2">
          <SeverityFilterChip label="All" active={severityFilter === "all"} onClick={() => setSeverityFilter("all")} count={activeFindings.length} />
          {SEVERITIES.slice().reverse().map((severity) => (
            <SeverityFilterChip
              key={severity}
              label={severity}
              active={severityFilter === severity}
              onClick={() => setSeverityFilter(severity)}
              count={countBySeverity[severity]}
            />
          ))}
        </div>
        <div className="mt-3 flex flex-col gap-3">
          {filteredFindings.map((finding) => (
            <FindingCard key={finding.id} finding={finding} />
          ))}
          {filteredFindings.length === 0 && (
            <p style={{ color: "var(--text-muted)" }}>
              {activeFindings.length === 0 ? "No findings on this review." : "No findings at this severity."}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

function SectionHeader({ label, caption }: { label: string; caption: string }) {
  return (
    <div>
      <h2 className="text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
        {label}
      </h2>
      <p className="mt-0.5 text-xs" style={{ color: "var(--text-secondary)" }}>
        {caption}
      </p>
    </div>
  );
}

function SeverityFilterChip({
  label,
  active,
  onClick,
  count,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
  count: number;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={count === 0 && label !== "All"}
      className="rounded-full px-2.5 py-0.5 text-xs capitalize disabled:opacity-40"
      style={{
        border: `1px solid ${active ? "var(--seq-500)" : "var(--border)"}`,
        color: active ? "var(--seq-500)" : "var(--text-secondary)",
        fontWeight: active ? 600 : 400,
      }}
    >
      {label} ({count})
    </button>
  );
}
