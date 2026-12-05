"""QueryService - orchestrates one conversational question end to end.

Sequence (sync and streaming share the first half):

    sanitize input
      -> resolve/create session            (multi-session support)
      -> load last N turns, token-budgeted  (conversational memory)
      -> rewrite follow-up pronouns        (context continuity)
      -> embed + retrieve + re-rank         (semantic retrieval)
      -> threshold gate
            |-- below threshold -> FALLBACK ANSWER, no LLM call
            '-- grounded        -> prompt build -> LLM (temp 0, JSON mode)
                                     -> parse + validate citations
                                     -> grounding verification (+1 retry)
                                     -> persist message + citations
                                     -> ChatResult

Anti-hallucination layers touched here: input sanitization, threshold gate,
structured output, citation validation, grounding verification, temperature 0,
and the "answer only from context" system prompt.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from core.config import Settings
from core.exceptions import LLMFormatError, NotFoundError, ValidationError
from core.logging import get_logger
from core.metrics import GROUNDED_ANSWERS
from core.security import sanitize_user_input
from core.tokens import TokenCounter
from domain.entities.citation import Citation
from domain.entities.message import Message, MessageRole
from domain.entities.session import Session
from domain.interfaces.llm import LLMClient, LLMResult
from domain.interfaces.repositories import (
    MessageRepository,
    SessionRepository,
)
from services.citation.citation_service import (
    CitationService,
    ContextBlock,
    VerificationResult,
)
from services.llm.prompts import FALLBACK_ANSWER, build_chat_messages
from services.llm.stream_parser import JsonAnswerStreamParser
from services.query.memory import build_history, resolve_query
from services.retrieval.retriever import RetrievalResult, Retriever

logger = get_logger(__name__)


@dataclass(slots=True)
class ChatResult:
    """Response DTO for ``POST /api/chat``."""

    session_id: UUID
    answer: str
    citations: list[Citation]
    context_found: bool
    verification: VerificationResult
    usage: dict[str, int]
    latency_ms: float
    resolved_query: str | None = None
    retrieval: RetrievalResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": str(self.session_id),
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "context_found": self.context_found,
            "verification": {
                "score": self.verification.score,
                "passed": self.verification.passed,
                "reason": self.verification.reason,
            },
            "usage": self.usage,
            "latency_ms": round(self.latency_ms, 2),
        }


@dataclass(slots=True)
class _Prepared:
    """Everything computed before the model is called."""

    session: Session
    question: str
    resolved_query: str
    history: list[tuple[str, str]]
    retrieval: RetrievalResult
    blocks: list[ContextBlock]
    prepared_at: float = field(default_factory=time.perf_counter)


class QueryService:
    """Application service implementing the chat use case."""

    def __init__(
        self,
        settings: Settings,
        *,
        retriever: Retriever,
        llm: LLMClient,
        citations: CitationService,
        sessions: SessionRepository,
        messages: MessageRepository,
    ) -> None:
        self._settings = settings
        self._retriever = retriever
        self._llm = llm
        self._citations = citations
        self._sessions = sessions
        self._messages = messages

    # ==================================================================
    # Public API
    # ==================================================================
    async def ask(
        self,
        question: str,
        *,
        session_id: UUID | None = None,
        top_k: int | None = None,
    ) -> ChatResult:
        """Non-streaming answer (also used by tests and internal callers)."""
        started = time.perf_counter()
        prepared = await self._prepare(question, session_id=session_id, top_k=top_k)

        if not prepared.retrieval.has_context:
            result = ChatResult(
                session_id=prepared.session.id,
                answer=FALLBACK_ANSWER,
                citations=[],
                context_found=False,
                verification=VerificationResult(True, 0.0, "no_context"),
                usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                latency_ms=(time.perf_counter() - started) * 1000,
                resolved_query=prepared.resolved_query,
                retrieval=prepared.retrieval,
            )
            await self._finalize(prepared, result.answer, result.citations, metadata={
                "context_found": False,
                "outcome": "below_threshold",
                "best_score": round(prepared.retrieval.best_score, 4),
            }, token_count=0)
            return result

        messages = self._build_messages(prepared)
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        answer = ""
        citations: list[Citation] = []
        verification = VerificationResult(False, 0.0, "not_run")
        context_found = True

        raw = await self._llm.complete(
            messages, json_mode=True, temperature=0.0, metadata={"purpose": "answer"}
        )
        usage = {
            "prompt_tokens": raw.prompt_tokens,
            "completion_tokens": raw.completion_tokens,
            "total_tokens": raw.total_tokens,
        }

        try:
            parsed = self._citations.parse_response(raw.content)
        except LLMFormatError:
            # Structure violation: never surface an unvalidated blob.
            logger.warning("query.unparseable_response", extra={"preview": raw.content[:200]})
            parsed = {"answer": FALLBACK_ANSWER, "citations": []}
            context_found = False

        answer = (parsed.get("answer") or "").strip() or FALLBACK_ANSWER

        if answer == FALLBACK_ANSWER:
            # The model itself found nothing usable in the context.
            context_found = False
            citations = []
            verification = VerificationResult(True, 0.0, "model_no_answer")
        else:
            verification = self._citations.verify(answer, prepared.blocks)
            if not verification.passed and self._settings.ENABLE_VERIFICATION_RETRY:
                answer, citations, verification, retry_usage = await self._retry_verified(
                    messages, prepared, answer, parsed
                )
                usage = _merge_usage(usage, retry_usage)
            else:
                citations = self._citations.to_citations(
                    parsed.get("citations", []), prepared.blocks
                )

        result = ChatResult(
            session_id=prepared.session.id,
            answer=answer,
            citations=citations,
            context_found=context_found,
            verification=verification,
            usage=usage,
            latency_ms=(time.perf_counter() - started) * 1000,
            resolved_query=prepared.resolved_query,
            retrieval=prepared.retrieval,
        )
        await self._finalize(
            prepared,
            result.answer,
            result.citations,
            metadata={
                "context_found": context_found,
                "outcome": "answered" if context_found else "model_no_answer",
                "verification": result.verification.score,
                "best_score": round(prepared.retrieval.best_score, 4),
                "resolved_query": prepared.resolved_query,
            },
            token_count=result.usage.get("total_tokens", 0),
        )
        return result

    async def ask_stream(
        self,
        question: str,
        *,
        session_id: UUID | None = None,
        top_k: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield SSE-shaped events: meta -> delta* -> citations -> done|error."""
        started = time.perf_counter()
        prepared = await self._prepare(question, session_id=session_id, top_k=top_k)

        retrieved = [
            {
                "document_name": scored.chunk.filename,
                "page_number": scored.chunk.page_number,
                "score": round(scored.score, 4),
            }
            for scored in prepared.retrieval.candidates
        ]
        yield _event(
            "meta",
            {
                "session_id": str(prepared.session.id),
                "context_found": prepared.retrieval.has_context,
                "retrieved": retrieved,
                "reranker": self._retriever.reranker_name,
            },
        )

        # --- threshold gate: no evidence => no LLM call -------------------
        if not prepared.retrieval.has_context:
            yield _event("delta", {"text": FALLBACK_ANSWER})
            await self._finalize(
                prepared,
                FALLBACK_ANSWER,
                [],
                metadata={
                    "context_found": False,
                    "outcome": "below_threshold",
                    "best_score": round(prepared.retrieval.best_score, 4),
                },
                token_count=0,
            )
            yield _event("citations", {"citations": []})
            yield _event(
                "done",
                {
                    "session_id": str(prepared.session.id),
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                    "verification": {"score": 0.0, "passed": True, "reason": "no_context"},
                    "context_found": False,
                },
            )
            return

        # --- streaming generation ----------------------------------------
        messages = self._build_messages(prepared)
        parser = JsonAnswerStreamParser()
        streamed_chars: list[str] = []
        final: LLMResult | None = None
        stream_error: str | None = None

        async for event in self._llm.stream(
            messages, json_mode=True, temperature=0.0, metadata={"purpose": "answer"}
        ):
            if event.type == "delta":
                fragment = parser.feed(event.data)
                if fragment:
                    streamed_chars.append(fragment)
                    yield _event("delta", {"text": fragment})
            elif event.type == "error":
                stream_error = event.data
                break
            elif event.type == "done":
                final = event.result

        if stream_error is not None:
            yield _event("error", {"message": stream_error, "code": "LLM_STREAM_FAILED"})
            return

        raw_text = final.content if final is not None else parser.buffered
        usage = (
            {
                "prompt_tokens": final.prompt_tokens,
                "completion_tokens": final.completion_tokens,
                "total_tokens": final.total_tokens,
            }
            if final is not None
            else {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        )

        # --- parse / verify / persist ------------------------------------
        context_found = True
        citations: list[Citation] = []
        answer: str
        try:
            parsed = self._citations.parse_response(raw_text)
            answer = (parsed.get("answer") or "").strip() or FALLBACK_ANSWER
            if answer == FALLBACK_ANSWER:
                context_found = False
            else:
                citations = self._citations.to_citations(
                    parsed.get("citations", []), prepared.blocks
                )
        except LLMFormatError:
            # Keep whatever text the user already saw; flag it as unverified.
            logger.warning("query.stream_unparseable", extra={"preview": raw_text[:200]})
            answer = "".join(streamed_chars).strip() or FALLBACK_ANSWER
            context_found = answer != FALLBACK_ANSWER
            citations = []

        verification = (
            self._citations.verify(answer, prepared.blocks)
            if context_found
            else VerificationResult(True, 0.0, "no_context")
        )

        await self._finalize(
            prepared,
            answer,
            citations,
            metadata={
                "context_found": context_found,
                "outcome": "streamed" if context_found else "model_no_answer",
                "verification": verification.score,
                "best_score": round(prepared.retrieval.best_score, 4),
                "resolved_query": prepared.resolved_query,
            },
            token_count=usage.get("total_tokens", 0),
        )

        yield _event("citations", {"citations": [c.to_dict() for c in citations]})
        yield _event(
            "done",
            {
                "session_id": str(prepared.session.id),
                "usage": usage,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "verification": {
                    "score": verification.score,
                    "passed": verification.passed,
                    "reason": verification.reason,
                },
                "context_found": context_found,
            },
        )

    # ==================================================================
    # Internals
    # ==================================================================
    async def _prepare(
        self, question: str, *, session_id: UUID | None, top_k: int | None
    ) -> _Prepared:
        clean = sanitize_user_input(question, max_length=4000)
        if not clean:
            raise ValidationError("Query must not be empty", code="EMPTY_QUERY")

        session = await self._ensure_session(session_id)

        # Load history BEFORE persisting this turn (a question must not see
        # itself in its own context).
        history_messages = await self._messages.recent_history(
            session.id, max_messages=self._settings.HISTORY_MAX_PAIRS * 2
        )
        history = build_history(
            history_messages,
            token_budget=self._settings.HISTORY_TOKEN_BUDGET,
            max_pairs=self._settings.HISTORY_MAX_PAIRS,
            counter=TokenCounter(),
        )

        await self._messages.add(
            Message(session_id=session.id, role=MessageRole.USER, content=clean)
        )

        resolved = await resolve_query(
            clean,
            history,
            self._llm,
            enabled=self._settings.ENABLE_QUERY_REWRITE,
        )
        retrieval = await self._retriever.retrieve(resolved, top_k=top_k)
        blocks = self._citations.build_blocks(retrieval.candidates)

        return _Prepared(
            session=session,
            question=clean,
            resolved_query=resolved,
            history=history,
            retrieval=retrieval,
            blocks=blocks,
        )

    def _build_messages(self, prepared: _Prepared) -> list[dict[str, str]]:
        context = self._citations.render_context(prepared.blocks)
        resolved = (
            prepared.resolved_query
            if prepared.resolved_query != prepared.question
            else None
        )
        return build_chat_messages(
            question=prepared.question,
            context=context,
            history=prepared.history,
            resolved_question=resolved,
            citation_count=len(prepared.blocks),
        )

    async def _retry_verified(
        self,
        messages: list[dict[str, str]],
        prepared: _Prepared,
        answer: str,
        parsed: dict[str, Any],
    ) -> tuple[str, list[Citation], VerificationResult, dict[str, int]]:
        """One self-correction pass when grounding verification fails."""
        GROUNDED_ANSWERS.labels(result="retried").inc()
        logger.info(
            "query.verification_retry",
            extra={"score": prepared.retrieval.best_score, "answer_len": len(answer)},
        )
        retry_messages = [
            *messages,
            {"role": "assistant", "content": answer},
            {
                "role": "user",
                "content": (
                    "Verify your answer against the CONTEXT above. Rewrite it so "
                    "EVERY statement is explicitly supported by the CONTEXT blocks, "
                    "delete anything not supported, keep it concise, and return the "
                    "same JSON contract with only supporting block ids."
                ),
            },
        ]
        raw = await self._llm.complete(
            retry_messages, json_mode=True, temperature=0.0,
            metadata={"purpose": "answer_verification_retry"},
        )
        usage = {
            "prompt_tokens": raw.prompt_tokens,
            "completion_tokens": raw.completion_tokens,
            "total_tokens": raw.total_tokens,
        }
        try:
            retry_parsed = self._citations.parse_response(raw.content)
            retry_answer = (retry_parsed.get("answer") or "").strip()
            if not retry_answer:
                raise LLMFormatError("empty retry answer")
        except LLMFormatError:
            # Keep the original answer + citations; verification already failed.
            citations = self._citations.to_citations(parsed.get("citations", []), prepared.blocks)
            verification = self._citations.verify(answer, prepared.blocks)
            return answer, citations, verification, usage

        verification = self._citations.verify(retry_answer, prepared.blocks)
        citations = self._citations.to_citations(
            retry_parsed.get("citations", []), prepared.blocks
        )
        return retry_answer, citations, verification, usage

    async def _finalize(
        self,
        prepared: _Prepared,
        answer: str,
        citations: list[Citation],
        *,
        metadata: dict[str, Any],
        token_count: int,
    ) -> None:
        """Persist the assistant turn and refresh session counters."""
        await self._messages.add(
            Message(
                session_id=prepared.session.id,
                role=MessageRole.ASSISTANT,
                content=answer,
                citations=tuple(citations),
                token_count=token_count,
                metadata=metadata,
            )
        )
        await self._touch_session(prepared)

    async def _touch_session(self, prepared: _Prepared) -> None:
        count = await self._messages.count_by_session(prepared.session.id)
        session = prepared.session
        title = session.title
        if title == "New conversation" and prepared.question:
            title = prepared.question[:80]
        updated = Session(
            id=session.id,
            title=title,
            created_at=session.created_at,
            message_count=count,
        )
        try:
            await self._sessions.update(updated)
        except NotFoundError:  # pragma: no cover - session deleted mid-flight
            logger.warning("query.session vanished", extra={"session_id": str(session.id)})

    async def _ensure_session(self, session_id: UUID | None) -> Session:
        if session_id is None:
            return await self._sessions.add(Session())
        session = await self._sessions.get_by_id(session_id)
        if session is None:
            raise NotFoundError(
                f"Session {session_id} not found",
                details={"session_id": str(session_id)},
            )
        return session


# --- module helpers ---------------------------------------------------------

def _event(name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Uniform SSE payload: the transport layer only serializes this."""
    return {"event": name, "data": data}


def _merge_usage(base: dict[str, int], extra: dict[str, int]) -> dict[str, int]:
    return {key: base.get(key, 0) + extra.get(key, 0) for key in set(base) | set(extra)}
