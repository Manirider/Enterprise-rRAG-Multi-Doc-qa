# Chunking strategies: fixed vs recursive vs semantic

Chunking is the highest-leverage decision in a RAG pipeline: it determines what
a single embedding is *about*, and therefore what retrieval can match. This
document compares the three strategies this platform implements, with numbers
from a reproducible benchmark, and explains why **recursive is the default**.

* Defaults: `CHUNK_SIZE=1000`, `CHUNK_OVERLAP=200`, `CHUNKING_STRATEGY=recursive`
* Reproduce the numbers: `python src/scripts/chunking_benchmark.py --pages 15`
* Switch at runtime: `CHUNKING_STRATEGY=fixed|recursive|semantic` in `.env`

---

## 1. The three strategies

### Fixed (`services/chunking/fixed.py`)
Character windows: `window = 1000`, `step = 800`. No language awareness —
a sentence, heading or table row is cut wherever the offset lands.

### Recursive (`services/chunking/recursive.py`) — default
Walks separators from most to least semantic
(`\n\n` → `\n` → `.!?:` → whitespace → characters) and only descends when a
segment is still too large. Paragraphs and sentences stay intact; overlap is
honoured exactly. O(n) with no external calls.

### Semantic (`services/chunking/semantic.py`)
Splits into sentences, embeds every sentence, and breaks where *adjacent
cosine similarity* drops below `SEMANTIC_BREAKPOINT_THRESHOLD` (0.72) — i.e.
where the topic changes. Oversized sections degrade to recursive splitting.

---

## 2. Benchmark

15 pages (~47k chars) of alternating financial/product sections, defaults
above, `FakeEmbedder` for the semantic pass (the mechanics are what's being
measured, not embedding quality):

| strategy  | chunks | mean len | clean end | overlap | ms/page |
|-----------|-------:|---------:|----------:|--------:|--------:|
| fixed     | 59     | 988      | **3%**    | 88%     | ~0.0    |
| recursive | 67     | 892      | **100%**  | 68%     | ~0.0    |
| semantic  | 96     | 702      | **99%**   | 77%     | 1.6     |

* **clean end** — chunks finishing on a sentence/paragraph boundary. A chunk
  cut mid-sentence embeds *two* topics into one vector, which both dilutes the
  match for the first topic and pollutes the second. This is the metric that
  most directly predicts retrieval precision.
* **overlap** — chunks sharing text with their predecessor (the mechanism that
  keeps a question straddling a boundary retrievable).
* **ms/page** — splitting cost only. In production semantic chunking *also*
  pays an embedding API call for **every sentence** of every document, which is
  an order of magnitude more expensive than the split itself.

Reproduce with `python src/scripts/chunking_benchmark.py --pages 15`.

---

## 3. Qualitative comparison

| Criterion | fixed | recursive | semantic |
|---|---|---|---|
| Sentence integrity | ✗ (3% clean) | ✓ | ✓ |
| Page provenance preserved | ✓ | ✓ | ✓ (offset-tracked sentences) |
| Cost per document | O(n), free | O(n), free | O(n) + **one embedding per sentence** |
| Determinism | deterministic | deterministic | depends on embedding model geometry |
| Threshold portability | n/a | n/a | ✗ — 0.72 does not transfer across models |
| Failure mode | silent quality loss | none | embedding outage → must degrade (we fall back to recursive) |
| Handles tables/headings badly | cuts anywhere | descends to character level only when forced | may over-split on noisy text |
| Chunk count for same text | fewest | moderate | most (96 vs 67) |

### Why not fixed?
3% clean boundaries means **~97 of every 100 chunks end mid-sentence**. On a
1000-char window that is roughly one broken sentence per chunk — and each
broken sentence is a citation the model will quote out of context. It is kept
as the control group (and for log/CSV-like input where semantics are noise).

### Why not semantic as default?
It produces excellent boundaries (99%) but:

1. **Cost**: embedding every sentence makes ingestion ~10–50× more expensive
   than recursive — on a 500-page corpus that is tens of thousands of extra
   embedding calls for chunking alone.
2. **Model coupling**: the breakpoint threshold is a property of *one*
   embedding model's geometry; upgrading `EMBEDDING_MODEL` silently changes
   chunk boundaries (and therefore every citation anchor).
3. **Fragility**: it cannot run without a healthy embedder, so ingestion
   inherits an external dependency at its most fragile point. Our
   implementation degrades to recursive on failure, which means the "semantic"
   guarantee is best-effort anyway.
4. **Marginal gain**: on clean, well-structured documents (headings,
   paragraphs — i.e. most PDFs/DOCXs) recursive already lands on real
   boundaries; the extra breakpoints mostly subdivide *within* a coherent
   section (96 vs 67 chunks), which raises embedding cost without improving
   precision.

### Why recursive wins
* 100% clean boundaries at zero marginal cost.
* Deterministic and model-independent — a citation anchor computed today
  reproduces exactly tomorrow.
* No new failure mode in the ingestion path.
* Overlap (200 chars) is applied at *semantic* boundaries, so the overlapping
  text is coherent rather than an arbitrary slice.

**Recommendation: keep `recursive` as the default.** Use `fixed` only for
machine-generated line-oriented text; use `semantic` when documents are
unstructured prose *and* ingestion volume is low enough that an extra
embedding pass per sentence is acceptable (set
`CHUNKING_STRATEGY=semantic` and re-validate `SEMANTIC_BREAKPOINT_THRESHOLD`
against your embedding model).

---

## 4. Page preservation (all strategies)

Citations are only useful if the page number is real, so every strategy shares
one invariant: chunks are built from `PageSegment` objects carrying physical
page numbers, and offsets are tracked through flattening. A chunk that starts
on page 12 and ends on page 13 reports `start_page=12, end_page=13,
page_number=12`.

* PDF: pages are numbered `1..N` from `reader.pages` order — never inferred
  from text.
* DOCX: a page number exists **only** for explicit `<w:br w:type="page"/>`
  breaks; documents without breaks report the page they were created on
  rather than a fabricated count.
* No strategy may invent a page: if provenance is unknown the chunk records
  the document start page, and the API exposes `start_page`/`end_page`
  alongside `page_number` so clients can render ranges honestly.

## 5. Tuning

| Knob | Default | Guidance |
|---|---|---|
| `CHUNK_SIZE` | 1000 | 800–1200 for `text-embedding-3-small`; larger chunks dilute the vector, smaller ones lose context needed for multi-sentence answers |
| `CHUNK_OVERLAP` | 200 | ~20% of chunk size; must exceed the length of a typical question crossing a boundary, but large overlap duplicates tokens (cost + near-duplicate results) |
| `CHUNKING_STRATEGY` | `recursive` | see above |
| `SEMANTIC_BREAKPOINT_THRESHOLD` | 0.72 | only for `semantic`; re-tune per embedding model |

After changing any of these, re-run `pytest src/tests -q` (page-provenance and
overlap invariants are asserted there) and re-upload documents — chunking is
applied at ingestion time, not at query time.
