# =============================================================================
# Enterprise RAG Multi-Doc QA - backend image (FastAPI / Python 3.12)
#
# Multi-stage build:
#   1. `builder`  - creates a venv and installs pinned runtime dependencies.
#   2. `runtime`  - copies only the venv + application source, runs as a
#                   non-root user. No compilers, no pip cache, no build tools.
#
# Build:  docker build -t rag-backend .
# Run:    docker run -p 8000:8000 --env-file .env rag-backend
# =============================================================================

FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

# Virtualenv in a fixed location so the runtime stage can copy it verbatim.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    ENVIRONMENT=production

# Dedicated unprivileged user: a compromised request handler must not be able
# to modify the application or read host resources.
RUN groupadd --system --gid 1000 app \
    && useradd --system --uid 1000 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app src ./src
COPY --chown=app:app pyproject.toml ./

# Entrypoint waits for the database, bootstraps the schema and then replaces
# itself with the API process (so signals reach uvicorn, not the shell).
COPY --chown=app:app src/docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

USER app

EXPOSE 8000

# /api/health returns 503 when Postgres or Qdrant is down, which correctly
# marks the container unhealthy so the orchestrator can act on it.
HEALTHCHECK --interval=15s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# `python -m api.main` configures uvicorn with our structured logging
# (log_config=None) instead of uvicorn's default text logs.
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
