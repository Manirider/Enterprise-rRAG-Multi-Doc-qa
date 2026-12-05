"""Embedding adapter tests with a stubbed AsyncOpenAI client.

Focus: batching/order preservation, empty-input guard, retry policy
(transient only), and usage accounting.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIStatusError, RateLimitError

from core.config import Settings
from core.exceptions import EmbeddingError
from services.embeddings.embedding_service import OpenAIEmbedder, estimate_tokens

pytestmark = pytest.mark.unit


def _settings(**overrides: Any) -> Settings:
    payload = {
        "ENVIRONMENT": "test",
        "OPENAI_API_KEY": "test-key",
        "QDRANT_URL": "http://qdrant.invalid:6333",
        "MAX_RETRIES": 1,
        "EMBEDDING_BATCH_SIZE": 2,
        "EMBEDDING_MAX_CONCURRENCY": 2,
    }
    payload.update(overrides)
    return Settings(**payload)


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.openai.com/v1/embeddings")


def _rate_limit() -> RateLimitError:
    response = httpx.Response(429, request=_request())
    return RateLimitError("slow down", response=response, body=None)


def _bad_request() -> APIStatusError:
    response = httpx.Response(400, request=_request())
    return APIStatusError("bad input", response=response, body=None)


def _response(texts: list[str], *, shuffled: bool = False) -> SimpleNamespace:
    """Build an embeddings response; ``shuffled`` simulates out-of-order data."""
    data = [
        SimpleNamespace(index=i, embedding=[float(i), float(len(t))])
        for i, t in enumerate(texts)
    ]
    if shuffled:
        data.reverse()
    return SimpleNamespace(
        data=data,
        usage=SimpleNamespace(total_tokens=sum(len(t) for t in texts)),
    )


class FakeEmbeddings:
    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self._script:
            # Default behaviour: echo a response for whatever was asked.
            return _response(list(kwargs["input"]))
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(kwargs)
        return item


class FakeAsyncOpenAI:
    def __init__(self, script: list[Any] | None = None) -> None:
        self.embeddings = FakeEmbeddings(script or [])
        self.models = SimpleNamespace(retrieve=self._retrieve)
        self.closed = False

    async def _retrieve(self, model: str) -> SimpleNamespace:
        return SimpleNamespace(id=model)

    async def close(self) -> None:
        self.closed = True


def _embedder(
    script: list[Any] | None = None, **overrides: Any
) -> tuple[OpenAIEmbedder, FakeAsyncOpenAI]:
    fake = FakeAsyncOpenAI(script)
    embedder = OpenAIEmbedder(_settings(**overrides), client=fake)  # type: ignore[arg-type]
    return embedder, fake


class TestEmbedTexts:
    async def test_empty_input_short_circuits(self) -> None:
        embedder, fake = _embedder()
        assert await embedder.embed_texts([]) == []
        assert fake.embeddings.calls == []

    async def test_single_batch(self) -> None:
        embedder, fake = _embedder()
        vectors = await embedder.embed_texts(["alpha", "beta"])
        assert len(vectors) == 2
        assert len(fake.embeddings.calls) == 1

    async def test_batching_splits_by_configured_size(self) -> None:
        embedder, fake = _embedder()
        vectors = await embedder.embed_texts(["a", "b", "c", "d", "e"])
        assert len(vectors) == 5
        # batch size 2 -> 3 calls (2 + 2 + 1)
        assert len(fake.embeddings.calls) == 3
        assert fake.embeddings.calls[0]["input"] == ["a", "b"]
        assert fake.embeddings.calls[2]["input"] == ["e"]

    async def test_order_preserved_across_batches(self) -> None:
        # Each batch's payload carries len(text); reassembling the flattened
        # vector list must match the input order batch by batch.
        embedder, _fake = _embedder()
        texts = ["aa", "b", "ccc", "d"]
        vectors = await embedder.embed_texts(texts)
        assert [v[1] for v in vectors] == [2.0, 1.0, 3.0, 1.0]

    async def test_whitespace_input_normalized_to_space(self) -> None:
        embedder, fake = _embedder()
        await embedder.embed_texts(["   "])
        assert fake.embeddings.calls[0]["input"] == [" "]

    async def test_model_passed_to_api(self) -> None:
        embedder, fake = _embedder()
        await embedder.embed_texts(["x"])
        assert fake.embeddings.calls[0]["model"] == embedder.model

    async def test_out_of_order_response_data_is_sorted_by_index(self) -> None:
        embedder, _fake = _embedder([_response(["a", "b"], shuffled=True)])
        vectors = await embedder.embed_texts(["a", "b"])
        # index 0 must come back first even if the API reversed the list
        assert vectors[0][0] == 0.0
        assert vectors[1][0] == 1.0

    async def test_transient_error_retries(self) -> None:
        embedder, fake = _embedder([_rate_limit()])
        vectors = await embedder.embed_texts(["a"])
        assert len(vectors) == 1
        assert len(fake.embeddings.calls) == 2

    async def test_retries_exhausted_raises(self) -> None:
        embedder, _fake = _embedder([_rate_limit(), _rate_limit(), _rate_limit()])
        with pytest.raises(EmbeddingError):
            await embedder.embed_texts(["a"])

    async def test_4xx_fails_without_retry(self) -> None:
        embedder, fake = _embedder([_bad_request()])
        with pytest.raises(EmbeddingError):
            await embedder.embed_texts(["a"])
        assert len(fake.embeddings.calls) == 1

    async def test_unexpected_error_wrapped(self) -> None:
        embedder, _fake = _embedder([RuntimeError("dns failure")])
        with pytest.raises(EmbeddingError):
            await embedder.embed_texts(["a"])


class TestEmbedQuery:
    async def test_returns_single_vector(self) -> None:
        embedder, _fake = _embedder()
        vector = await embedder.embed_query("find me")
        assert isinstance(vector, list)
        assert vector  # non-empty

    async def test_uses_single_element_batch(self) -> None:
        embedder, fake = _embedder()
        await embedder.embed_query("q")
        assert len(fake.embeddings.calls) == 1
        assert fake.embeddings.calls[0]["input"] == ["q"]


class TestPropertiesAndHealth:
    def test_model_and_dimension(self) -> None:
        embedder, _fake = _embedder(QDRANT_DIMENSION=768)
        assert embedder.model  # non-empty
        assert embedder.dimension == 768

    async def test_healthcheck(self) -> None:
        embedder, _fake = _embedder()
        assert await embedder.healthcheck() is True

    async def test_healthcheck_false_when_offline(self) -> None:
        fake = FakeAsyncOpenAI()

        async def _boom(model: str) -> Any:
            raise RuntimeError("offline")

        fake.models.retrieve = _boom  # type: ignore[method-assign]
        embedder = OpenAIEmbedder(_settings(), client=fake)  # type: ignore[arg-type]
        assert await embedder.healthcheck() is False

    async def test_aclose(self) -> None:
        embedder, fake = _embedder()
        await embedder.aclose()
        assert fake.closed is True


def test_estimate_tokens() -> None:
    total = estimate_tokens(["hello world", "more text here"], "gpt-4o")
    assert total > 0
