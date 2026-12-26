# Stage 1: Build React/Vite dashboard (Debian Bookworm glibc matches runtime stage)
FROM node:22-bookworm-slim AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY frontend/ ./
RUN npm run build

# Stage 2: Python 3.12 runtime (non-root, no Docker socket)
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ORCHESTRATOR_DATABASE_PATH=/data/orchestrator.db \
    ORCHESTRATOR_BACKUP_DIR=/data/backups \
    ORCHESTRATOR_WORKSPACES_DIR=/data/workspaces \
    ORCHESTRATOR_SCAFFOLDS_DIR=/app/scaffolds \
    ORCHESTRATOR_FRONTEND_DIST_DIR=/app/frontend/dist

RUN apt-get update && \
    apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*

# Optional Node.js 22 runtime for JS/TS workspace exec (keep false for minimal image)
ARG INCLUDE_NODE=false
RUN --mount=type=bind,from=frontend-builder,source=/usr/local,target=/mnt/node \
    if [ "$INCLUDE_NODE" = "true" ]; then \
      cp -a /mnt/node/bin/node /usr/local/bin/node && \
      cp -a /mnt/node/lib/node_modules /usr/local/lib/node_modules && \
      ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
      ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && \
      node --version && npm --version; \
    fi

WORKDIR /app

COPY pyproject.toml README.md ./
COPY app/ ./app/
COPY scaffolds/ ./scaffolds/
RUN pip install --upgrade pip && pip install .

COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

RUN useradd --create-home --uid 10001 orchestrator && \
    mkdir -p /data/backups /data/workspaces && \
    chown -R orchestrator:orchestrator /app /data

USER orchestrator
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
