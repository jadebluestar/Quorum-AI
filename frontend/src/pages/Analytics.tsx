import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { useParams } from "react-router-dom";

import { AcceptanceLineChart } from "../components/AcceptanceLineChart";
import { ConflictTable } from "../components/ConflictTable";
import { Layout } from "../components/Layout";
import { computeMergeTimeBadge, MergeTimeChart } from "../components/MergeTimeChart";
import { QueryState } from "../components/QueryState";
import { RepoTabs } from "../components/RepoTabs";
import { SeverityPieChart } from "../components/SeverityPieChart";
import { TopCategoriesBarChart } from "../components/TopCategoriesBarChart";
import { apiFetch, UnauthorizedError } from "../lib/api";
import { useAuth } from "../lib/useAuth";
import type { MergeTimePoint, RepositoryAnalytics } from "../types";

export function Analytics() {
  const { repositoryId } = useParams<{ repositoryId: string }>();
  const { logout } = useAuth();

  const { data, error, isLoading } = useQuery({
    queryKey: ["analytics", repositoryId],
    queryFn: () => apiFetch<RepositoryAnalytics>(`/api/repositories/${repositoryId}/analytics`),
    enabled: Boolean(repositoryId),
  });

  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);

  return (
    <Layout>
      <RepoTabs repositoryId={repositoryId!} fullName={data?.full_name} />
      <QueryState isLoading={isLoading} error={error} loadingMessage="Loading analytics…" errorMessage="Failed to load analytics.">
        {data && (
          <div className="mx-auto max-w-4xl p-6">
            <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
              <Section
                title="Time to merge (30 days)"
                caption="Average hours from PR open to merge, split by whether Quorum AI actually posted a review on it. This is the metric that answers 'is this tool worth the wait'."
              >
                <MergeTimeBadgeAndChart points={data.merge_time_over_time} />
              </Section>
              <Section
                title="Acceptance rate (30 days)"
                caption="How often your team agrees with posted findings (👍 vs 👎 on GitHub). Higher means Quorum AI's calls are landing well; this also drives the nightly re-ranking (see Preferences)."
              >
                <AcceptanceLineChart points={data.acceptance_over_time} />
              </Section>
              <Section
                title="Active findings by severity"
                caption="Everything currently unresolved across every review of this repo — not just the latest PR. Critical/high are the ones worth acting on soonest."
              >
                <SeverityPieChart counts={data.severity_distribution} />
              </Section>
              <Section
                title="Top categories"
                caption="Which kind of issue shows up most for this repo — the tallest bar is where this codebase's real weak point currently is."
              >
                <TopCategoriesBarChart counts={data.top_categories} />
              </Section>
              <Section
                title="Recent conflicts"
                caption={'When two agents disagreed about the same code and a 3-turn debate had to arbitrate. "Escalated" = the judge wasn\'t confident enough to pick a side, deferred to a human instead.'}
              >
                <ConflictTable conflicts={data.conflicts} />
              </Section>
            </div>
          </div>
        )}
      </QueryState>
    </Layout>
  );
}

function MergeTimeBadgeAndChart({ points }: { points: MergeTimePoint[] }) {
  const badge = computeMergeTimeBadge(points);
  return (
    <div>
      {badge && (
        <div className="px-4 pt-3">
          <span
            className="inline-block rounded-full px-2.5 py-0.5 text-xs font-medium"
            style={{
              backgroundColor: badge.tone === "good" ? "var(--status-good)" : "var(--status-critical)",
              color: "white",
            }}
          >
            {badge.message}
          </span>
        </div>
      )}
      <MergeTimeChart points={points} />
    </div>
  );
}

function Section({ title, caption, children }: { title: string; caption: string; children: React.ReactNode }) {
  return (
    <div className="border" style={{ borderColor: "var(--border)" }}>
      <div className="border-b px-4 py-2" style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)" }}>
        <h2 className="text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
          {title}
        </h2>
        <p className="mt-0.5 text-xs" style={{ color: "var(--text-secondary)" }}>
          {caption}
        </p>
      </div>
      {children}
    </div>
  );
}
