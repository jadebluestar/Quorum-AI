FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends gcc nodejs npm && rm -rf /var/lib/apt/lists/*

# Semgrep is shelled out to as a CLI, never imported as a library, and its
# own dependency pins collide with FastAPI's — so it gets its own venv
# instead of living in the main requirements.txt.
RUN python -m venv /opt/semgrep-venv && /opt/semgrep-venv/bin/pip install --no-cache-dir semgrep
ENV SEMGREP_BIN=/opt/semgrep-venv/bin/semgrep

# jscpd (Weekend 7, Code Quality agent's copy-paste detector) is a Node.js
# tool — installed globally so app/services/jscpd_runner.py can invoke the
# plain "jscpd" binary directly instead of paying npx's resolution overhead
# on every call (JSCPD_BIN overrides app/core/config.py's "npx --yes jscpd"
# default, which is what host-side dev runs use instead).
RUN npm install -g jscpd
ENV JSCPD_BIN=jscpd

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-download the MiniLM embedding model (Weekend 9, conflict detection +
# Weekend 11's Synthesis dedup) into the image at build time, so the first
# review job in a fresh container doesn't pay a HuggingFace Hub download
# + hit a cold cache on the request path. HF_HUB_OFFLINE=1 is set *after*
# this step (not before) — sentence-transformers still does an online
# "has this changed" check on every load otherwise, even with a warm local
# cache, which defeats the point of baking it in.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
ENV HF_HUB_OFFLINE=1

COPY . .

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
