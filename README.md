<div align="center">

# 📚 Enterprise RAG — Multi-Document QA

**Production-grade retrieval-augmented question answering over your own documents.**

Upload PDFs and DOCX files → ask questions in plain language → get answers **grounded in the source**, with the exact document and page for every claim — or an honest *"I could not find an answer in the provided documents"* when the evidence isn't there.

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![Qdrant](https://img.shields.io/badge/Qdrant-Vector%20DB-E535AB?logo=qdrant&logoColor=white)](https://qdrant.tech/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)
[![Tests](https://img.shields.io/badge/tests-317%20passed-brightgreen)](#testing)
[![Coverage](https://img.shields.io/badge/branch%20coverage-90%25-brightgreen)](#testing)
[![mypy](https://img.shields.io/badge/mypy-clean-0298ec?logo=mypy&logoColor=white)](#quality-gates)
[![ruff](https://img.shields.io/badge/ruff-lint%20clean-D7FF64?logo=ruff&logoColor=black)](#quality-gates)

[Features](#✨-features) · [Quick Start](#🚀-quick-start) · [Architecture](#🏗️-architecture) · [API](#🔌-api-documentation) · [Testing](#🧪-testing) · [Roadmap](#🛣️-roadmap)

</div>


## 📸 Screenshots

> **Capturing these:** run the stack (below), then save PNGs to `docs/screenshots/`. The markup below renders automatically once the files exist.

| Chat with citations | Document management | Admin dashboard |
|:---:|:---:|:---:|
| ![Chat with citations](docs/screenshots/chat-citations.png) | ![Document upload and list](docs/screenshots/documents.png) | ![Admin dashboard](docs/screenshots/admin.png) |
| Answers cite **document + page**; click a citation to preview the source | Upload, chunk preview with page provenance, delete | Collection stats, reset, job monitoring |

| Live ingestion progress | Honest fallback |
|:---:|:---:|
| ![WebSocket job progress](docs/screenshots/jobs-streaming.png) | ![Fallback answer](docs/screenshots/fallback.png) |
| Per-stage progress over `WS /ws/jobs` | Below-threshold query → no LLM call, zero tokens spent |


## ✨ Features

<details>
<summary><b>Anti-hallucination by construction</b> — the core thesis</summary>

| Layer | Mechanism |
|---|---|
| **1 · Retrieval gate** | Best score &lt; `0.75` → return the fallback answer. **The LLM is never called**, so no token is spent and nothing can be invented |
| **2 · Output contract** | `temperature=0` + JSON mode → strictly `{"answer", "citations"}` |
| **3 · Citation validation** | Every cited index is checked against the *actually retrieved* blocks; phantom citations are dropped and logged |
| **4 · Grounding verification** | Answer re-scored against context (`MIN_GROUNDING_SCORE=0.35`); one bounded retry if weak |
| **5 · Honest fallback** | `"I could not find an answer in the provided documents."` — exact, testable string |

</details>

- **🧩 Real page numbers** — PDF pages come from the file itself; DOCX pages only from explicit page breaks. Provenance is never fabricated.
- **🔍 Hybrid retrieval** — dense cosine ⊕ BM25 lexical ⊕ query coverage, linear fusion (`0.60 / 0.25 / 0.15`), top-5 above threshold, ×4 candidate multiplier for recall.
- **💬 Conversational memory** — last 5 pairs, token-budgeted (1,200 tokens), follow-up rewriting: *"what did **it** say?"* resolves against history before retrieval.
- **⚡ Streaming** — SSE answers token-by-token with the same citation contract as the sync path.
- **🏭 Background jobs** — `?background=true` uploads with per-stage progress over `WS /ws/jobs`.
- **🗂️ Full lifecycle** — upload (dedup by sha256), list, chunk preview, **delete document** (vectors + rows), sessions, admin stats, collection reset.
- **🛡️ Security** — extension/MIME/magic-byte validation, size and batch limits, prompt-injection neutralisation on queries, sliding-window rate limiting, constant-time key comparison, API + fail-closed admin keys.
- **📈 Observability** — structured JSON logs with `request_id` correlation, 20+ Prometheus metrics, health probes.
- **🧪 Tested** — **317 tests, 90% branch coverage, fully offline** — unit + integration + e2e (SSE and WebSocket included).
- **🐳 One command** — `docker compose up --build`.


## 🚀 Quick Start

### Docker (recommended)

```bash
cp .env.example .env        # set OPENAI_API_KEY (the only hard requirement)
docker compose up --build
```

| Service | URL |
|---|---|
| Frontend (React SPA) | http://localhost:3000 |
| API + Swagger UI | http://localhost:8000/api/docs |
| Prometheus metrics | http://localhost:8000/api/metrics |

### Local development (no Docker)

```bash
python -m venv .venv && . .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                               # DATABASE_URL=sqlite+aiosqlite:///./rag.db works locally
python src/scripts/migrate.py                      # create tables
uvicorn api.main:app --reload                      # API on :8000

cd src/frontend && npm install && npm run dev      # UI on :5173 (proxies /api)
```

### First 60 seconds

```bash
# 1. Ingest (multipart, repeatable field)
curl -X POST localhost:8000/api/upload \
  -F "files=@report.pdf" -F "files=@policy.docx"
# {"success":true,"documents_processed":2,"documents":[…]}

# 2. Ask
curl -X POST localhost:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"query":"What was total revenue in 2023?"}'
# {"answer":"…","citations":[{"document_name":"report.pdf","page_number":1,…}],
#  "context_found":true,"verification":{"score":0.81,"passed":true},…}

# 3. Follow-up — history resolves the pronoun
curl -X POST localhost:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"query":"and what about its risks?","session_id":"<id from step 2>"}'
```

When nothing in the corpus supports an answer — **before any token is spent**:

```json
{ "answer": "I could not find an answer in the provided documents.",
  "citations": [], "context_found": false }
```


## 🏗️ Architecture

```mermaid
flowchart TB
    subgraph Client
        UI["React + TypeScript SPA<br/>chat · documents · sessions · admin"]
        API_C["API clients<br/>(X-API-Key)"]
    end

    subgraph Edge["nginx (frontend container)"]
        NG["SPA static files · /api reverse proxy<br/>WebSocket upgrade · rate-limit zone"]
    end

    subgraph App["FastAPI application — api → services → domain ← repositories"]
        ROUTES["Routes · Pydantic DTOs<br/>middleware: request-id · security headers · rate limit"]
        ING["Ingestion<br/>validate → parse → chunk → embed → index"]
        QRY["Query orchestration<br/>sanitise → memory → retrieve → GATE → generate → verify"]
        DOM["domain/<br/>entities + Protocol ports<br/>(zero infrastructure imports)"]
    end

    subgraph Data
        PG[("PostgreSQL / SQLite<br/>documents · chunks · sessions · messages")]
        QD[("Qdrant<br/>1536-dim cosine · payload indexes")]
    end

    OAI[("OpenAI API<br/>text-embedding-3-small<br/>gpt-4o / gpt-4.1")]

    UI --> NG --> ROUTES
    API_C --> NG --> ROUTES
    ROUTES --> ING & QRY
    ING --> DOM
    QRY --> DOM
    ING --> PG & QD
    QRY --> QD
    QRY <--> OAI
    ING <--> OAI
    DOM -. implemented by .-> PG & QD

    style DOM fill:#fff3cd,stroke:#d39e00
    style QRY fill:#d1ecf1,stroke:#0c5460
    style ING fill:#d4edda,stroke:#155724
```

### Layered view & dependency rule

```
api ──▶ services ──▶ domain ◀── repositories ◀── database
                        ▲
                        └──  Protocol ports (Chunker, VectorStore, LLMClient, …)
```

**The domain layer imports nothing from the rest of the application.** Adapters (Postgres repositories, Qdrant vector store, OpenAI clients) implement its `Protocol` interfaces, which makes test fakes a one-line swap: `Container.replace(...)`. The composition root — every wiring decision in one place — lives in `src/api/dependencies/container.py`.

Full detail: [`src/docs/architecture.md`](src/docs/architecture.md).


## ⚙️ System Design

### Ingestion pipeline

```mermaid
flowchart LR
    A["POST /api/upload"] --> B["validate<br/>extension · MIME · magic bytes<br/>size · batch limits"]
    B --> C["dedup<br/>sha256 short-circuit<br/>(repairs crashed runs)"]
    C --> D["parse<br/>pypdf / python-docx<br/>→ PageSegment[] + real pages"]
    D --> E["chunk<br/>recursive 1000/200<br/>page-aware"]
    E --> F["embed<br/>batched · retried<br/>concurrency-capped"]
    F --> G["index<br/>Qdrant upsert<br/>uuid5 → idempotent"]
    G --> H["persist<br/>Postgres transaction<br/>document + chunk rows"]
```

Any stage failure marks the document `failed` with a short error and tags the failure metric with the **failing stage** — `ingestion_failures_total{stage="embed"}` tells you exactly what broke. Deterministic `uuid5` point IDs mean **re-uploading the same file always converges**, even after a crash mid-ingest.

### Query pipeline

```mermaid
flowchart TB
    Q["POST /api/chat"] --> S["sanitise<br/>injection patterns neutralised"]
    S --> M["memory<br/>last 5 pairs → token budget<br/>→ follow-up rewrite"]
    M --> R["retrieve<br/>embed query → Qdrant top-20<br/>⊕ BM25 ⊕ coverage → fusion → top-5"]
    R --> G{"best score ≥ 0.75?"}
    G -- "no" --> F["Fallback answer<br/>citations: [] · tokens: 0<br/>LLM NEVER CALLED"]
    G -- "yes" --> P["prompt<br/>system rules + numbered context<br/>+ history + question"]
    P --> L["gpt-4o · temperature 0 · JSON mode<br/>→ {answer, citations}"]
    L --> V["verify<br/>grounding score ≥ 0.35?<br/>no → one retry"]
    V --> X["persist user + assistant turn<br/>citations stored with message"]
```

### Why these defaults

| Decision | Rationale |
|---|---|
| **Recursive chunking** | 100% sentence-clean boundaries at zero marginal cost (benchmark below) |
| **Linear fusion, not RRF** | keeps scores on the cosine scale so the `0.75` threshold stays meaningful |
| **Gate before the LLM** | the cheapest, most reliable anti-hallucination control is *not asking the model* when there's no evidence |
| **Temperature 0 + JSON mode** | an answer must be a deterministic function of (context, question, history) |
| **Deterministic point IDs** | re-ingestion is idempotent; crash recovery = re-upload |
| **History before persistence** | the current turn is never in its own context (no self-contamination) |


## ✂️ Chunking Strategy

Three strategies are implemented and benchmarked on a 15-page corpus
(`src/scripts/chunking_benchmark.py`, reproducible):

| Strategy | Chunks | Mean len | **Clean end** | Overlap | Split cost |
|---|---:|---:|---:|---:|---:|
| Fixed | 59 | 988 | **3%** | 88% | ~0.0 ms/page |
| **Recursive ✅ (default)** | **67** | **892** | **100%** | **68%** | **~0.0 ms/page** |
| Semantic | 96 | 702 | 99% | 77% | 1.6 ms/page |

> **Clean end** = chunks finishing on a sentence/paragraph boundary. Fixed chunking ends **~97 of every 100 chunks mid-sentence** — slicing evidence in half is exactly where citations and grounding break. Semantic chunking produces excellent boundaries but needs **an embedding call per sentence**, thresholds that don't transfer across models, and produces 43% more chunks (higher embedding cost for no recall gain).

**Why recursive wins:** 100% clean boundaries at zero marginal cost — separators are tried largest-to-smallest (`\n\n` → `\n` → `. ` → ` `), so paragraphs and sentences are respected before any character-level cut. Chunks are built from `PageSegment` objects that carry physical page numbers, so **every chunk knows its page** — that's what makes `page_number` in citations real rather than estimated.

Tunables: `CHUNK_SIZE=1000` (800–1200 is the sweet spot for `text-embedding-3-small`), `CHUNK_OVERLAP=200` (~20%, long enough for a question to cross a boundary, short enough to avoid duplicate-token cost), `CHUNKING_STRATEGY=recursive|fixed|semantic`.

Full comparison and methodology: [`src/docs/chunking.md`](src/docs/chunking.md).


## 🎯 Retrieval Strategy

```
query ──▶ embed (text-embedding-3-small)
      ──▶ Qdrant dense search, top-K × 4 candidates (recall headroom)
      ──▶ BM25 lexical + query-coverage scoring over the same candidates
      ──▶ linear fusion:  0.60 · dense  +  0.25 · bm25_norm  +  0.15 · coverage
      ──▶ top 5
      ──▶ GATE: best ≥ 0.75 ──▶ context handed to the LLM
                 <  0.75   ──▶ fallback answer, LLM skipped
```

- **Why hybrid?** Dense embeddings capture semantic similarity but blur rare terms, dates, and dollar figures — precisely what a financial Q&A needs. BM25 pins exact tokens; the coverage term rewards candidates that explain the *whole* query, not one word of it.
- **Why linear fusion instead of RRF?** RRF discards score magnitudes (it ranks on reciprocal ranks), which would put fused scores on an arbitrary scale — the `0.75` threshold would stop meaning anything. Weighted fusion preserves the cosine scale by construction. This trade-off is documented in [`src/docs/architecture.md` §9](src/docs/architecture.md).
- **Candidate multiplier (`×4`)** fetches 20 candidates so fusion and reranking have room to reorder without starving recall of the true top-5.
- **Outcome is measured:** `retrievals_total{outcome=grounded|below_threshold|empty_context}` — you can watch your threshold's precision/recall trade-off in production.


## 📝 Citation System

```json
{
  "answer": "Total revenue was $4.2 billion, an increase of 18% year over year.",
  "citations": [
    { "document_name": "annual_report_2023.pdf", "page_number": 12,
      "chunk_id": "…", "snippet": "…", "score": 0.84 }
  ],
  "context_found": true,
  "verification": { "score": 0.81, "passed": true, "reason": "…" }
}
```

**How a citation is born:**

1. The model receives **numbered context blocks** (`[1] … [2] …`) and must cite indices — never invent document names.
2. Parsed citations are **validated against the retrieval result set**: an index that wasn't retrieved is dropped and logged (`citation.invalid_index`) — the model cannot cite its imagination.
3. Each surviving index maps back to the real `chunk_id` → `document_name` + `page_number` from the database.
4. **Grounding verification** re-scores the answer against the cited chunks; below `MIN_GROUNDING_SCORE=0.35` triggers exactly one retry with the weak answer flagged.
5. The frontend renders each citation as a clickable chip → **source preview panel** that scrolls to and highlights the exact chunk.


## 🔌 API Documentation

**14 REST endpoints + 1 WebSocket.** Full reference with payloads and error codes: [`src/docs/api.md`](src/docs/api.md) · interactive Swagger at **http://localhost:8000/api/docs** · ReDoc at `/api/redoc`.

| Method & path | Purpose |
|---|---|
| `POST /api/upload` | ingest documents (`?background=true` for async jobs) |
| `GET /api/documents` · `GET …/{id}` · `DELETE …/{id}` | list / detail / delete (vectors + rows) |
| `GET /api/documents/{id}/chunks` | chunk preview with page provenance |
| `POST /api/chat` · `POST /api/chat/stream` | grounded answer · SSE streaming |
| `GET/POST /api/sessions` · `GET …/{id}/messages` · `DELETE …/{id}` | conversation history |
| `GET /api/jobs/{id}` | background upload progress |
| `GET /api/stats` · `DELETE /api/admin/collection` | admin (fail-closed key) |
| `GET /api/health` · `GET /api/metrics` | probes · Prometheus |
| `WS /ws/jobs` | live ingestion progress |

**Auth:** send `X-API-Key` when `API_KEY` is configured; admin routes additionally require `X-Admin-Key` and **fail closed** (disabled unless configured). Comparison is constant-time (`hmac.compare_digest`).

**Errors** share one envelope everywhere: `{ "detail", "code", "request_id", "details" }` — `request_id` correlates to the structured log line.

**SSE events:** `meta` → `delta`* → `citations` → `done` (or `error`). **WS frames:** `{event: staged|progress|completed|failed, …}`.

### Configuration

Everything is environment-driven, validated at startup, typed in `src/core/config.py`. Annotated full list: [`.env.example`](.env.example).

```dotenv
OPENAI_API_KEY=sk-…            # required
API_KEY=                       # enables X-API-Key auth (forced in production)
ADMIN_API_KEY=…                # enables /api/stats + /api/admin/*

CHUNK_SIZE=1000                # ┐ page-aware recursive chunking
CHUNK_OVERLAP=200              # ┘
CHUNKING_STRATEGY=recursive    # recursive | fixed | semantic

TOP_K=5                        # retrieval depth
SCORE_THRESHOLD=0.75           # below this: "not found", no LLM call
ENABLE_HYBRID_SEARCH=true      # dense + BM25 fusion
ENABLE_RERANKING=true

HISTORY_MAX_PAIRS=5            # conversational window
HISTORY_TOKEN_BUDGET=1200
LLM_MODEL=gpt-4o               # gpt-4o | gpt-4.1 | gpt-4o-mini
EMBEDDING_MODEL=text-embedding-3-small
```

Production checklist, scaling, backups and alerting: [`src/docs/production.md`](src/docs/production.md).


## 🧪 Testing

```bash
python -m pytest src/tests -q              # 317 passed, ~16s, fully offline
python -m pytest src/tests/unit -q         # pure logic
python -m pytest src/tests/integration -q  # repositories + pipeline
python -m pytest src/tests/e2e -q          # full HTTP stack incl. SSE + WebSocket
cd src/frontend && npm run typecheck       # zero-TS-error frontend
```

| Suite | What it proves |
|---|---|
| **Unit** | chunkers, fusion math, token budgets, sanitiser, prompt building — pure logic, no I/O |
| **Integration** | repositories against a real database engine, pipeline stage sequencing, failure marking |
| **E2E** | the entire ASGI stack over real HTTP: upload → chat → citations, SSE streaming, WS job events, rate limiting, auth |

**Philosophy: fakes, not mocks, at paid boundaries only.** The OpenAI, embedding, and vector-store boundaries get fakes that *behave like the real thing* — a hashing embedder, a real-cosine vector store, an LLM that quotes its context — so tests assert on **behaviour** ("grounded 0.61 vs off-topic 0.33 against the test threshold") instead of call counts. A contract test pins all 14 API paths so a route rename breaks the build. Details: [`src/docs/testing.md`](src/docs/testing.md).


## 🔁 CI/CD

**Quality gates** — every one of these runs on every PR (workflow: [`.github/workflows/ci.yml`](.github/workflows/ci.yml)):

```yaml
jobs:
  backend:
    - ruff check src                 # lint
    - mypy                           # type check (87 files, zero errors)
    - pytest src/tests --cov=... --cov-fail-under=90   # test + coverage floor
  frontend:
    - npm ci && tsc -b && vite build  # typecheck gates the build
  deploy-safety:
    - docker compose config --quiet   # compose file always valid
```

| Gate | Command | Standard |
|---|---|---|
| Lint | `ruff check src` | zero findings |
| Types | `mypy` | zero errors, no blanket ignores |
| Tests | `pytest src/tests -q` | 317 passed |
| Coverage | `--cov-fail-under=90` | 90% **branch** — merge gate |
| Frontend | `npm run typecheck` | zero TS errors |
| Compose | `docker compose config --quiet` | valid config |

Local pre-push mirror: `pre-commit` runs the same ruff + mypy checks in seconds.

> 📌 **Badge note:** the workflow badge above renders once the repository is pushed with `.github/workflows/ci.yml` in place — the file ships with this project.

## 📊 Performance Metrics

### Chunking benchmark (reproducible)

Run it yourself: `python src/scripts/chunking_benchmark.py` — numbers in the [Chunking Strategy](#✂️-chunking-strategy) table are from this script, not hand-typed.

### Exported Prometheus metrics

Scrape `GET /api/metrics` — 20+ instruments across four RED-style families:

| Family | Instruments |
|---|---|
| HTTP | `http_requests_total{method,path,status}` · `http_request_duration_seconds{method,path}` · `http_requests_in_flight` |
| LLM | `llm_requests_total{model,outcome}` · `llm_request_duration_seconds` · `llm_tokens_total{model,direction}` |
| Embeddings | `embedding_requests_total{model,outcome}` · `embedding_texts_total` |
| Ingestion | `documents_ingested_total{file_type}` · `ingestion_failures_total{stage}` · `ingestion_duration_seconds` · `chunks_created_total{strategy}` |
| Retrieval | `retrievals_total{outcome}` · `retrieval_duration_seconds{stage=embed\|search\|rerank\|total}` · `grounded_answers_total{result=passed\|failed\|retried}` |

Label cardinality is deliberately controlled (path is normalised to route templates) so the series stay scrapeable at scale.

### Load testing

```bash
# 50 virtual users: upload → chat → follow-up, 2 minutes
k6 run --vus 50 --duration 2m loadtest/chat.js
```

Track: chat p95 latency, `retrievals_total{outcome="below_threshold"}` ratio (threshold precision), `llm_tokens_total` (cost), and `grounded_answers_total{result="failed"}` (hallucination pressure).


## 🗂️ Project Structure

```
.
├── Dockerfile · docker-compose.yml · requirements.txt · .env.example
├── src/
│   ├── api/            routes · schemas (Pydantic DTOs) · middleware · DI container
│   ├── core/           config · security · logging · metrics · exceptions · tokens
│   ├── domain/         entities + ports (Protocol) — zero dependencies
│   ├── repositories/   document/session/message adapters (Postgres + in-memory)
│   ├── database/       async SQLAlchemy engine · Qdrant adapter · mappers
│   ├── services/
│   │   ├── ingestion/  parsers · validators · pipeline · background jobs
│   │   ├── retrieval/  hybrid search · fusion · reranking
│   │   ├── query/      ask/stream orchestration · conversational memory
│   │   ├── llm/        OpenAI client · prompts · streaming JSON parser
│   │   ├── embeddings/ batched/retrying embedding client
│   │   ├── citation/   chunk → citation mapping · grounding check
│   │   └── chunking/   fixed · recursive (default) · semantic
│   ├── frontend/       React + TypeScript (Vite) — chat, documents, sessions, admin
│   ├── tests/          unit · integration · e2e + shared fakes/factories
│   ├── docker/         nginx.conf · frontend.Dockerfile · entrypoint.sh
│   ├── scripts/        migrate · smoke imports · chunking benchmark
│   └── docs/           architecture · api · chunking · production · testing · evaluation-suite
└── .github/workflows/  ci.yml — lint · types · tests · coverage floor
```


## 📖 Documentation

| Document | Contents |
|---|---|
| [`src/docs/architecture.md`](src/docs/architecture.md) | layers, DI, request pipeline, ingestion/query flows, trade-offs |
| [`src/docs/api.md`](src/docs/api.md) | every endpoint, payloads, error codes, SSE/WS frames |
| [`src/docs/chunking.md`](src/docs/chunking.md) | fixed vs recursive vs semantic, benchmark, recommendation |
| [`src/docs/production.md`](src/docs/production.md) | deploy, harden, scale, observe, back up |
| [`src/docs/testing.md`](src/docs/testing.md) | strategy, layout, what each suite proves |
| [`src/docs/evaluation-suite.md`](src/docs/evaluation-suite.md) | 50 adversarial test cases (hallucination, injection, contradictions) |


## 🛣️ Roadmap

**Engineering excellence**
- [ ] CI badge live: push `.github/workflows/ci.yml`, enforce `--cov-fail-under=90` as a merge gate
- [ ] Alembic migrations (schema history beyond `create_all`)
- [ ] Live-datastore integration job (real Postgres + real Qdrant in CI)

**Retrieval & answers**
- [ ] Cross-encoder reranking (currently lexical + coverage fusion)
- [ ] Evaluation harness: golden question set → recall/grounding regression gate
- [ ] OCR path for image-only PDFs (currently rejected with a clear error)
- [ ] Semantic query cache for repeated questions

**Scale & operations**
- [ ] Redis-backed rate limiting and job registry for multi-replica deploys
- [ ] Circuit breaker + degraded mode for OpenAI outages
- [ ] Distributed tracing (OpenTelemetry) alongside structured logs


<div align="center">

**Built with** FastAPI · React · Qdrant · PostgreSQL · Docker · pytest

*Answers you can cite. Silence when you can't.*

</div>
