# Running Quorum AI locally against a real GitHub repo

A step-by-step walkthrough for cloning this repo and getting it reviewing
real pull requests on a real GitHub repo you control — not just the seeded
demo data. For project background see [README.md](README.md); for the
design see [ARCHITECTURE.md](ARCHITECTURE.md); for a scripted walkthrough
of the dashboard using seeded data see [DEMO.md](DEMO.md).

## 0. Prerequisites

- Docker + Docker Compose (`docker compose version` should print v2.24+ —
  needed for `docker-compose.prod.yml`'s merge syntax if you ever go that
  far; the local dev flow below works on any recent version)
- git
- A GitHub account with admin rights on the repo you want reviewed (you
  need to add a webhook to it)

## 1. Clone and configure

```bash
git clone <this-repo-url> quorum-ai
cd quorum-ai
cp .env.example .env
```

Open `.env` and leave everything at its default for now — you'll fill in
three values in step 3. **Never commit `.env`** (it's gitignored already)
and never paste its contents into a chat, ticket, or anywhere else that
isn't your own machine — treat every value in it as a live credential the
moment you fill it in.

## 2. Bring up the stack

```bash
docker compose up -d
curl localhost:8000/health   # {"status": "ok"}
```

First start is slow (60-90s) — the `api`/`worker`/`beat` images bake in a
MiniLM embedding model and Semgrep at build time. Subsequent starts are
fast. `http://localhost:5173` is the dashboard, `http://localhost:8000`
is the API.

At this point everything runs but has no data and can't see any real
GitHub repo yet — the rest of this guide connects it to one.

## 3. Connect a real GitHub repo

Quorum AI needs three things to review a real PR: a token to read the PR and
post a review, a secret to verify the webhook GitHub sends it really came
from GitHub, and a public URL GitHub can deliver that webhook to (your
laptop's `localhost` isn't reachable from GitHub's servers, so this uses
ngrok to tunnel out).

### 3a. GitHub Personal Access Token

Go to https://github.com/settings/tokens?type=beta and create a
fine-grained token scoped to just the repo you want reviewed, with
**Pull requests: Read and write** permission. (A classic token with the
`repo` scope at https://github.com/settings/tokens also works, but grants
broader access than Quorum AI needs.)

### 3b. A webhook secret

Generate one — don't reuse a password or leave it as the `.env.example`
default:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### 3c. Fill in `.env`

```bash
GITHUB_TOKEN=<your token from 3a>
GITHUB_WEBHOOK_SECRET=<your secret from 3b>
NGROK_AUTHTOKEN=<from https://dashboard.ngrok.com/get-started/your-authtoken, free signup>
```

Restart the containers so they pick up the new values:

```bash
docker compose up -d api worker beat
```

### 3d. Start the tunnel and get its public URL

```bash
docker compose --profile tunnel up -d ngrok
sleep 3
curl -s http://localhost:4040/api/tunnels | python3 -c "import sys,json; print(json.load(sys.stdin)['tunnels'][0]['public_url'])"
```

That prints something like `https://random-words-1234.ngrok-free.dev`.
Confirm it's actually routing to Quorum AI:

```bash
curl -s -o /dev/null -w "%{http_code}\n" <that-url>/health   # should print 200
```

**The free ngrok tier's URL changes every time the `ngrok` container
restarts.** If you stop and restart it later, redo step 3e with the new
URL.

### 3e. Register the repo + its webhook

**Easier: from the dashboard.** Once logged in (step 5 below), click
**+ Add repository** on the Repository Overview screen — it lists every
repo your `GITHUB_TOKEN` can see and registers your pick in one click,
attempting to auto-create the webhook too (needs the token's separate
"Webhooks: Read and write" fine-grained permission; if that's missing, or
`BACKEND_URL` is still `http://localhost`, the repo still gets added and
the screen tells you to finish the webhook manually — see below).

**Manual fallback**, or if you'd rather do it by hand: on your target
repo, **Settings → Webhooks → Add webhook**

| Field | Value |
|---|---|
| Payload URL | `<ngrok-url>/webhook/github` |
| Content type | `application/json` |
| Secret | the value from step 3b |
| Which events | "Let me select individual events" → check only **Pull requests** |

Save it. GitHub will immediately send a `ping` event — Quorum AI ignores
those (only `pull_request` events with action `opened`/`synchronize`/
`reopened` trigger a review, see `app/routers/webhook.py`), so a `ping`
showing green in GitHub's "Recent Deliveries" tab just confirms the URL
and secret are reachable and correct, not that a review will fire yet.

## 4. Open a PR and watch it work

Open a new PR on the connected repo (or push a commit to an existing open
one). Watch it happen:

```bash
docker compose logs -f worker
```

You should see `stage_completed` log lines for `agents`, `conflict`,
`synthesis`, and `posting`, then `review_job_completed`. Within a few
seconds to tens of seconds (see the latency budgets in ARCHITECTURE.md
§5k), a real review comment should appear on the PR in GitHub.

If nothing happens, check GitHub's webhook delivery log first (repo →
Settings → Webhooks → click the webhook → **Recent Deliveries**) — a
non-2xx response there tells you whether the request even reached Quorum AI.
Then check `docker compose logs api` for `github_webhook_received` /
`ingestion_pipeline_failed` log lines.

## 5. View it in the dashboard

```
http://localhost:5173
```

Click **Sign in with GitHub** to log in for real — this needs a registered
GitHub OAuth App (a different registration from the PAT in step 3a; see
ARCHITECTURE.md §5m for why they're deliberately not the same credential):

1. https://github.com/settings/developers → **OAuth Apps** → **New OAuth App**
2. **Authorization callback URL** must be exactly `${BACKEND_URL}/auth/github/callback`
   (`http://localhost:8000/auth/github/callback` for local dev)
3. Copy the **Client ID**, generate a **Client secret**, put both in `.env`,
   along with a JWT secret and an encryption key for the per-user GitHub
   token this flow now stores (post-launch — see ARCHITECTURE.md §5p):
   ```bash
   GITHUB_OAUTH_CLIENT_ID=<client id>
   GITHUB_OAUTH_CLIENT_SECRET=<client secret>
   JWT_SECRET=<a real random secret — python3 -c "import secrets; print(secrets.token_hex(32))">
   ENCRYPTION_KEY=<a real Fernet key — python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
   ```
4. `docker compose up -d api` to pick it up

Without one configured, the fastest way in during local dev is pasting a
hand-issued JWT into `localStorage` instead:

```bash
docker compose exec api python -c "
from app.core.auth import create_access_token
print(create_access_token(github_user_id=1, login='you', avatar_url=None))
"
```

Then in the browser devtools console on `http://localhost:5173`:

```js
localStorage.setItem("quorum_ai_jwt", "<paste the token>")
```

...and refresh. Your real repo should now appear in the Repository
Overview table, with a real Monaco diff view on its review detail page
(since `raw_diff` is fetched live via your real `GITHUB_TOKEN` now,
unlike the seeded demo data in DEMO.md, which has none to show).

## Optional: the LLM reasoning stage

Each agent's "why this matters" writeup and the 3-turn conflict debate
need an LLM call; without one configured they degrade to static-analysis-
only findings (Bandit, Semgrep, radon, pylint, jscpd, pytest
--collect-only all still run for real regardless — see ARCHITECTURE.md's
per-agent sections for what each static stage catches on its own).

`OPENAI_API_KEY` + the default `OPENAI_BASE_URL` (`https://api.openai.com/v1`)
works if you have an OpenAI key. Any other OpenAI-chat-completions-compatible
provider also works — e.g. [OpenRouter](https://openrouter.ai/keys):

```bash
OPENAI_API_KEY=<your OpenRouter key>
OPENAI_MODEL=openai/gpt-4o-mini   # OpenRouter namespaces model ids — pick any from https://openrouter.ai/models
OPENAI_BASE_URL=https://openrouter.ai/api/v1
```

then `docker compose up -d api worker beat` to pick it up. Sanity-check it
actually works before opening a PR (a bad key/model surfaces as findings
silently degrading to static-only, not a loud error):

```bash
docker compose exec api python -c "
import asyncio
from app.core.llm_client import LLMClient

async def main():
    client = LLMClient()
    print(await client.complete_json('Respond with JSON only.', 'Return {\"ok\": true}.'))
    await client.aclose()

asyncio.run(main())
"
```

## What's still simulated

- **The Learning Agent's nightly adaptation** (Celery Beat, 3am) needs
  real signals accumulated over time (reactions on posted findings,
  polled every 15 min — see ARCHITECTURE.md §5l) before it has anything
  to adapt from. A single PR's review won't move it.

## Troubleshooting

- **`docker compose up` fails on a port already in use** — something else
  on your machine already has `5173`, `8000`, or `5433`. Stop it, or edit
  the `ports:` mapping in `docker-compose.yml`.
- **Webhook deliveries show 401** — `GITHUB_WEBHOOK_SECRET` in `.env`
  doesn't match what you entered on GitHub's webhook settings page. They
  must be byte-for-byte identical.
- **Webhook deliveries show a connection error, never reach Quorum AI** —
  the ngrok tunnel died or its URL changed (see 3d's note); check
  `docker compose ps ngrok` and `docker compose logs ngrok`.
- **Review never posts even though ingestion succeeded** — check
  `docker compose logs worker` for the actual exception; a bad
  `GITHUB_TOKEN` (wrong scope, expired, revoked) surfaces here as a 403/404
  from GitHub's API, not at webhook-ingestion time.
- **You pasted a secret somewhere it shouldn't be** (chat, a shared
  doc, a commit) — rotate it immediately. Revoke the old PAT and
  generate a new one at https://github.com/settings/tokens, regenerate
  the ngrok authtoken at https://dashboard.ngrok.com, and generate a new
  `GITHUB_WEBHOOK_SECRET` (step 3b) — update both `.env` and the GitHub
  webhook's Secret field together, or deliveries will start failing
  signature verification.
