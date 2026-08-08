import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { useAuth } from "../lib/useAuth";
import { useTheme } from "../lib/useTheme";

/** Minimal chrome, Docker Desktop / pgAdmin style: a thin top bar with a
 * wordmark and a sign-out link, nothing decorative — the content below
 * (tables, tabs) carries the actual information density. */
export function Layout({ children }: { children: ReactNode }) {
  const { logout } = useAuth();
  const { theme, toggleTheme } = useTheme();

  return (
    <div className="min-h-screen">
      <header
        className="flex items-center justify-between border-b px-4 py-2.5"
        style={{ borderColor: "var(--border)" }}
      >
        <Link to="/" className="font-mono text-sm font-semibold tracking-tight" style={{ color: "var(--text-primary)" }}>
          quorum ai
        </Link>
        <div className="flex items-center gap-4">
          <button
            type="button"
            onClick={toggleTheme}
            aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            title={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            className="text-xs"
            style={{ color: "var(--text-muted)" }}
          >
            {theme === "dark" ? "☀️ Light" : "🌙 Dark"}
          </button>
          <button
            type="button"
            onClick={logout}
            className="text-xs"
            style={{ color: "var(--text-muted)" }}
          >
            Sign out
          </button>
        </div>
      </header>
      <main>{children}</main>
    </div>
  );
}
