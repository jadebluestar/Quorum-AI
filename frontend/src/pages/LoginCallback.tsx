import { useEffect } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { useAuth } from "../lib/useAuth";

/** GET /auth/github/callback (app/routers/auth.py) redirects the browser
 * here with ?token=<jwt> once GitHub's OAuth exchange succeeds. */
export function LoginCallback() {
  const [searchParams] = useSearchParams();
  const { completeLogin } = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    const token = searchParams.get("token");
    if (token) {
      completeLogin(token);
      navigate("/", { replace: true });
    } else {
      navigate("/login", { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return <p style={{ color: "var(--text-secondary)" }}>Signing you in…</p>;
}
