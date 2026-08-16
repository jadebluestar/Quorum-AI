import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { RequireAuth } from "./components/RequireAuth";
import { AuthProvider } from "./lib/useAuth";
import { ThemeProvider } from "./lib/useTheme";
import { Analytics } from "./pages/Analytics";
import { Login } from "./pages/Login";
import { LoginCallback } from "./pages/LoginCallback";
import { Preferences } from "./pages/Preferences";
import { PRHistory } from "./pages/PRHistory";
import { PRReviewDetail } from "./pages/PRReviewDetail";
import { RepositoryOverview } from "./pages/RepositoryOverview";

const queryClient = new QueryClient();

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route path="/login/callback" element={<LoginCallback />} />
              <Route
                path="/"
                element={
                  <RequireAuth>
                    <RepositoryOverview />
                  </RequireAuth>
                }
              />
              <Route
                path="/reviews/:reviewJobId"
                element={
                  <RequireAuth>
                    <PRReviewDetail />
                  </RequireAuth>
                }
              />
              <Route
                path="/repos/:repositoryId/history"
                element={
                  <RequireAuth>
                    <PRHistory />
                  </RequireAuth>
                }
              />
              <Route
                path="/repos/:repositoryId/analytics"
                element={
                  <RequireAuth>
                    <Analytics />
                  </RequireAuth>
                }
              />
              <Route
                path="/repos/:repositoryId/preferences"
                element={
                  <RequireAuth>
                    <Preferences />
                  </RequireAuth>
                }
              />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
