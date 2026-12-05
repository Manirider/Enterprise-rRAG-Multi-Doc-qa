"""LLM client: non-streaming completions, SSE-friendly streaming, retries.

Decisions
---------
* **Temperature is pinned to 0 by default** (config ``LLM_TEMPERATURE``): a RAG
  answer must be a deterministic function of (context, question, history).
* **JSON mode** (``response_format={"type":"json_object"}``) is used for the
  answer path so the model cannot wander outside the {answer, citations}
  contract - the single most effective structural guard against hallucinated
  citations.
* **Retries only on transient failures** (429/5xx/timeout/connection). A 400
  means our prompt is wrong; retrying it would just burn quota.
* **Streaming** yields typed events (``delta`` -> ``done``/``error``) and asks
  the API for usage via ``stream_options.include_usage`` (with an automatic
  fallback for gateways that reject the option), so token accounting stays
  accurate even for streamed answers.
* Every call is metered: request counter, latency histogram, token counters.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)

from core.config import Settings
from core.exceptions import LLMError
from core.logging import get_logger
from core.metrics import LLM_LATENCY, LLM_REQUESTS, LLM_TOKENS
from domain.interfaces.llm import LLMResult, LLMStreamEvent

logger = get_logger(__name__)

_TRANSIENT_ERRORS = (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)


class OpenAILLMClient:
    """Async OpenAI chat-completions adapter implementing the ``LLMClient`` port."""

    def __init__(self, settings: Settings, client: AsyncOpenAI | None = None) -> None:
        self._settings = settings
        self._client = client or AsyncOpenAI(
            # See OpenAIEmbedder: placeholder keeps construction working in
            # keyless dev mode; production requires a real key (validated).
            api_key=settings.OPENAI_API_KEY or "missing-openai-key",
            base_url=settings.OPENAI_BASE_URL or None,
            timeout=settings.REQUEST_TIMEOUT_SECONDS,
            max_retries=0,  # our retry policy
        )
        self._model = settings.LLM_MODEL

    @property
    def model(self) -> str:
        return self._model

    # --- non-streaming -----------------------------------------------------
    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> LLMResult:
        kwargs = self._build_kwargs(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            stream=False,
        )
        attempts = self._settings.MAX_RETRIES + 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            started = time.perf_counter()
            try:
                response = await self._client.chat.completions.create(**kwargs)
                latency_ms = (time.perf_counter() - started) * 1000
                choice = response.choices[0] if response.choices else None
                if choice is None:
                    raise LLMError("LLM returned no choices")

                usage = response.usage
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)

                LLM_REQUESTS.labels(model=self._model, outcome="success").inc()
                LLM_LATENCY.labels(model=self._model).observe(latency_ms / 1000.0)
                if prompt_tokens:
                    LLM_TOKENS.labels(model=self._model, direction="prompt").inc(prompt_tokens)
                if completion_tokens:
                    LLM_TOKENS.labels(model=self._model, direction="completion").inc(
                        completion_tokens
                    )

                result = LLMResult(
                    content=(choice.message.content or "").strip(),
                    model=self._model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    finish_reason=choice.finish_reason,
                    latency_ms=latency_ms,
                )
                logger.info(
                    "llm.completed",
                    extra={
                        "model": self._model,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "finish_reason": choice.finish_reason,
                        "latency_ms": round(latency_ms, 2),
                        "json_mode": json_mode,
                        **(metadata or {}),
                    },
                )
                return result

            except _TRANSIENT_ERRORS as exc:
                last_error = exc
                LLM_REQUESTS.labels(model=self._model, outcome="retry").inc()
                if attempt + 1 >= attempts:
                    break
                delay = self._backoff(attempt, exc)
                logger.warning(
                    "llm.retry",
                    extra={
                        "attempt": attempt + 1,
                        "max_attempts": attempts,
                        "delay_s": round(delay, 2),
                        "error": str(exc)[:200],
                    },
                )
                await asyncio.sleep(delay)

            except APIStatusError as exc:
                LLM_REQUESTS.labels(model=self._model, outcome="failure").inc()
                raise LLMError(
                    f"LLM request rejected: {exc.status_code}",
                    details={"status": exc.status_code},
                ) from exc

            except LLMError:
                raise

            except Exception as exc:
                LLM_REQUESTS.labels(model=self._model, outcome="failure").inc()
                raise LLMError(f"LLM call failed: {exc}") from exc

        LLM_REQUESTS.labels(model=self._model, outcome="failure").inc()
        raise LLMError(
            f"LLM failed after {attempts} attempts: {last_error}",
            details={"model": self._model},
        )

    # --- streaming ---------------------------------------------------------
    async def stream(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        metadata: dict[str, str] | None = None,
    ) -> AsyncIterator[LLMStreamEvent]:
        """Yield ``delta`` events followed by a terminal ``done``/``error``."""
        kwargs = self._build_kwargs(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            stream=True,
        )
        kwargs["stream_options"] = {"include_usage": True}

        started = time.perf_counter()
        pieces: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0
        finish_reason: str | None = None
        usage_from_stream_options = True

        try:
            try:
                stream = await self._client.chat.completions.create(**kwargs)
            except APIStatusError as exc:
                # Some OpenAI-compatible gateways reject stream_options.
                if exc.status_code == 400 and "stream_options" in str(exc).lower():
                    usage_from_stream_options = False
                    kwargs.pop("stream_options", None)
                    stream = await self._client.chat.completions.create(**kwargs)
                else:
                    raise

            async for chunk in stream:
                if getattr(chunk, "usage", None) is not None:
                    prompt_tokens = int(chunk.usage.prompt_tokens or 0)
                    completion_tokens = int(chunk.usage.completion_tokens or 0)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
                delta = choice.delta.content
                if delta:
                    pieces.append(delta)
                    yield LLMStreamEvent(type="delta", data=delta)

        except _TRANSIENT_ERRORS as exc:
            logger.warning("llm.stream_transient_error", extra={"error": str(exc)[:200]})
            yield LLMStreamEvent(type="error", data=f"Streaming failed: {exc}")
            return
        except Exception as exc:
            LLM_REQUESTS.labels(model=self._model, outcome="failure").inc()
            logger.error("llm.stream_failed", extra={"error": str(exc)[:300]})
            yield LLMStreamEvent(type="error", data="Streaming failed")
            return

        latency_ms = (time.perf_counter() - started) * 1000
        content = "".join(pieces)
        if not usage_from_stream_options and not prompt_tokens:
            # Gateway did not report usage: keep numbers honest with an estimate.
            from core.tokens import count_tokens

            prompt_tokens = sum(count_tokens(m["content"], self._model) for m in messages)
            completion_tokens = count_tokens(content, self._model)

        LLM_REQUESTS.labels(model=self._model, outcome="success").inc()
        LLM_LATENCY.labels(model=self._model).observe(latency_ms / 1000.0)
        if prompt_tokens:
            LLM_TOKENS.labels(model=self._model, direction="prompt").inc(prompt_tokens)
        if completion_tokens:
            LLM_TOKENS.labels(model=self._model, direction="completion").inc(completion_tokens)

        logger.info(
            "llm.stream_completed",
            extra={
                "model": self._model,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": round(latency_ms, 2),
                **(metadata or {}),
            },
        )
        yield LLMStreamEvent(
            type="done",
            data="",
            result=LLMResult(
                content=content,
                model=self._model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                finish_reason=finish_reason,
                latency_ms=latency_ms,
            ),
        )

    async def healthcheck(self) -> bool:
        try:
            await self._client.models.retrieve(self._model)
            return True
        except Exception:
            return False

    async def aclose(self) -> None:
        await self._client.close()

    # --- helpers -----------------------------------------------------------
    def _build_kwargs(
        self,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float | None,
        max_tokens: int | None,
        json_mode: bool,
        stream: bool,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": list(messages),
            "temperature": self._settings.LLM_TEMPERATURE if temperature is None else temperature,
            "max_tokens": max_tokens or self._settings.LLM_MAX_TOKENS,
            "stream": stream,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return kwargs

    def _backoff(self, attempt: int, exc: Exception) -> float:
        headers = getattr(getattr(exc, "response", None), "headers", None)
        if headers is not None:
            value = headers.get("retry-after")
            if value is not None:
                try:
                    return min(float(value), 30.0)
                except (TypeError, ValueError):
                    pass
        base = min(2.0**attempt * 0.5, 15.0)
        return base + random.uniform(0.0, 0.25 * base)
