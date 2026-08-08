import type { ReactNode } from "react";

import { UnauthorizedError } from "../lib/api";

interface QueryStateProps {
  isLoading: boolean;
  error: unknown;
  isEmpty?: boolean;
  loadingMessage?: string;
  errorMessage?: string;
  emptyMessage?: string;
  children: ReactNode;
}

/** Shared loading/error/empty handling for every screen backed by a
 * React Query call — a 401 is deliberately silent here (the page's own
 * useEffect calls logout(), and RequireAuth redirects on the next render),
 * so this only ever surfaces a genuine network/server failure. */
export function QueryState({
  isLoading,
  error,
  isEmpty = false,
  loadingMessage = "Loading…",
  errorMessage = "Something went wrong loading this data.",
  emptyMessage = "Nothing here yet.",
  children,
}: QueryStateProps) {
  if (isLoading) {
    return (
      <p className="p-6 text-sm" style={{ color: "var(--text-secondary)" }}>
        {loadingMessage}
      </p>
    );
  }

  if (error && !(error instanceof UnauthorizedError)) {
    return (
      <p className="p-6 text-sm" style={{ color: "var(--status-critical)" }}>
        {errorMessage}
      </p>
    );
  }

  if (error instanceof UnauthorizedError) {
    return null;
  }

  if (isEmpty) {
    return (
      <p className="p-6 text-sm" style={{ color: "var(--text-muted)" }}>
        {emptyMessage}
      </p>
    );
  }

  return <>{children}</>;
}
