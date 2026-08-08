import type { ReactNode } from "react";
import { Navigate } from "react-router-dom";

import { useAuth } from "../lib/useAuth";

/** Route guard: no token in localStorage (never logged in, or a request
 * came back 401 and api.ts already cleared it) redirects to /login instead
 * of rendering a screen that would just fail every fetch. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth();

  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }

  return <>{children}</>;
}
