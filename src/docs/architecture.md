# Architecture

How the platform is put together, why each decision was made, and where to
change things.

---

## 1. Layered view

```
┌──────────────────────────────────────────────────────────────────────────┐
│  api/            presentation layer                                     │
│    routes/       HTTP + WebSocket endpoints (thin: validate → call)     │
│    schemas/      Pydantic DTOs - the wire contract                      │
│    middleware/    request-id, security headers, CORS, rate limiting      │
│    dependencies/  Container (composition root) + FastAPI dependencies   │
├──────────────────────────────────────────────────────────────────────────┤
│  services/       application layer (use cases)                          │
│    ingestion/    parsers → chunker → embedder → index → persist         │
│    retrieval/    dense + lexical search, fusion, reranking              │
│    query/        ask/stream orchestration, conversational memory        │
│    llm/          OpenAI adapter, prompts, streaming JSON parser         │
│    embeddings/   batched, retrying embedding client                     │
│    citation/     chunk → citation mapping, grounding verification       │
│    chunking/     fixed / recursive / semantic strategies                │
├──────────────────────────────────────────────────────────────────────────┤
│  domain/         enterprise rules - zero dependencies                   │
│    entities/     Document, TextChunk, Session, Message, Citation …      │
│    interfaces/   Ports: Embedder, LLMClient, VectorStore, *Repository   │
├──────────────────────────────────────────────────────────────────────────┤
│  repositories/ + database/   adapters (implements the ports)            │
│    Postgres*Repository (SQLAlchemy async)   InMemory* (tests)           │
│    database/postgres.py  engine & unit-of-work   database/qdrant.py     │
├──────────────────────────────────────────────────────────────────────────┤
│  core/           cross-cutting: config, security, logging, metrics,     │
│                  exceptions, token accounting                           │
└──────────────────────────────────────────────────────────────────────────┘
```

**Dependency rule:** arrows only point inward. `domain` imports nothing from
the rest of the app; `services` import `domain` + `core`; `api` imports
`services`. Adapters (`repositories/`, `database/`) depend on `domain`
interfaces, never the other way round. Enforced by convention and by the
import smoke test (`src/scripts/smoke_imports.py`).

## 2. Dependency injection

`api/dependencies/container.py` is the single composition root:

```python
container = Container(settings)          # builds every long-lived object
container.replace(embedder=..., llm=..., vector_store=...)   # test seams
app = create_app(settings, container=container)
```

* Hand-rolled rather than a reflective DI framework: every object's lineage is
  visible in one file, there is no import-order magic, and construction costs
  microseconds (tests build hundreds of isolated apps per run).
* Swappable adapters are limited to the three paid/external boundaries —
  `embedder`, `llm`, `vector_store`. Everything else is rebuilt automatically
  by `_build_derived()` when a swap happens.
* The container lives on `app.state.container`; routes reach it through
  `Depends(get_container)`.

## 3. Request pipeline

Middleware order (outermost first):

1. **`RequestContextMiddleware`** — assigns/propagates `X-Request-ID`, binds it
   to a contextvar (so every log line correlates), and records RED metrics
   (rate/duration/errors) per route.
2. **`SecurityHeadersMiddleware`** — `nosniff`, `X-Frame-Options: DENY`, etc.
3. **`CORSMiddleware`** — answers OPTIONS *before* throttling so a browser
   never observes 429 on a preflight.
4. **`RateLimitMiddleware`** — fixed-window per-client limiter, sheds load
   closest to the work; `/api/health` is exempt so probes always succeed.

Errors funnel through `middleware/errors.py`, which converts the typed
exceptions in `core/exceptions.py` into one envelope:

```json
{ "detail": "…", "code": "UNSUPPORTED_FILE_TYPE", "request_id": "…", "details": { } }
```

## 4. Ingestion (upload) flow

```
POST /api/upload
  └─ validate_files()        size / extension / magic bytes / batch limits
      └─ IngestionPipeline.ingest()
           1. sha256 checksum        → dedup & crash-repair detection
           2. parser (PDF | DOCX)    → PageSegment[] with real page numbers
           3. chunker (recursive)    → page-aware ChunkDraft[] (1000/200)
           4. embedder (batched)     → vectors
           5. vector upsert          → Qdrant, deterministic point ids
           6. replace_chunks()       → Postgres, one transaction
```

Failure semantics:

* whatever stage fails, the document row is marked `failed` with a short error
  and `INGESTION_FAILURES{stage}` is incremented;
* vectors are written **before** the relational commit and point ids are
  `uuid5(chunk.id)`, so a crash mid-flight is repaired by re-uploading the
  same file (stale points are deleted first);
* sync mode re-raises the first typed error only if *nothing* succeeded;
  background mode records per-file failures in `job.errors` while
  `job.status` stays `completed`.

Background uploads (`?background=true`) run under `JobManager` (bounded by
`INGESTION_WORKERS`), publish progress to an `EventBus`, and are observable
via `GET /api/jobs/{id}` and the `WS /ws/jobs` socket.

## 5. Query (chat) flow

```
POST /api/chat
  1. sanitize query (prompt-injection patterns, control chars, length)
  2. conversation memory: last HISTORY_MAX_PAIRS pairs, token-budgeted;
     follow-ups are rewritten ("what did it say?" → explicit subject)
  3. retrieve: dense top-K×4  +  BM25 lexical  →  linear fusion
     (0.60 dense / 0.25 lexical / 0.15 query-coverage) → rerank → top-5
  4. THRESHOLD GATE: best score < SCORE_THRESHOLD (0.75)
        → answer "I could not find an answer in the provided documents."
          with context_found=false and NO LLM call
  5. build prompt (system rules + numbered context + history + question)
  6. LLM (temperature 0, JSON mode) → {"answer", "citations"}
  7. citation service maps model indices → real chunks; a grounding check
     re-scores the answer against the context and retries once if weak
  8. persist user + assistant messages (with citations) and return
```

Anti-hallucination is layered: **retrieval gate** (no evidence → no answer),
**structural** (JSON schema the model cannot escape), **semantic** (grounding
verification with retry), **provenance** (every citation carries document,
page range, chunk id and the exact snippet).

## 6. Data ownership

| Data                    | Store          | Why                                          |
|-------------------------|----------------|----------------------------------------------|
| documents, sessions, messages, chunk text | PostgreSQL | transactions, joins, referential integrity   |
| chunk embeddings + payload | Qdrant      | ANN search, payload filters, horizontal scale |
| job state, rate-limit counters, metrics   | in-process | short-lived; a DB would add operational cost |

Chunk text lives in **both**: Postgres keeps it for audit/preview/citation
rendering, Qdrant keeps the vector + payload for search. `DELETE` clears both
sides in that order (vectors first, so a partial failure never leaves
unreachable vectors).

## 7. Observability

* **Logs** — stdlib `logging` + JSON formatter; `request_id`/`session_id`
  propagate through `contextvars` across `await` points. Extras are whitelisted
  and never re-emit reserved `LogRecord` attributes.
* **Metrics** — `core/metrics.py` implements the Prometheus text format
  (counter/gauge/histogram with labels) with zero dependencies; exposed at
  `/api/metrics`.
* **Health** — `/api/health` probes Postgres and Qdrant, returns 503 when
  degraded so Docker/Kubernetes can react instead of failing requests one by
  one.

## 8. Testing strategy

| Layer        | Approach                                                          |
|--------------|-------------------------------------------------------------------|
| unit         | pure logic: chunking, security, tokens, metrics, prompts, memory  |
| integration  | real SQLAlchemy on SQLite, real parsers, stubbed OpenAI/Qdrant    |
| e2e          | full ASGI stack via `TestClient`, real HTTP semantics, SSE, WS    |

Paid boundaries use **fakes, not mocks**: `FakeEmbedder` (deterministic
hashing vectors), `FakeVectorStore` (real cosine), `FakeLLM` (answers by
quoting context). Because they behave like the real thing, tests assert on
*behaviour* (thresholds actually discriminate) instead of on call counts.

See `src/docs/testing.md` for the full matrix and how to run it.

## 9. Deliberate trade-offs

| Decision | Rationale |
|---|---|
| Linear fusion instead of RRF for hybrid search | keeps scores on the cosine scale so the 0.75 threshold remains meaningful |
| Hand-rolled DI container | explicit, cheap, no import-order sensitivity |
| Hand-rolled metrics registry | no `prometheus-client` dependency; exposition format is ~200 lines |
| Recursive chunking as default | best page-boundary fidelity per unit of cost (see `chunking.md`) |
| In-process job registry | jobs live seconds; a queue adds ops surface without benefit — interface allows swapping in Redis/RQ |
| Semantic chunking degrades to recursive | an embedding outage must not take down ingestion |
