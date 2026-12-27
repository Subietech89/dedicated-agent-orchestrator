# Stage 1: Build React/Vite dashboard (Debian Bookworm glibc matches runtime stage)
FROM node:22-bookworm-slim AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY frontend/ ./
RUN npm run build

# Stage optional Node.js 22 payload without requiring BuildKit --mount=type=bind
ARG INCLUDE_NODE=false
RUN mkdir -p /opt/node-payload/bin /opt/node-payload/lib && \
    if [ "$INCLUDE_NODE" = "true" ]; then \
      cp -a /usr/local/bin/node /opt/node-payload/bin/node && \
      cp -a /usr/local/lib/node_modules /opt/node-payload/lib/node_modules; \
    fi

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

# Optional Node.js 22 runtime for JS/TS workspace exec (keep INCLUDE_NODE=false for minimal image)
COPY --from=frontend-builder /opt/node-payload/ /usr/local/
RUN if [ -x /usr/local/bin/node ]; then \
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
