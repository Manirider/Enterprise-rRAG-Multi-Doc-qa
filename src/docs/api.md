# API Reference

Base URL: `http://localhost:8000` (all paths below are relative).
Interactive docs: `GET /api/docs` (Swagger) · `GET /api/redoc`.
An OpenAPI document is served at `GET /api/openapi.json`.

---

## Authentication

| Header        | Required for                         | When                                        |
|---------------|--------------------------------------|---------------------------------------------|
| `X-API-Key`   | every route except health/metrics/docs | whenever `API_KEY` is configured           |
| `X-Admin-Key` | `/api/stats`, `/api/admin/*`         | always — these routes **fail closed**: without `ADMIN_API_KEY` configured they return `403 ADMIN_DISABLED` |
| `X-Request-ID`| optional inbound correlation id      | echoed back on every response                |

WebSocket clients cannot set headers, so the key travels as a query parameter:
`ws://localhost:8000/ws/jobs?api_key=…`.

## Error envelope

Every non-2xx response has the same shape:

```json
{
  "detail": "1 file(s) failed validation",
  "code": "UPLOAD_VALIDATION_FAILED",
  "request_id": "9f2c…",
  "details": { "failures": [ { "filename": "notes.txt", "code": "UNSUPPORTED_FILE_TYPE", "message": "…" } ] }
}
```

| Code | Status | Meaning |
|---|---|---|
| `VALIDATION_ERROR` / `NO_FILES` / `TOO_MANY_FILES` | 400/422 | malformed or empty request |
| `UPLOAD_VALIDATION_FAILED` | 400 | per-file policy failure (size/type/magic bytes) |
| `UNAUTHENTICATED` | 401 | missing/incorrect `X-API-Key` |
| `FORBIDDEN` / `ADMIN_DISABLED` | 403 | wrong/absent admin key |
| `NOT_FOUND` | 404 | unknown document, session or job |
| `CONFLICT` | 409 | duplicate resource |
| `RATE_LIMITED` | 429 | throttled; `Retry-After` header set |
| `PARSE_FAILED` / `EMPTY_DOCUMENT` | 422 | document unreadable or image-only |
| `INGESTION_FAILED` | 422 | chunking/indexing/persist failure |
| `EMBEDDING_FAILED` / `LLM_FAILED` / `VECTOR_STORE_FAILED` | 502 | upstream provider outage |
| `INTERNAL_ERROR` | 500 | unexpected (request id in envelope) |

---

## Health & metrics

### `GET /api/health`
Unauthenticated liveness/readiness probe.

```json
{ "status": "ok", "version": "1.0.0", "uptime_seconds": 123.4,
  "checks": { "postgres": true, "qdrant": true } }
```
Returns **503** with `"status": "degraded"` when any check fails.

### `GET /api/metrics`
Prometheus text exposition (`text/plain; version=0.0.4`): request rate and
latency histograms, LLM/embedding calls and tokens, ingestion counters, job
gauges. Restrict at the network layer in production.

---

## Documents

### `POST /api/upload`
`multipart/form-data`, field name **`files`** (repeatable). Accepts PDF and
DOCX, ≤ `MAX_FILE_SIZE_MB` each, ≤ `MAX_FILES_PER_UPLOAD` per batch.

| Query param | Effect |
|---|---|
| `background=true` | enqueue and return immediately with `job_id` (poll `GET /api/jobs/{id}`) |

```bash
curl -X POST http://localhost:8000/api/upload \
  -H "X-API-Key: $API_KEY" \
  -F "files=@report.pdf" -F "files=@policy.docx"
```

```json
{
  "success": true,
  "documents_processed": 2,
  "documents": [
    { "id": "…", "filename": "report.pdf", "file_type": "pdf",
      "upload_date": "2026-01-05T10:00:00Z", "chunk_count": 12,
      "page_count": 3, "size_bytes": 48211, "status": "ready", "error": null }
  ],
  "job_id": null
}
```
Background mode returns `documents_processed: 0` and a `job_id`.

Re-uploading an identical file is a no-op: the response reports the existing
document (`duplicate` handling) instead of embedding it twice.

### `GET /api/documents`
`{ "documents": [ …DocumentOut ] }` — newest first.

### `GET /api/documents/{document_id}`
`{ "document": … }`

### `GET /api/documents/{document_id}/chunks`
Stored chunks with page provenance (used by the UI for source preview and
citation highlighting):

```json
{ "chunks": [ { "chunk_id": "…:3", "page_number": 2, "start_page": 2,
                "end_page": 3, "chunk_index": 3, "text": "…",
                "token_count": 148 } ] }
```

### `DELETE /api/documents/{document_id}`
Removes vectors (Qdrant) and the row + chunk rows (Postgres) in one call.

```json
{ "success": true, "deleted_vectors": 12 }
```

---

## Chat

### `POST /api/chat`

```json
{ "query": "What was total revenue in 2023?", "session_id": "…", "top_k": 5 }
```

* `session_id` — omit to start a new conversation; the returned id is stable
  for follow-ups.
* `top_k` — optional per-request retrieval depth (1–50), default `TOP_K=5`.

```json
{
  "session_id": "1f0e…",
  "answer": "Total revenue reached 4.2 billion dollars in 2023, an increase of 18 percent.",
  "citations": [
    { "document_id": "…", "document_name": "report.pdf", "page_number": 1,
      "start_page": 1, "end_page": 1, "chunk_id": "…:0",
      "snippet": "Total revenue reached 4.2 billion dollars…", "score": 0.83 }
  ],
  "context_found": true,
  "verification": { "score": 0.81, "passed": true, "reason": null },
  "usage": { "prompt_tokens": 910, "completion_tokens": 96, "total_tokens": 1006 },
  "latency_ms": 1840.2
}
```

**Threshold gate.** When retrieval finds nothing above `SCORE_THRESHOLD`
(0.75), the model is never called:

```json
{ "answer": "I could not find an answer in the provided documents.",
  "citations": [], "context_found": false,
  "verification": { "score": 0.41, "passed": false, "reason": "below_threshold" }, … }
```

### `POST /api/chat/stream`
Identical request; the response is **Server-Sent Events**:

```
event: meta
data: {"session_id":"…","model":"gpt-4o"}

event: delta
data: {"text":"Total revenue"}

event: citations
data: {"citations":[{"document_name":"report.pdf","page_number":1,…}]}

event: done
data: {"usage":{…},"latency_ms":1840.2,"context_found":true}

event: error
data: {"detail":"…","code":"LLM_FAILED"}
```

Clients read it with `EventSource` or `fetch` + `ReadableStream` (see
`src/frontend/src/api/client.ts`).

---

## Sessions

| Method & path | Purpose |
|---|---|
| `POST /api/sessions` | `{ "title": "…" }` → `{ "session": … }` (defaults to `"New conversation"`) |
| `GET /api/sessions` | `{ "sessions": [...] }` |
| `GET /api/sessions/{id}/messages` | `{ "messages": [ { "role", "content", "citations": [...] } ] }` |
| `DELETE /api/sessions/{id}` | `{ "success": true, "deleted_messages": 2 }` |

Assistant messages persist the citations that backed them, so history (and any
later audit) reproduces the evidence.

---

## Jobs & admin

### `GET /api/jobs/{job_id}`
```json
{ "job_id": "…", "status": "running", "stage": "embedding",
  "processed": 2, "total": 5, "documents": [...], "error": null,
  "created_at": "…", "updated_at": "…" }
```
`status`: `pending → running → completed | failed`. Per-file failures appear in
`errors[]` while `status` stays `completed` (partial success). Unknown id → 404.

### `GET /api/stats` *(admin)*
```json
{ "documents": 12, "chunks": 148, "sessions": 4, "messages": 31,
  "collections": 1, "vector_points": 148, "active_jobs": 0,
  "reranker": "hybrid-lexical", "chunking_strategy": "recursive" }
```

### `DELETE /api/admin/collection` *(admin)*
Drops and recreates the Qdrant collection (destructive — documents must be
re-uploaded). `{ "success": true, "recreated": true }`

---

## WebSocket

### `ws://…/ws/jobs`
Server pushes job progress; the client may send any text (used as a keep-alive).

```json
{"type":"job.progress","job_id":"…","stage":"embedding","processed":2,"total":5}
{"type":"job.completed","job_id":"…","processed":5,"failed":0}
{"type":"job.failed","job_id":"…","error":"…"}
{"type":"ping"}
```

Auth failures close with code **4401**. Events are buffered per-socket; a slow
consumer drops its *oldest* event (progress is idempotent) instead of blocking
ingestion.
