from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging_config import configure_logging
from app.routers import api, auth, metrics, webhook

configure_logging()

app = FastAPI(title="Quorum AI")

# Weekend 14: the Vite dev server (localhost:5173) and the API
# (localhost:8000) are different origins even in local dev, so the browser
# needs an explicit CORS allowance for the frontend's fetch() calls to
# /api/* and /auth/* — the webhook route never needed this since GitHub
# calls it server-to-server, not from a browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(webhook.router)
app.include_router(auth.router)
app.include_router(api.router)
app.include_router(metrics.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
