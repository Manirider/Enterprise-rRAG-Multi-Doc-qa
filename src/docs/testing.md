# Testing

317 tests · 90% branch coverage · unit + integration + e2e, all runnable
offline (no OpenAI key, no Docker).

---

## Running

```bash
# everything (~16s)
.venv/Scripts/python.exe -m pytest src/tests -q          # Windows
python -m pytest src/tests -q                            # POSIX

# by layer
python -m pytest src/tests/unit -q                       # fast, no I/O
python -m pytest src/tests/integration -q                # real SQLite/ORM, parsers
python -m pytest src/tests/e2e -q                        # full ASGI HTTP stack

# with coverage (the command CI runs)
python -m pytest src/tests -q \
  --cov=api --cov=core --cov=services --cov=repositories \
  --cov=database --cov=domain --cov-report=term
```

Markers (`pyproject.toml`): `unit`, `integration`, `e2e`, `slow`.
`asyncio_mode = "auto"` — async tests need no decorator.

---

## Layout

```
src/tests/
├── conftest.py            make_settings / container / client fixtures
├── helpers/
│   ├── fakes.py           FakeEmbedder, FakeVectorStore, FakeLLM
│   └── factories.py       build_pdf() / build_docx() - real binary documents
├── unit/          13 modules: chunking, security, tokens, metrics, logging,
│                  rerank, memory, citations, stream parser, LLM/embedding
│                  adapters, job manager, validators
├── integration/          repositories (SQLite), vector store, ingestion pipeline
└── e2e/                  document→chat journey, API surface, SSE, WebSocket
```

## Design rules

1. **Fakes, not mocks, at paid boundaries.** `FakeEmbedder` produces
   deterministic 64-dim stopword-filtered hashing vectors;
   `FakeVectorStore` computes *real* cosine similarity; `FakeLLM` answers by
   quoting the CONTEXT it was given. Because they behave like the real
   services, tests assert on **behaviour** — e.g. that a grounded question
   scores 0.61 and an off-topic one 0.33 against a 0.35 test threshold — rather
   than on "was method X called". Verification logic therefore runs for real.
2. **Real documents.** `factories.build_pdf()` emits a spec-compliant PDF 1.4
   (objects, xref table with exact byte offsets) that pypdf actually parses;
   `build_docx()` uses python-docx with optional explicit page breaks. Tests
   never feed parsers canned strings.
3. **The full HTTP stack runs for real** in e2e: `create_app()` + `TestClient`
   + SQLite in memory + the same middleware/exception handlers production
   uses. Only the three external boundaries are faked (via
   `Container.replace(...)`).
4. **Test settings differ deliberately**: `SCORE_THRESHOLD=0.35` because the
   fake embedder's cosine scale differs from OpenAI's; production default 0.75
   is pinned by unit tests of the gate itself.

## What is covered where

| Concern | Test |
|---|---|
| 1000/200 chunking, overlap, page provenance | `unit/test_chunking.py` |
| Prompt-injection neutralisation, upload validation | `unit/test_security.py` |
| Threshold gate (no LLM call when nothing found) | `e2e/test_document_qa_flow.py` |
| Citations map to real chunks/pages | `unit/test_citation.py`, `e2e/…` |
| History window + pronoun rewrite | `unit/test_memory.py` |
| SSE `meta`/`delta`/`citations`/`done` framing | `e2e/test_document_qa_flow.py` |
| Retry policy (transient only), streaming fallbacks | `unit/test_llm_service.py` |
| Batching, order preservation, empty-input guard | `unit/test_embedding_service.py` |
| Idempotent point ids, filter construction | `integration/test_vector_store.py` |
| Transactions, atomic `replace_chunks`, dedup queries | `integration/test_repositories.py` |
| Dedup, stage-tagged failures, status transitions | `integration/test_pipeline.py` |
| Job lifecycle, bounded concurrency, event bus | `unit/test_jobs.py` |
| Auth, rate limiting, admin fail-closed, jobs | `e2e/test_api_surface.py` |
| WebSocket auth + progress push + unsubscribe | `e2e/test_ws.py` |

## Adding a test

```python
# src/tests/unit/test_something.py
import pytest
pytestmark = pytest.mark.unit

class TestBehaviour:
    def test_it_does_the_thing(self) -> None:
        assert ...
```

* Pick the **lowest layer that can fail** — a formatting bug does not need an
  e2e test.
* Prefer asserting observable outcomes (`response.json()["code"]`) over
  internal calls.
* If you need a new external-boundary fake, add it to `helpers/fakes.py` so
  every suite shares one implementation.

## Known gaps

* Postgres-specific SQL (asyncpg dialect, `ON CONFLICT` nuances) is exercised
  through SQLite; run the integration suite against a real Postgres in CI for
  dialect coverage: `DATABASE_URL=postgresql+asyncpg://… pytest src/tests/integration`.
* Qdrant wire behaviour is covered with a stubbed client (the server is not
  run in tests) — `docker compose up qdrant` plus a smoke upload covers that.
* The frontend has its own checks: `cd src/frontend && npm run typecheck && npm run build`.
