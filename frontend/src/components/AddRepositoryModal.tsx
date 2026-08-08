import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { apiFetch, apiPost, UnauthorizedError } from "../lib/api";
import type { GithubRepoOption, RegisterRepositoryResponse } from "../types";

interface RowResult {
  webhook_created: boolean;
  webhook_error: string | null;
  webhook_warning: string | null;
}

export function AddRepositoryModal({ onClose }: { onClose: () => void }) {
  const [search, setSearch] = useState("");
  const [results, setResults] = useState<Record<number, RowResult>>({});
  const queryClient = useQueryClient();

  const { data, isLoading, error } = useQuery({
    queryKey: ["github-repos"],
    queryFn: () => apiFetch<GithubRepoOption[]>("/api/github/repos"),
  });

  const addRepo = useMutation({
    mutationFn: (repo: GithubRepoOption) =>
      apiPost<RegisterRepositoryResponse>("/api/repositories", {
        github_repo_id: repo.github_repo_id,
        owner: repo.owner,
        name: repo.name,
        full_name: repo.full_name,
      }),
    onSuccess: (response, repo) => {
      setResults((prev) => ({
        ...prev,
        [repo.github_repo_id]: {
          webhook_created: response.webhook_created,
          webhook_error: response.webhook_error,
          webhook_warning: response.webhook_warning,
        },
      }));
      queryClient.invalidateQueries({ queryKey: ["repositories"] });
    },
  });

  const filtered = (data ?? []).filter((repo) =>
    repo.full_name.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Add repository"
      onClick={onClose}
    >
      <div
        className="max-h-[80vh] w-full max-w-lg overflow-hidden rounded-lg"
        style={{ backgroundColor: "var(--surface-1)", border: "1px solid var(--border)" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b px-4 py-3" style={{ borderColor: "var(--border)" }}>
          <h2 className="font-semibold" style={{ color: "var(--text-primary)" }}>
            Add a repository
          </h2>
          <button type="button" onClick={onClose} aria-label="Close" className="text-sm" style={{ color: "var(--text-muted)" }}>
            ✕
          </button>
        </div>

        <div className="border-b p-3" style={{ borderColor: "var(--border)" }}>
          <input
            type="text"
            placeholder="Search your repositories…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full rounded border px-2 py-1.5 text-sm"
            style={{ borderColor: "var(--border)", backgroundColor: "var(--surface-1)", color: "var(--text-primary)" }}
          />
          <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>
            Shows repos this deployment's GitHub token can access — a repo missing here needs to
            be added to that token's scope first.
          </p>
        </div>

        <div className="max-h-96 overflow-y-auto">
          {isLoading && (
            <p className="p-4 text-sm" style={{ color: "var(--text-secondary)" }}>
              Loading your repositories…
            </p>
          )}
          {error && !(error instanceof UnauthorizedError) && (
            <p className="p-4 text-sm" style={{ color: "var(--status-critical)" }}>
              Failed to load repositories.
            </p>
          )}
          {data && filtered.length === 0 && (
            <p className="p-4 text-sm" style={{ color: "var(--text-muted)" }}>
              No matching repositories.
            </p>
          )}
          {filtered.map((repo) => {
            const result = results[repo.github_repo_id];
            const alreadyAdded = repo.already_registered || Boolean(result);
            return (
              <div
                key={repo.github_repo_id}
                className="flex items-center justify-between border-b px-4 py-2.5"
                style={{ borderColor: "var(--border)" }}
              >
                <div className="min-w-0">
                  <p className="truncate font-mono text-sm" style={{ color: "var(--text-primary)" }}>
                    {repo.full_name}
                  </p>
                  {result?.webhook_created && (
                    <p className="text-xs" style={{ color: "var(--status-good)" }}>
                      Added — webhook created automatically
                    </p>
                  )}
                  {result?.webhook_warning && (
                    <p className="text-xs" style={{ color: "var(--status-warning)" }}>
                      Added — {result.webhook_warning}
                    </p>
                  )}
                  {result?.webhook_error && (
                    <p className="text-xs" style={{ color: "var(--status-warning)" }}>
                      Added — webhook creation failed, add it manually (see LOCAL_SETUP.md)
                    </p>
                  )}
                </div>
                <button
                  type="button"
                  disabled={alreadyAdded || addRepo.isPending}
                  onClick={() => addRepo.mutate(repo)}
                  className="shrink-0 rounded px-3 py-1 text-xs font-medium"
                  style={
                    alreadyAdded
                      ? { color: "var(--text-muted)", border: "1px solid var(--border)" }
                      : { color: "white", backgroundColor: "var(--seq-500)" }
                  }
                >
                  {alreadyAdded ? "Added" : "Add"}
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
