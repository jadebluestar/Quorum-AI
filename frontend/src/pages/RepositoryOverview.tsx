import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { AcceptanceBadge } from "../components/AcceptanceBadge";
import { AddRepositoryModal } from "../components/AddRepositoryModal";
import { Layout } from "../components/Layout";
import { QueryState } from "../components/QueryState";
import { Sparkline } from "../components/Sparkline";
import { apiFetch, UnauthorizedError } from "../lib/api";
import { useAuth } from "../lib/useAuth";
import type { RepositorySummary } from "../types";

export function RepositoryOverview() {
  const { logout } = useAuth();
  const [addRepoOpen, setAddRepoOpen] = useState(false);
  const { data, error, isLoading } = useQuery({
    queryKey: ["repositories"],
    queryFn: () => apiFetch<RepositorySummary[]>("/api/repositories"),
  });

  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);

  return (
    <Layout>
      <div className="border-b px-4 py-2" style={{ borderColor: "var(--border)" }}>
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
            Repositories
          </span>
          <button
            type="button"
            onClick={() => setAddRepoOpen(true)}
            className="rounded px-3 py-1 text-xs font-medium text-white"
            style={{ backgroundColor: "var(--seq-500)" }}
          >
            + Add repository
          </button>
        </div>
        <p className="mt-1 text-xs" style={{ color: "var(--text-secondary)" }}>
          Every repo Quorum AI reviews PRs on. Click a PR number to see its findings, or
          Analytics/Preferences to see repo-wide trends and tune what gets surfaced.
        </p>
      </div>

      <QueryState
        isLoading={isLoading}
        error={error}
        isEmpty={data?.length === 0}
        loadingMessage="Loading repositories…"
        errorMessage="Failed to load repositories."
        emptyMessage="No repositories yet — click Add repository above to connect one."
      >
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr className="border-b text-left" style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)" }}>
              <Th>Repository</Th>
              <Th>Last review</Th>
              <Th>Findings</Th>
              <Th title="Reviews per day over the last 14 days">Trend</Th>
              <Th title="Share of posted findings your team has 👍'd vs 👎'd on GitHub">Acceptance</Th>
              <Th></Th>
            </tr>
          </thead>
          <tbody>
            {data?.map((repo) => (
              <RepositoryRow key={repo.id} repo={repo} />
            ))}
          </tbody>
        </table>
      </QueryState>

      {addRepoOpen && <AddRepositoryModal onClose={() => setAddRepoOpen(false)} />}
    </Layout>
  );
}

function Th({ children, title }: { children?: React.ReactNode; title?: string }) {
  return (
    <th className="px-4 py-2 text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }} title={title}>
      {children}
    </th>
  );
}

function RepositoryRow({ repo }: { repo: RepositorySummary }) {
  return (
    <tr className="border-b hover:bg-black/[0.02] dark:hover:bg-white/[0.03]" style={{ borderColor: "var(--border)" }} data-testid="repository-row">
      <td className="px-4 py-2.5">
        <span className="font-mono" style={{ color: "var(--text-primary)" }}>
          {repo.full_name}
        </span>
      </td>
      <td className="px-4 py-2.5">
        {repo.last_review ? (
          repo.last_review.review_job_id ? (
            <Link to={`/reviews/${repo.last_review.review_job_id}`} style={{ color: "var(--seq-500)" }}>
              #{repo.last_review.pr_number}
            </Link>
          ) : (
            <span>#{repo.last_review.pr_number}</span>
          )
        ) : (
          <span style={{ color: "var(--text-muted)" }}>—</span>
        )}
        {repo.last_review && (
          <span className="ml-2 text-xs" style={{ color: "var(--text-muted)" }}>
            {repo.last_review.status}
          </span>
        )}
      </td>
      <td className="px-4 py-2.5" style={{ color: "var(--text-secondary)" }}>
        {repo.last_review?.finding_count ?? "—"}
      </td>
      <td className="px-4 py-2.5">
        <Sparkline counts={repo.recent_review_counts} />
      </td>
      <td className="px-4 py-2.5">
        <AcceptanceBadge rate={repo.acceptance_rate} />
      </td>
      <td className="px-4 py-2.5 text-right text-xs">
        <Link to={`/repos/${repo.id}/history`} style={{ color: "var(--seq-500)" }}>
          History
        </Link>
        <span style={{ color: "var(--border)" }}> · </span>
        <Link to={`/repos/${repo.id}/analytics`} style={{ color: "var(--seq-500)" }}>
          Analytics
        </Link>
        <span style={{ color: "var(--border)" }}> · </span>
        <Link to={`/repos/${repo.id}/preferences`} style={{ color: "var(--seq-500)" }}>
          Preferences
        </Link>
      </td>
    </tr>
  );
}
