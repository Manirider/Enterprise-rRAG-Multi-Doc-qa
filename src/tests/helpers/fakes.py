"""In-memory fakes for every infrastructure port.

Why fakes instead of mocks?
---------------------------
* Fakes are *behavioural*: ``FakeVectorStore`` really computes cosine
  similarity, so tests exercise the true retrieval/threshold logic instead of
  asserting on mock call counts.
* They are deterministic: ``hash_vector`` derives stable vectors from text, so
  "related text scores higher" holds across runs without network access.
* The whole e2e suite therefore runs offline in milliseconds while still
  covering the real FastAPI stack, real SQLAlchemy/SQLite, real chunking and
  real prompt assembly.
"""

from __future__ import annotations

import math
import re
import zlib
from collections.abc import AsyncIterator, Sequence
from typing import Any
from uuid import UUID

from domain.entities.chunk import TextChunk
from domain.entities.retrieval import ScoredChunk
from domain.interfaces.llm import LLMResult, LLMStreamEvent

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Stopwords would create spurious cosine overlap between unrelated texts under
# the hashing trick (real embedding models learn to discount them); dropping
# them keeps "related text scores higher" meaningful for threshold tests.
_STOPWORDS = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
        "from", "has", "have", "if", "in", "into", "is", "it", "its", "of",
        "on", "or", "that", "the", "their", "then", "there", "these", "they",
        "this", "to", "was", "we", "were", "what", "when", "where", "which",
        "who", "will", "with", "you", "your", "not", "no", "than", "so",
        "very", "can", "could", "should", "would", "do", "does", "did",
        "i", "he", "she", "his", "her", "him", "my", "your", "our", "their",
    ]
)

FALLBACK_ANSWER = "I could not find an answer in the provided documents."


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------
def hash_vector(text: str, dimension: int = 64) -> list[float]:
    """Deterministic bag-of-words hashing trick.

    Shared vocabulary => higher cosine similarity, which gives tests a
    meaningful (and stable) notion of "semantically related".
    """
    vector = [0.0] * dimension
    for token in _TOKEN_RE.findall(text.lower()):
        if token in _STOPWORDS:
            continue
        digest = zlib.crc32(token.encode("utf-8"))
        index = digest % dimension
        sign = 1.0 if (digest >> 16) & 1 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        vector[0] = 1.0
        return vector
    return [v / norm for v in vector]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class FakeEmbedder:
    """Embedder port: deterministic, offline, order-preserving."""

    def __init__(self, dimension: int = 64) -> None:
        self._dimension = dimension
        self.calls: list[list[str]] = []

    @property
    def model(self) -> str:
        return "fake-embedder"

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [hash_vector(t, self._dimension) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return hash_vector(text, self._dimension)

    async def healthcheck(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# Vector store
# ---------------------------------------------------------------------------
class FakeVectorStore:
    """Vector store port: real cosine search over an in-memory point set."""

    def __init__(self) -> None:
        self.points: dict[str, tuple[TextChunk, list[float]]] = {}
        self.reset_calls = 0
        # Operation counters (dedup/repair assertions use these).
        self.stats: dict[str, int] = {
            "upserted": 0,
            "deleted": 0,
            "searches": 0,
        }

    async def ensure_collection(self) -> None:
        return None

    async def upsert(
        self, chunks: Sequence[TextChunk], vectors: Sequence[Sequence[float]]
    ) -> int:
        for chunk, vector in zip(chunks, vectors, strict=False):
            self.points[chunk.id] = (chunk, list(vector))
        self.stats["upserted"] += len(chunks)
        return len(chunks)

    async def search(
        self,
        vector: Sequence[float],
        *,
        limit: int = 5,
        score_threshold: float | None = None,
        document_ids: Sequence[UUID] | None = None,
        filters: dict[str, str | int | bool] | None = None,
    ) -> Sequence[ScoredChunk]:
        allowed = {str(d) for d in document_ids} if document_ids else None
        results: list[ScoredChunk] = []
        for chunk, point_vector in self.points.values():
            if allowed is not None and str(chunk.document_id) not in allowed:
                continue
            score = cosine(vector, point_vector)
            if score_threshold is not None and score < score_threshold:
                continue
            results.append(ScoredChunk(chunk=chunk, score=score))
        results.sort(key=lambda item: item.score, reverse=True)
        self.stats["searches"] += 1
        return results[:limit]

    async def delete_document(self, document_id: UUID) -> int:
        doomed = [
            key
            for key, (chunk, _) in self.points.items()
            if str(chunk.document_id) == str(document_id)
        ]
        for key in doomed:
            del self.points[key]
        self.stats["deleted"] += 1
        return len(doomed)

    async def count_document(self, document_id: UUID) -> int:
        return sum(
            1
            for chunk, _ in self.points.values()
            if str(chunk.document_id) == str(document_id)
        )

    async def delete_all(self) -> None:
        self.points.clear()

    async def reset_collection(self) -> None:
        self.points.clear()
        self.reset_calls += 1

    async def count(self) -> int:
        return len(self.points)

    async def healthcheck(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------
_BLOCK_RE = re.compile(r"\[(\d+)\] Document: (.*?) \| Pages: (.*?) \|")
_QUESTION_RE = re.compile(r"## Question\n(.*?)\n\n## Instructions", re.DOTALL)


class FakeLLM:
    """LLM port that answers from the CONTEXT actually present in the prompt.

    Behaviour mirrors the production contract:
    * rewrites follow-up questions when asked,
    * answers only from context blocks (fallback when no block overlaps the
      question) - which lets e2e tests exercise both branches,
    * emits a properly formed ``{"answer", "citations"}`` JSON payload.
    """

    def __init__(
        self,
        *,
        canned_content: str | None = None,
        raise_error: bool = False,
        stream_chunk_size: int = 7,
    ) -> None:
        self.canned_content = canned_content
        self.raise_error = raise_error
        self.stream_chunk_size = stream_chunk_size
        self.calls: list[dict[str, Any]] = []

    @property
    def model(self) -> str:
        return "fake-llm"

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> LLMResult:
        from core.exceptions import LLMError

        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "temperature": temperature,
                "json_mode": json_mode,
                "metadata": dict(metadata or {}),
            }
        )
        if self.raise_error:
            raise LLMError("fake LLM failure")

        system = messages[0]["content"] if messages else ""
        if "rewrite follow-up questions" in system:
            # Mimic a real rewrite: merge the previous user turn's content
            # terms with the follow-up so retrieval gets a self-contained query.
            user_content = messages[-1]["content"]
            history_part, _, follow_up = user_content.partition("Follow-up question:\n")
            previous_user = ""
            for line in history_part.splitlines():
                if line.startswith("User: "):
                    previous_user = line[len("User: ") :]
            terms = [
                word
                for word in previous_user.split()
                if word.lower().strip(".,?!")
                not in {
                    "what", "was", "the", "a", "an", "in", "of", "for", "and",
                    "how", "about", "to", "is", "are", "it", "this", "that",
                }
            ]
            rewritten = " ".join([*terms, follow_up.strip()]).strip()
            return LLMResult(
                content=rewritten, model=self.model, prompt_tokens=12, completion_tokens=12
            )

        content = self.canned_content or self._auto_answer(list(messages))
        return LLMResult(
            content=content,
            model=self.model,
            prompt_tokens=200,
            completion_tokens=60,
            finish_reason="stop",
            latency_ms=1.0,
        )

    async def stream(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> AsyncIterator[LLMStreamEvent]:

        if self.raise_error:
            yield LLMStreamEvent(type="error", data="fake LLM stream failure")
            return

        result = await self.complete(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            metadata=metadata,
        )
        size = max(1, self.stream_chunk_size)
        for index in range(0, len(result.content), size):
            yield LLMStreamEvent(type="delta", data=result.content[index : index + size])
        yield LLMStreamEvent(type="done", data="", result=result)

    async def healthcheck(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None

    # ------------------------------------------------------------------
    @staticmethod
    def _auto_answer(messages: list[dict[str, str]]) -> str:
        """Answer by *quoting* the context (like a grounded RAG model would).

        Verification measures lexical overlap between answer and context, so
        the fake must produce answers whose content terms actually come from
        the retrieved blocks - the same contract a real model is held to.
        """
        payload = next(
            (m["content"] for m in messages if "## CONTEXT" in m["content"]), ""
        )
        question_match = _QUESTION_RE.search(payload)
        question = question_match.group(1).strip() if question_match else ""
        question_terms = set(_TOKEN_RE.findall(question.lower()))

        blocks = _BLOCK_RE.findall(payload)
        if not blocks:
            return _json(FALLBACK_ANSWER, [])

        # Score blocks by vocabulary overlap with the question.
        scored: list[tuple[float, int, str]] = []
        for index, _doc, _pages in blocks:
            start = payload.find(f"[{index}] Document:")
            if start < 0:
                continue
            next_marker = payload.find("\n\n[", start + 1)
            body = payload[start : next_marker if next_marker > 0 else len(payload)]
            terms = set(_TOKEN_RE.findall(body.lower()))
            overlap = len(question_terms & terms)
            if overlap:
                scored.append((overlap, int(index), body))

        if not scored:
            return _json(FALLBACK_ANSWER, [])

        scored.sort(reverse=True)
        # Quote the best-matching sentences from the top block(s).
        cited = sorted({index for _overlap, index, _body in scored})
        passages: list[str] = []
        for _overlap, _index, body in scored[:2]:
            # Drop the "[n] Document: ... | Pages: ..." header line - only the
            # chunk text itself counts for grounding.
            _, _, chunk_text = body.partition("\n")
            sentences = [
                s.strip()
                for s in re.split(r"(?<=[.!?])\s+", chunk_text.strip())
                if len(s.strip()) > 40
            ]
            if sentences:
                passages.append(sentences[0])
        answer = " ".join(passages) or "See the retrieved excerpts for details."
        return _json(answer, cited)


def _json(answer: str, citations: list[int]) -> str:
    import json

    return json.dumps({"answer": answer, "citations": citations})
