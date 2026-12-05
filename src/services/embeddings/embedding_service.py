"""Batched, retrying, rate-limit-aware embedding client.

Engineering concerns handled here (so callers never think about them):

* **Batching** - texts are chunked into ``EMBEDDING_BATCH_SIZE`` slices; the
  API accepts up to 2048 inputs per call, and larger batches mean fewer
  round-trips (latency) at the same price.
* **Concurrency control** - a semaphore bounds in-flight requests, protecting
  both our p99 and the provider's rate limit when many uploads run at once.
* **Retries with exponential backoff + jitter** - retries *only* transient
  failures (429/5xx/timeouts/connection). A 400 (bad input) fails immediately
  because retrying it can never succeed.
* **Order preservation** - ``asyncio.gather`` over batches keeps output aligned
  with input order even when batches finish out of order.
* **Cost observability** - per-call token usage is logged and exposed via
  metrics, which is what makes embedding spend auditable.
* **Empty-input guard** - the OpenAI API rejects empty strings; whitespace is
  mapped to a single space so ingestion never dies on a blank paragraph.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Sequence

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)

from core.config import Settings
from core.exceptions import EmbeddingError
from core.logging import get_logger
from core.metrics import EMBEDDING_REQUESTS, EMBEDDING_TEXTS
from core.tokens import count_tokens

logger = get_logger(__name__)

_TRANSIENT_ERRORS = (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)


class OpenAIEmbedder:
    """Async OpenAI embeddings adapter implementing the ``Embedder`` port."""

    def __init__(self, settings: Settings, client: AsyncOpenAI | None = None) -> None:
        self._settings = settings
        self._client = client or AsyncOpenAI(
            # A placeholder key keeps client construction working in dev mode
            # (no key configured); real calls then fail with a clear 401 that
            # surfaces through /api/health and the logs. Production settings
            # validation forces a real key to be present.
            api_key=settings.OPENAI_API_KEY or "missing-openai-key",
            base_url=settings.OPENAI_BASE_URL or None,
            timeout=settings.REQUEST_TIMEOUT_SECONDS,
            max_retries=0,  # retry policy is owned by this class
        )
        self._semaphore = asyncio.Semaphore(settings.EMBEDDING_MAX_CONCURRENCY)
        self._model = settings.EMBEDDING_MODEL

    # --- port properties ---------------------------------------------------
    @property
    def model(self) -> str:
        return self._model

    @property
    def dimension(self) -> int:
        return self._settings.QDRANT_DIMENSION

    # --- public API --------------------------------------------------------
    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []

        normalized = [t if t.strip() else " " for t in texts]
        batch_size = self._settings.EMBEDDING_BATCH_SIZE
        batches = [
            normalized[i : i + batch_size] for i in range(0, len(normalized), batch_size)
        ]

        started = time.perf_counter()
        embedded = await asyncio.gather(*(self._embed_batch(batch) for batch in batches))
        vectors = [vector for batch in embedded for vector in batch]

        if len(vectors) != len(texts):  # pragma: no cover - contract guard
            raise EmbeddingError(
                "Embedding count mismatch",
                details={"expected": len(texts), "actual": len(vectors)},
            )

        logger.debug(
            "embeddings.completed",
            extra={
                "texts": len(texts),
                "batches": len(batches),
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_texts([text])
        return vectors[0]

    async def healthcheck(self) -> bool:
        try:
            await self._client.models.retrieve(self._model)
            return True
        except Exception:
            return False

    async def aclose(self) -> None:
        await self._client.close()

    # --- internals ---------------------------------------------------------
    async def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        attempts = self._settings.MAX_RETRIES + 1
        last_error: Exception | None = None

        async with self._semaphore:
            for attempt in range(attempts):
                started = time.perf_counter()
                try:
                    response = await self._client.embeddings.create(
                        model=self._model,
                        input=list(batch),
                    )
                    duration = time.perf_counter() - started
                    points = sorted(response.data, key=lambda item: item.index)
                    EMBEDDING_REQUESTS.labels(model=self._model, outcome="success").inc()
                    EMBEDDING_TEXTS.labels(model=self._model).inc(len(batch))
                    used = getattr(response.usage, "total_tokens", 0) or 0
                    logger.info(
                        "embeddings.batch",
                        extra={
                            "model": self._model,
                            "texts": len(batch),
                            "tokens": used,
                            "duration_ms": round(duration * 1000, 2),
                            "attempt": attempt + 1,
                        },
                    )
                    return [point.embedding for point in points]

                except _TRANSIENT_ERRORS as exc:
                    last_error = exc
                    EMBEDDING_REQUESTS.labels(model=self._model, outcome="retry").inc()
                    if attempt + 1 >= attempts:
                        break
                    delay = self._backoff(attempt, exc)
                    logger.warning(
                        "embeddings.retry",
                        extra={
                            "attempt": attempt + 1,
                            "max_attempts": attempts,
                            "delay_s": round(delay, 2),
                            "error": str(exc)[:200],
                        },
                    )
                    await asyncio.sleep(delay)

                except APIStatusError as exc:
                    EMBEDDING_REQUESTS.labels(model=self._model, outcome="failure").inc()
                    # 4xx (other than 429, handled above) is deterministic:
                    # retrying would only burn quota.
                    raise EmbeddingError(
                        f"Embedding request rejected: {exc.status_code}",
                        details={"status": exc.status_code},
                    ) from exc

                except Exception as exc:
                    EMBEDDING_REQUESTS.labels(model=self._model, outcome="failure").inc()
                    raise EmbeddingError(f"Embedding failed: {exc}") from exc

        EMBEDDING_REQUESTS.labels(model=self._model, outcome="failure").inc()
        raise EmbeddingError(
            f"Embedding failed after {attempts} attempts: {last_error}",
            details={"model": self._model, "texts": len(batch)},
        )

    def _backoff(self, attempt: int, exc: Exception) -> float:
        """Exponential backoff with jitter, honouring Retry-After when sent."""
        base = min(2.0**attempt * 0.5, 15.0)
        retry_after = _retry_after(exc)
        if retry_after is not None:
            return min(retry_after, 30.0)
        return base + random.uniform(0.0, 0.25 * base)


def _retry_after(exc: Exception) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if headers is None:
        return None
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def estimate_tokens(texts: Sequence[str], model: str) -> int:
    """Local token estimate (used by tests and cost previews)."""
    return sum(count_tokens(t, model) for t in texts)


# Friendly alias used by the DI container
EmbeddingService = OpenAIEmbedder
