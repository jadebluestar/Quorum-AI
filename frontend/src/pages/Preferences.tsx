import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";

import { Layout } from "../components/Layout";
import { QueryState } from "../components/QueryState";
import { RepoTabs } from "../components/RepoTabs";
import { apiFetch, apiPut, UnauthorizedError } from "../lib/api";
import { useAuth } from "../lib/useAuth";
import { CATEGORIES, SEVERITIES, type Category, type RepositoryPreferencesData, type Severity } from "../types";

export function Preferences() {
  const { repositoryId } = useParams<{ repositoryId: string }>();
  const { logout } = useAuth();
  const queryClient = useQueryClient();

  const { data, error, isLoading } = useQuery({
    queryKey: ["preferences", repositoryId],
    queryFn: () => apiFetch<RepositoryPreferencesData>(`/api/repositories/${repositoryId}/preferences`),
    enabled: Boolean(repositoryId),
  });

  useEffect(() => {
    if (error instanceof UnauthorizedError) {
      logout();
    }
  }, [error, logout]);

  const [weights, setWeights] = useState<Record<Category, number> | null>(null);
  const [thresholds, setThresholds] = useState<Record<Category, Severity> | null>(null);
  const [summary, setSummary] = useState("");

  useEffect(() => {
    if (data) {
      setWeights(data.category_weights);
      setThresholds(data.severity_thresholds);
      setSummary(data.preference_summary ?? "");
    }
  }, [data]);

  const mutation = useMutation({
    mutationFn: () =>
      apiPut<RepositoryPreferencesData>(`/api/repositories/${repositoryId}/preferences`, {
        category_weights: weights,
        severity_thresholds: thresholds,
        preference_summary: summary,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["preferences", repositoryId], updated);
    },
  });

  return (
    <Layout>
      <RepoTabs repositoryId={repositoryId!} fullName={data?.full_name} />
      <QueryState
        isLoading={isLoading}
        error={error}
        loadingMessage="Loading preferences…"
        errorMessage="Failed to load preferences."
      >
        {weights && thresholds && (
          <div className="mx-auto max-w-2xl p-6">
            <p className="mb-4 text-xs" style={{ color: "var(--text-secondary)" }}>
              Controls what Synthesis surfaces for future reviews of this repo — nothing here
              re-scores past PRs. <strong>Weight</strong> re-ranks findings (1.0 = normal, 2.0 =
              rank higher, 0.0 = effectively hidden) and is also nudged automatically each night
              from real 👍/👎 reactions (see Analytics). <strong>Minimum severity</strong> hides
              anything below that level for that category entirely, regardless of weight.
            </p>
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="border-b text-left" style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-2)" }}>
                  <th className="px-3 py-2 text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>Category</th>
                  <th
                    className="px-3 py-2 text-xs font-medium uppercase tracking-wide"
                    style={{ color: "var(--text-muted)" }}
                    title="1.0 = normal rank, 2.0 = rank higher, 0.0 = effectively hidden"
                  >
                    Weight
                  </th>
                  <th
                    className="px-3 py-2 text-xs font-medium uppercase tracking-wide"
                    style={{ color: "var(--text-muted)" }}
                    title="Findings below this severity in this category are never shown, regardless of weight"
                  >
                    Minimum severity
                  </th>
                </tr>
              </thead>
              <tbody>
                {CATEGORIES.map((category) => (
                  <tr key={category} className="border-b" style={{ borderColor: "var(--border)" }}>
                    <td className="px-3 py-2 font-mono" style={{ color: "var(--text-primary)" }}>
                      {category}
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex items-center gap-2">
                        <input
                          type="range"
                          min={0}
                          max={2}
                          step={0.1}
                          value={weights[category]}
                          onChange={(e) => setWeights({ ...weights, [category]: parseFloat(e.target.value) })}
                          aria-label={`${category} weight`}
                          className="w-32"
                        />
                        <span className="w-10 font-mono text-xs" style={{ color: "var(--text-secondary)" }}>
                          {weights[category].toFixed(1)}
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-2">
                      <select
                        value={thresholds[category]}
                        onChange={(e) => setThresholds({ ...thresholds, [category]: e.target.value as Severity })}
                        aria-label={`${category} minimum severity`}
                        className="border px-2 py-1 text-sm"
                        style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-1)", color: "var(--text-primary)" }}
                      >
                        {SEVERITIES.map((severity) => (
                          <option key={severity} value={severity}>
                            {severity}
                          </option>
                        ))}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>

            <label className="mt-6 block text-xs font-medium uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
              Team notes
            </label>
            <textarea
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
              rows={4}
              placeholder="e.g. we care most about security and correctness; style nitpicks are noise for this repo."
              className="mt-1 w-full border p-2 text-sm"
              style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-1)", color: "var(--text-primary)" }}
            />

            <div className="mt-4 flex items-center gap-3">
              <button
                type="button"
                onClick={() => mutation.mutate()}
                disabled={mutation.isPending}
                className="px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50"
                style={{ backgroundColor: "var(--seq-500)" }}
              >
                {mutation.isPending ? "Saving…" : "Save"}
              </button>
              {mutation.isSuccess && (
                <span className="text-xs" style={{ color: "var(--status-good)" }}>
                  Saved
                </span>
              )}
              {mutation.isError && (
                <span className="text-xs" style={{ color: "var(--status-critical)" }}>
                  Failed to save — check the values and try again.
                </span>
              )}
            </div>
          </div>
        )}
      </QueryState>
    </Layout>
  );
}
