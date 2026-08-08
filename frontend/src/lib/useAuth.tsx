import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

import { clearToken, getToken, githubLoginUrl, setToken } from "./api";

interface AuthContextValue {
  isAuthenticated: boolean;
  login: () => void;
  logout: () => void;
  /** Called by the /login/callback route once it has the JWT from GitHub's
   * OAuth redirect — see App.tsx's route wiring. */
  completeLogin: (token: string) => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(() => getToken() !== null);

  const login = useCallback(() => {
    // A full page navigation, not a fetch — GitHub's OAuth consent screen
    // needs the browser's own address bar to drive the redirect dance.
    window.location.href = githubLoginUrl();
  }, []);

  const logout = useCallback(() => {
    clearToken();
    setIsAuthenticated(false);
  }, []);

  const completeLogin = useCallback((token: string) => {
    setToken(token);
    setIsAuthenticated(true);
  }, []);

  return (
    <AuthContext.Provider value={{ isAuthenticated, login, logout, completeLogin }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
