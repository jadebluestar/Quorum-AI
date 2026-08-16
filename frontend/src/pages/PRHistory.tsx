import { useQueryClient, useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { Layout } from "../components/Layout";
import { QueryState } from "../components/QueryState";
import { RepoTabs } from "../components/RepoTabs";
import { apiFetch, apiPut, UnauthorizedError } from "../lib/api";
import { useAuth } from "../lib/useAuth";
import type { PRHistoryEntry } from "../types";

/** Every PR ever reviewed for this repo (post-launch) — the Overview
 * page's "last review" only ever shows the single most recent one across
 * the whole repo, which made an older, unmerged PR's review look like it
 * had vanished the moment a newer PR was reviewed. Nothing is ever hard
 * deleted here — "Hide" is a reversible flag (app/services/dashboard.py's
 * set_review_job_hidden), not a real delete.
 */
export function PRHistory() {
  const { repositoryId } = useParams<{ repositoryId: string }>();
  const { logout } = useAuth();
  const queryClient = useQueryClient();
  const [showHidden, setShowHidden] = useState(false);

  const { data, error, isLoading } = useQuery({
    queryKey: ["pr-history", repositoryId],
    queryFn: () => apiFetch<PRHistoryEntry[]>(`/api/repositories/${repositoryId}/reviews`),
    enabled: Boolean(repositoryId),
  });

  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);

  const setHidden = useMutation({
    mutationFn: ({ reviewJobId, hidden }: { reviewJobId: string; hidden: boolean }) =>
      apiPut(`/api/repositories/${repositoryId}/reviews/${reviewJobId}/visibility`, { hidden }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["pr-history", repositoryId] });
      queryClient.invalidateQueries({ queryKey: ["repositories"] });
    },
  });

  const visible = data?.filter((row) => !row.is_hidden) ?? [];
  const hidden = data?.filter((row) => row.is_hidden) ?? [];

  return (
    <Layout>
      <RepoTabs repositoryId={repositoryId!} />
      <QueryState
        isLoading={isLoading}
        error={error}
        isEmpty={data?.length === 0}
        loadingMessage="Loading PR history…"
        errorMessage="Failed to load PR history."
        emptyMessage="No PRs reviewed yet."
      >
        <div className="mx-auto max-w-4xl p-6">
          <p className="mb-3 text-xs" style={{ color: "var(--text-secondary)" }}>
            Every distinct PR ever reviewed for this repo — a PR pushed to more than once shows only its most
            recent review, same convention Analytics uses.
          </p>
          <HistoryTable
            rows={visible}
            onHide={(reviewJobId) => setHidden.mutate({ reviewJobId, hidden: true })}
            pending={setHidden.isPending ? setHidden.variables?.reviewJobId : undefined}
            hideLabel="Hide"
          />
          {hidden.length > 0 && (
            <div className="mt-6">
              <button
                type="button"
                onClick={() => setShowHidden((v) => !v)}
                className="text-xs"
                style={{ color: "var(--seq-500)" }}
              >
                {showHidden ? "Hide hidden PRs" : `Show ${hidden.length} hidden PR${hidden.length === 1 ? "" : "s"}`}
              </button>
              {showHidden && (
                <div className="mt-2">
                  <HistoryTable
                    rows={hidden}
                    onHide={(reviewJobId) => setHidden.mutate({ reviewJobId, hidden: false })}
                    pending={setHidden.isPending ? setHidden.variables?.reviewJobId : undefined}
                    hideLabel="Unhide"
                    dimmed
                  />
                </div>
              )}
            </div>
          )}
        </div>
      </QueryState>
    </Layout>
  );
}

function HistoryTable({
  rows,
  onHide,
  pending,
  hideLabel,
  dimmed = false,
}: {
  rows: PRHistoryEntry[];
  onHide: (reviewJobId: string) => void;
  pending: string | undefined;
  hideLabel: string;
  dimmed?: boolean;
}) {
  if (rows.length === 0) {
    return (
      <p className="text-sm" style={{ color: "var(--text-muted)" }}>
        Nothing here.
      </p>
    );
  }

  return (
    <table className="w-full border-collapse text-sm" style={{ opacity: dimmed ? 0.6 : 1 }}>
      <thead>
        <tr className="border-b text-left" style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)" }}>
          <Th>PR</Th>
          <Th>Status</Th>
          <Th>Findings</Th>
          <Th>Merged</Th>
          <Th></Th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.review_job_id} className="border-b" style={{ borderColor: "var(--border)" }} data-testid="pr-history-row">
            <td className="px-4 py-2.5">
              <Link to={`/reviews/${row.review_job_id}`} className="font-mono" style={{ color: "var(--seq-500)" }}>
                #{row.pr_number}
              </Link>
              {row.pr_title && (
                <span className="ml-2 text-xs" style={{ color: "var(--text-secondary)" }}>
                  {row.pr_title}
                </span>
              )}
            </td>
            <td className="px-4 py-2.5" style={{ color: "var(--text-secondary)" }}>
              {row.status}
            </td>
            <td className="px-4 py-2.5" style={{ color: "var(--text-secondary)" }}>
              {row.finding_count}
            </td>
            <td className="px-4 py-2.5" style={{ color: "var(--text-muted)" }}>
              {row.pr_merged_at ? new Date(row.pr_merged_at).toLocaleDateString() : "Not merged"}
            </td>
            <td className="px-4 py-2.5 text-right">
              <button
                type="button"
                disabled={pending === row.review_job_id}
                onClick={() => {
                  if (hideLabel === "Unhide" || window.confirm(`Hide PR #${row.pr_number} from history? You can unhide it later.`)) {
                    onHide(row.review_job_id);
                  }
                }}
                className="text-xs disabled:opacity-50"
                style={{ color: "var(--seq-500)" }}
              >
                {hideLabel}
              </button>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Th({ children }: { children?: React.ReactNode }) {
  return (
    <th className="px-4 py-2 text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
      {children}
    </th>
  );
}
