import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { RequireAuth } from "../components/RequireAuth";
import { AuthProvider } from "../lib/useAuth";

function renderProtectedRoute() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<p>Login screen</p>} />
          <Route
            path="/"
            element={
              <RequireAuth>
                <p>Protected content</p>
              </RequireAuth>
            }
          />
        </Routes>
      </AuthProvider>
    </MemoryRouter>
  );
}

describe("RequireAuth", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it("redirects to /login when there is no token (never logged in)", () => {
    renderProtectedRoute();

    expect(screen.getByText("Login screen")).toBeInTheDocument();
    expect(screen.queryByText("Protected content")).not.toBeInTheDocument();
  });

  it("redirects to /login when a token was present but got cleared (e.g. after a 401)", () => {
    // Simulates api.ts's UnauthorizedError path: something (a previous
    // session, a manual edit) left an invalid token in storage, but by the
    // time this component tree mounts fresh, apiFetch has already cleared
    // it — the same end state a real expired/invalid token produces.
    localStorage.removeItem("quorum_ai_jwt");

    renderProtectedRoute();

    expect(screen.getByText("Login screen")).toBeInTheDocument();
  });

  it("renders the protected content when a token is present", () => {
    localStorage.setItem("quorum_ai_jwt", "some-jwt-token");

    renderProtectedRoute();

    expect(screen.getByText("Protected content")).toBeInTheDocument();
    expect(screen.queryByText("Login screen")).not.toBeInTheDocument();
  });
});
