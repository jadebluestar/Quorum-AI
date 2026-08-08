import { useAuth } from "../lib/useAuth";

export function Login() {
  const { login } = useAuth();

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4">
      <h1 className="text-2xl font-semibold" style={{ color: "var(--text-primary)" }}>
        Quorum AI
      </h1>
      <button
        type="button"
        onClick={login}
        className="rounded px-4 py-2 text-sm font-medium text-white"
        style={{ backgroundColor: "var(--seq-500)" }}
      >
        Sign in with GitHub
      </button>
    </div>
  );
}
