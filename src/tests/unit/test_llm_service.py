"""OpenAI LLM adapter tests with a stubbed AsyncOpenAI client.

Covers the behaviours that matter in production: usage extraction, retry on
transient failures only, non-retry on 4xx, streaming events, and the
``stream_options`` gateway fallback.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIStatusError, InternalServerError, RateLimitError

from core.config import Settings
from core.exceptions import LLMError
from services.llm.llm_service import OpenAILLMClient

pytestmark = pytest.mark.unit


def _settings(**overrides: Any) -> Settings:
    payload = {
        "ENVIRONMENT": "test",
        "OPENAI_API_KEY": "test-key",
        "QDRANT_URL": "http://qdrant.invalid:6333",
        "MAX_RETRIES": 1,
        "LLM_MAX_TOKENS": 256,
    }
    payload.update(overrides)
    return Settings(**payload)


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _rate_limit(retry_after: str | None = None) -> RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    response = httpx.Response(429, request=_request(), headers=headers)
    return RateLimitError("rate limited", response=response, body=None)


def _server_error() -> InternalServerError:
    response = httpx.Response(500, request=_request())
    return InternalServerError("boom", response=response, body=None)


def _bad_request(message: str = "bad request") -> APIStatusError:
    response = httpx.Response(400, request=_request())
    return APIStatusError(message, response=response, body=None)


def _completion(
    content: str = '{"answer": "hi", "citations": []}',
    *,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    finish_reason: str | None = "stop",
    choices: list[Any] | None = None,
) -> SimpleNamespace:
    if choices is None:
        choices = [
            SimpleNamespace(
                message=SimpleNamespace(content=content), finish_reason=finish_reason
            )
        ]
    return SimpleNamespace(
        choices=choices,
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
        ),
    )


class FakeCompletions:
    """Scripted ``chat.completions.create`` - each call pops the next item."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self._script:
            raise AssertionError("FakeCompletions script exhausted")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(kwargs)
        return item


class FakeAsyncOpenAI:
    def __init__(self, script: list[Any]) -> None:
        self.completions = FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)
        self.models = SimpleNamespace(retrieve=self._retrieve)
        self.closed = False

    async def _retrieve(self, model: str) -> SimpleNamespace:
        return SimpleNamespace(id=model)

    async def close(self) -> None:
        self.closed = True


def _client(
    script: list[Any], **settings_overrides: Any
) -> tuple[OpenAILLMClient, FakeAsyncOpenAI]:
    fake = FakeAsyncOpenAI(script)
    client = OpenAILLMClient(_settings(**settings_overrides), client=fake)  # type: ignore[arg-type]
    return client, fake


MESSAGES = [{"role": "user", "content": "hello"}]


class TestComplete:
    async def test_success_returns_result_with_usage(self) -> None:
        client, _fake = _client([_completion()])
        result = await client.complete(MESSAGES, json_mode=True)
        assert result.content.startswith("{")
        assert result.prompt_tokens == 10
        assert result.completion_tokens == 5
        assert result.model == client.model

    async def test_json_mode_sets_response_format(self) -> None:
        client, fake = _client([_completion()])
        await client.complete(MESSAGES, json_mode=True)
        assert fake.completions.calls[0]["response_format"] == {"type": "json_object"}

    async def test_temperature_and_max_tokens_defaults(self) -> None:
        client, fake = _client([_completion()])
        await client.complete(MESSAGES)
        call = fake.completions.calls[0]
        assert call["temperature"] == 0.0  # LLM_TEMPERATURE default
        assert call["max_tokens"] == 256
        assert "response_format" not in call

    async def test_transient_error_retries_then_succeeds(self) -> None:
        client, fake = _client([_rate_limit(), _completion("second try")])
        result = await client.complete(MESSAGES)
        assert result.content == "second try"
        assert len(fake.completions.calls) == 2

    async def test_retries_exhausted_raises_llm_error(self) -> None:
        client, _fake = _client([_rate_limit(), _rate_limit(), _rate_limit()])
        with pytest.raises(LLMError) as exc:
            await client.complete(MESSAGES)
        assert "attempts" in str(exc.value)

    async def test_4xx_fails_immediately_without_retry(self) -> None:
        client, fake = _client([_bad_request()])
        with pytest.raises(LLMError) as exc:
            await client.complete(MESSAGES)
        assert exc.value.details and exc.value.details["status"] == 400
        assert len(fake.completions.calls) == 1  # no retry on deterministic errors

    async def test_server_error_is_retried(self) -> None:
        client, fake = _client([_server_error(), _completion("recovered")])
        result = await client.complete(MESSAGES)
        assert result.content == "recovered"
        assert len(fake.completions.calls) == 2

    async def test_no_choices_raises(self) -> None:
        client, _fake = _client([_completion(choices=[])])
        with pytest.raises(LLMError):
            await client.complete(MESSAGES)

    async def test_unexpected_exception_wrapped(self) -> None:
        client, _fake = _client([RuntimeError("socket closed")])
        with pytest.raises(LLMError):
            await client.complete(MESSAGES)

    async def test_missing_usage_defaults_to_zero(self) -> None:
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="x"), finish_reason="stop"
                )
            ],
            usage=None,
        )
        client, _fake = _client([response])
        result = await client.complete(MESSAGES)
        assert result.prompt_tokens == 0
        assert result.completion_tokens == 0


class _StreamChunk(SimpleNamespace):
    pass


def _delta_chunks(text: str, *, size: int = 4, include_usage: bool = True) -> list[Any]:
    chunks: list[Any] = []
    for index in range(0, len(text), size):
        chunks.append(
            _StreamChunk(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=text[index : index + size]),
                        finish_reason=None,
                    )
                ],
                usage=None,
            )
        )
    chunks.append(
        _StreamChunk(
            choices=[
                SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason="stop")
            ],
            usage=None,
        )
    )
    if include_usage:
        chunks.append(
            _StreamChunk(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
            )
        )
    return chunks


class _AsyncIter:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def __aiter__(self) -> _AsyncIter:
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


class TestStream:
    async def test_yields_deltas_then_done(self) -> None:
        chunks = _delta_chunks("hello streamed world")
        client, _fake = _client([_AsyncIter(chunks)])
        events = [event async for event in client.stream(MESSAGES)]
        kinds = [e.type for e in events]
        assert kinds[0] == "delta"
        assert kinds[-1] == "done"
        assert "".join(e.data for e in events if e.type == "delta") == "hello streamed world"
        done = events[-1]
        assert done.result is not None
        assert done.result.content == "hello streamed world"
        assert done.result.prompt_tokens == 11
        assert done.result.completion_tokens == 7

    async def test_stream_options_requested(self) -> None:
        client, fake = _client([_AsyncIter(_delta_chunks("x"))])
        await _drain(client.stream(MESSAGES))
        assert fake.completions.calls[0]["stream_options"] == {"include_usage": True}

    async def test_gateway_rejecting_stream_options_falls_back(self) -> None:
        # First call: 400 complaining about stream_options; second: works but
        # reports no usage -> usage must be estimated, not zero.
        script: list[Any] = [
            _bad_request("unknown parameter: stream_options"),
            _AsyncIter(_delta_chunks("answer text", include_usage=False)),
        ]
        client, fake = _client(script)
        events = [event async for event in client.stream(MESSAGES)]
        assert "stream_options" not in fake.completions.calls[1]
        done = events[-1]
        assert done.type == "done"
        assert done.result.prompt_tokens > 0  # estimated locally
        assert done.result.completion_tokens > 0

    async def test_transient_error_yields_error_event(self) -> None:
        client, _fake = _client([_rate_limit()])
        events = [event async for event in client.stream(MESSAGES)]
        assert events[0].type == "error"
        assert "Streaming failed" in events[0].data

    async def test_unexpected_error_yields_error_event(self) -> None:
        client, _fake = _client([RuntimeError("reset by peer")])
        events = [event async for event in client.stream(MESSAGES)]
        assert events[0].type == "error"

    async def test_non_400_status_error_yields_error(self) -> None:
        client, _fake = _client([_server_error()])
        events = [event async for event in client.stream(MESSAGES)]
        assert events[0].type == "error"


async def _drain(iterator: Any) -> list[Any]:
    return [event async for event in iterator]


class TestHealthAndClose:
    async def test_healthcheck_true(self) -> None:
        client, _fake = _client([])
        assert await client.healthcheck() is True

    async def test_healthcheck_false_on_error(self) -> None:
        fake = FakeAsyncOpenAI([])

        async def _boom(model: str) -> Any:
            raise RuntimeError("offline")

        fake.models.retrieve = _boom  # type: ignore[method-assign]
        client = OpenAILLMClient(_settings(), client=fake)  # type: ignore[arg-type]
        assert await client.healthcheck() is False

    async def test_aclose_closes_client(self) -> None:
        client, fake = _client([])
        await client.aclose()
        assert fake.closed is True
