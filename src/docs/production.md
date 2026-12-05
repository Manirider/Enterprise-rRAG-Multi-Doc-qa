# Production deployment

Everything needed to run, harden and operate this platform outside a laptop.

---

## 1. Quick start

```bash
cp .env.example .env          # then edit: OPENAI_API_KEY, ADMIN_API_KEY, API_KEY
docker compose up --build
```

| Service    | URL                                |
|------------|------------------------------------|
| Frontend   | http://localhost:3000              |
| API + docs | http://localhost:8000/api/docs     |
| Metrics    | http://localhost:8000/api/metrics  |
| Qdrant     | http://localhost:6333 (internal)   |
| Postgres   | localhost:5432 (internal)          |

`docker compose ps` shows health; `api` refuses to start until Postgres and
Qdrant are healthy, then runs `src/scripts/migrate.py` (idempotent schema
bootstrap) before launching uvicorn.

**Minimum environment:** `OPENAI_API_KEY`. Everything else has a working
default for local use.

---

## 2. Configuration

All settings live in `src/core/config.py` (pydantic-settings, `.env` or real
environment variables). The full annotated list is `.env.example`.

Production-only validations (`ENVIRONMENT=production`) fail fast at startup:

* `OPENAI_API_KEY` must be set
* `API_KEY` must be set (auth is not optional in production)
* `DATABASE_URL` must not be SQLite

| Group | Keys | Notes |
|---|---|---|
| Security | `API_KEY`, `ADMIN_API_KEY`, `CORS_ORIGINS`, `RATE_LIMIT_*` | admin routes fail **closed** when `ADMIN_API_KEY` is unset |
| Datastores | `DATABASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION` | Qdrant API key supported for Qdrant Cloud |
| Models | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `EMBEDDING_MODEL`, `LLM_MODEL`, `LLM_TEMPERATURE` | point `OPENAI_BASE_URL` at an internal gateway |
| Ingestion | `CHUNK_SIZE`, `CHUNK_OVERLAP`, `CHUNKING_STRATEGY`, `MAX_FILE_SIZE_MB`, `MAX_FILES_PER_UPLOAD`, `INGESTION_WORKERS` | see `chunking.md` |
| Retrieval | `TOP_K`, `SCORE_THRESHOLD`, `ENABLE_HYBRID_SEARCH`, `ENABLE_RERANKING`, `MIN_GROUNDING_SCORE` | see `architecture.md` §5 |

> **Changing `QDRANT_DIMENSION` or `EMBEDDING_MODEL` requires re-uploading
> every document** — vectors are not re-embedded automatically.

---

## 3. Security posture

**Already implemented** (verify, don't re-implement):

| Control | Where |
|---|---|
| API-key auth (`X-API-Key`), constant-time compare | `api/dependencies/auth.py`, `core/security.py` |
| Admin routes fail closed | `api/dependencies/auth.py` |
| File validation: extension, MIME, magic bytes, size, batch limits | `core/security.validate_upload`, `services/ingestion/validators.py` |
| Prompt-injection neutralisation on user input (and re-check in the system prompt) | `core/security.sanitize_user_input` |
| Fixed-window rate limiting with `Retry-After` | `api/middleware/rate_limit.py` |
| Security headers, CORS allow-list | `api/middleware/security_headers.py`, `api/app.py` |
| Non-root container user | `Dockerfile` |
| Structured error envelopes (no stack traces / internals leaked) | `api/middleware/errors.py` |

**Your responsibilities:**

1. **Secrets** — put real keys in `.env` (git-ignored) or a secret manager.
   Never bake them into images: `.dockerignore` excludes `.env*`.
2. **TLS** — terminate HTTPS at a load balancer or nginx; the app speaks HTTP.
3. **Network** — publish only `80/3000` (or just the LB). Remove the
   `ports:` mappings for Postgres and Qdrant in `docker-compose.yml`; they
   exist for local debugging only.
4. **`/api/metrics`** — unauthenticated by design (scrapers rarely send
   headers). Restrict it at the network layer or front it with an authenticating
   proxy.
5. **Rate limits** — `RATE_LIMIT_REQUESTS=60/min` is a permissive default;
   lower it for public endpoints and raise `INGESTION_WORKERS` only if your
   embedding quota allows.
6. **Uploads** — `MAX_FILE_SIZE_MB=20` / `MAX_FILES_PER_UPLOAD=10` bound a
   single request's blast radius. Parser processes are in-process: for
   untrusted input at scale, move parsing to an isolated worker (see §6).

---

## 4. Database migrations

`ENVIRONMENT=production` **never** auto-creates tables at boot. Schema is
bootstrapped explicitly:

```bash
docker compose exec api python src/scripts/migrate.py           # create missing
docker compose exec api python src/scripts/migrate.py --drop     # destructive, dev/CI
```

`create_all` only adds missing tables and never alters existing ones, so it is
safe to re-run on every deploy. The recommended path for a real schema history
is **Alembic**:

```bash
pip install alembic
alembic init migrations            # set sqlalchemy.url = DATABASE_URL
alembic revision --autogenerate -m "initial"
alembic upgrade head
```

Until Alembic exists, `migrate.py` is the single bootstrap entrypoint (the
container entrypoint already runs it, with a retry loop for slow databases).

---

## 5. Observability

**Logs** — one JSON object per line on stdout (picked up by Docker/Loki/ELK):

```json
{"ts":"2026-01-05T10:00:00.123Z","level":"INFO","logger":"services.ingestion.pipeline",
 "message":"ingestion.completed","request_id":"…","document_id":"…","chunks":12,
 "duration_ms":842.11,"duplicate":false}
```

`request_id` is bound via contextvars, so every line emitted while handling a
request carries it — including lines from nested services. Send
`X-Request-ID` to correlate with a client-side trace.

**Metrics** — Prometheus at `/api/metrics`:

| Metric | Labels | Meaning |
|---|---|---|
| `http_requests_total` | method, path, status | RED metrics |
| `http_request_duration_seconds` | method, path | latency histogram |
| `llm_requests_total` / `llm_request_duration_seconds` | model, outcome | provider health + cost |
| `llm_tokens_total` | model, direction | spend attribution |
| `embedding_requests_total` / `embedding_texts_total` | model, outcome | ingestion cost |
| `documents_ingested_total` / `chunks_created_total` | file_type / strategy | pipeline throughput |
| `ingestion_duration_seconds` / `ingestion_failures_total` | file_type / stage | where uploads break |
| `retrieval_score` | — | gate quality (watch for drift below threshold) |

Suggested alerts: `rate(llm_requests_total{outcome="error"}[5m]) > 0.05`,
`histogram_quantile(0.95, http_request_duration_seconds) > 2`,
`ingestion_failures_total` increasing, `/api/health` returning 503.

**Health** — `/api/health` is 200 only when Postgres *and* Qdrant answer;
otherwise 503 so Docker/Kubernetes mark the container unhealthy.

---

## 6. Scaling

| Dimension | Approach |
|---|---|
| API throughput | `docker compose up --scale api=4` behind a LB; stateless except the in-process rate limiter (per-replica — use a shared store if you need global limits) and the job registry (jobs are bound to the replica that accepted the upload; expose uploads through one replica or move `JobManager` to Redis) |
| Ingestion | raise `INGESTION_WORKERS` (bounds embedding concurrency); upload batches are processed sequentially per job |
| Postgres | `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW`; add a read replica for `GET /api/documents` if listings dominate |
| Qdrant | shard by collection; `QDRANT_API_KEY` + separate cluster for production |
| Long answers | `POST /api/chat/stream` keeps connections short-lived for the LB (`proxy_buffering off` is already set in `src/docker/nginx.conf`) |

Single-container uvicorn is the default (async I/O makes one worker efficient).
Move to multiple workers only after measuring: `python -m api.main` →
`uvicorn api.main:app --workers N`, noting that each worker owns its own
metrics registry and rate-limit state.

---

## 7. Backup & disaster recovery

```bash
# Postgres (documents, sessions, messages, chunk text)
docker compose exec postgres pg_dump -U rag rag > backup.sql
# Qdrant (vectors)
docker run --rm -v enterprise-rag_qdrant_data:/storage \
  -v "$PWD":/backup qdrant/qdrant:v1.12.5 \
  tar czf /backup/qdrant.tgz -C /storage .
```

Vectors are **reproducible**: if Qdrant data is lost, re-uploading the source
documents rebuilds it (deterministic point ids make this idempotent). Postgres
holds the only non-recoverable state — chat history — so prioritise it.

---

## 8. Pre-launch checklist

- [ ] `ENVIRONMENT=production` and startup validation passes
- [ ] `API_KEY` and `ADMIN_API_KEY` set (strong, rotated)
- [ ] `CORS_ORIGINS` lists only your frontend origins
- [ ] Postgres/Qdrant port mappings removed from the published compose file
- [ ] TLS terminated upstream; `/api/metrics` not publicly reachable
- [ ] `.env` never committed; secrets from a secret manager in CI
- [ ] `RATE_LIMIT_*` tuned for your traffic
- [ ] Backup job scheduled for Postgres (§7)
- [ ] Alerts wired to `/api/health` and the metrics in §5
- [ ] `docker compose config` passes in CI with production env values
