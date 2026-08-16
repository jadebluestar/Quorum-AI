import { Link, useLocation } from "react-router-dom";

/** Repo-scoped sub-nav (Docker Desktop's per-container tab row: Logs /
 * Inspect / Stats — same idea, one level down from the global nav). */
export function RepoTabs({ repositoryId, fullName }: { repositoryId: string; fullName?: string }) {
  const location = useLocation();

  const tabs = [
    { label: "History", to: `/repos/${repositoryId}/history`, title: "Every PR ever reviewed for this repo, not just the latest" },
    { label: "Analytics", to: `/repos/${repositoryId}/analytics`, title: "Trends across every review of this repo" },
    { label: "Preferences", to: `/repos/${repositoryId}/preferences`, title: "Tune which categories/severities Quorum AI surfaces" },
  ];

  return (
    <div className="border-b px-4" style={{ borderColor: "var(--border)" }}>
      <div className="flex items-center gap-4">
        <Link to="/" className="py-2 text-xs" style={{ color: "var(--text-muted)" }}>
          ← All repositories
        </Link>
        {fullName && (
          <span className="font-mono text-xs" style={{ color: "var(--text-secondary)" }}>
            {fullName}
          </span>
        )}
      </div>
      <nav className="flex gap-4">
        {tabs.map((tab) => {
          const active = location.pathname === tab.to;
          return (
            <Link
              key={tab.to}
              to={tab.to}
              title={tab.title}
              className="border-b-2 py-2 text-sm"
              style={{
                borderColor: active ? "var(--seq-500)" : "transparent",
                color: active ? "var(--text-primary)" : "var(--text-secondary)",
                fontWeight: active ? 600 : 400,
              }}
            >
              {tab.label}
            </Link>
          );
        })}
      </nav>
    </div>
  );
}
