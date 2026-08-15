from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql://quorum:quorum@localhost:5432/quorum"
    redis_url: str = "redis://localhost:6379/0"
    github_webhook_secret: str = "changeme"
    github_token: str = ""
    # NVD's public CVE API works keyless at 5 req/30s; a key (free to
    # request) raises that to 50 req/30s. Weekend 5's Security agent.
    nvd_api_key: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    # Overridable so any OpenAI-chat-completions-compatible provider works
    # (e.g. OpenRouter at https://openrouter.ai/api/v1) — LLMClient
    # (app/core/llm_client.py) just POSTs to "{base_url}/chat/completions"
    # with a bearer token, and OpenRouter speaks that same wire format.
    # Pair with a provider-appropriate OPENAI_MODEL (OpenRouter's model ids
    # are namespaced, e.g. "openai/gpt-4o-mini", not the bare "gpt-4o-mini"
    # OpenAI's own API expects).
    openai_base_url: str = "https://api.openai.com/v1"
    # Semgrep is invoked as a subprocess, never imported as a library, so it
    # lives in its own isolated install (its dependency pins otherwise
    # collide with FastAPI's). Defaults to plain "semgrep" on PATH (true
    # inside the Docker image, which installs it into /opt/semgrep-venv and
    # sets this env var) — override in .env for host-side runs.
    semgrep_bin: str = "semgrep"
    # jscpd (Weekend 7, Code Quality agent) is a Node.js tool; "npx --yes
    # jscpd" works anywhere Node/npm is installed (resolves + caches on
    # first run). The Docker image installs it globally instead and points
    # this at the plain "jscpd" binary, avoiding npx's resolution overhead
    # on every call.
    jscpd_bin: str = "npx --yes jscpd"
    # Redis LLM-response cache TTL (Weekend 4 cost control): keyed by
    # MD5(agent_name, code_chunk), see app/core/cache.py.
    cache_ttl_seconds: int = 7 * 24 * 60 * 60
    # Draft Detector: how long a draft PR's cached static findings + LLM
    # payload survive in Redis before "ready for review" has to fall back
    # to a full re-run (see app/services/draft_cache.py). Longer than the
    # LLM response cache above on purpose — a draft can realistically sit
    # for weeks, not just days.
    draft_cache_ttl_seconds: int = 30 * 24 * 60 * 60
    # Diffs touching fewer than this many lines are routed to the "high"
    # priority Celery queue instead of "normal" — see app/services/priority.py.
    high_priority_max_lines: int = 100
    # Weekend 14 frontend auth: a *GitHub OAuth App* (login/identity), a
    # separate GitHub concept from the GITHUB_TOKEN/webhook GitHub App used
    # for reading PRs and posting reviews above — see app/routers/auth.py.
    github_oauth_client_id: str = ""
    github_oauth_client_secret: str = ""
    # Signs the JWT issued after a successful OAuth callback (app/core/auth.py).
    # Distinct from github_webhook_secret: unrelated trust boundaries — this
    # one must never be derivable from anything GitHub-facing.
    jwt_secret: str = "changeme"
    jwt_expire_minutes: int = 60 * 24 * 7  # 7 days
    # Encrypts the per-user GitHub OAuth token stored in the `users` table
    # (app/core/encryption.py, app/services/user_store.py) — a different
    # trust boundary from jwt_secret: this key protects a real, usable
    # GitHub credential at rest, not just a signature. Empty by default
    # (like github_token/openai_api_key above) rather than a fake
    # "changeme" placeholder, since an invalid Fernet key would crash
    # construction with a confusing low-level error instead of the clear
    # one encryption.py raises for "not configured yet". Generate with:
    # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    encryption_key: str = ""
    # Where the OAuth callback redirects the browser after issuing a token.
    frontend_url: str = "http://localhost:5173"
    # This API's own externally-reachable URL — GitHub's OAuth callback
    # redirects here, so it must match the "Authorization callback URL"
    # configured on the GitHub OAuth App, not just be locally correct.
    backend_url: str = "http://localhost:8000"

    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()
