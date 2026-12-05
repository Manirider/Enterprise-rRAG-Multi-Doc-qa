"""Conversational memory: history windows, follow-up detection, rewrite."""

from __future__ import annotations

import pytest

from core.tokens import TokenCounter
from domain.entities.message import Message, MessageRole
from services.query.memory import (
    build_history,
    heuristic_combine,
    needs_rewrite,
    resolve_query,
)
from tests.helpers.fakes import FakeLLM

pytestmark = pytest.mark.unit


def _messages(*contents: str) -> list[Message]:
    """Alternate user/assistant starting with a user turn."""
    from uuid import uuid4

    session_id = uuid4()
    out: list[Message] = []
    for index, content in enumerate(contents):
        role = MessageRole.USER if index % 2 == 0 else MessageRole.ASSISTANT
        out.append(Message(session_id=session_id, role=role, content=content))
    return out


class TestNeedsRewrite:
    def test_no_history_never_rewrites(self) -> None:
        assert needs_rewrite("how about 2022?", []) is False

    def test_leading_pronoun(self) -> None:
        assert needs_rewrite("How about 2022?", [("user", "revenue 2021")]) is True

    def test_it_pronoun(self) -> None:
        assert needs_rewrite("It says the policy was updated?", [("user", "policy")]) is True

    def test_anaphoric_reference(self) -> None:
        assert needs_rewrite(
            "and the margin?", [("user", "tell me about revenue")]
        ) is True

    def test_mid_sentence_reference(self) -> None:
        assert needs_rewrite(
            "What about margins as mentioned earlier?", [("user", "revenue")]
        ) is True

    def test_self_contained_question(self) -> None:
        assert (
            needs_rewrite("What was total revenue in 2023?", [("user", "other topic")])
            is False
        )


class TestBuildHistory:
    def test_pairs_up_user_and_assistant(self) -> None:
        messages = _messages("q1", "a1", "q2", "a2")
        history = build_history(
            messages, token_budget=500, max_pairs=5, counter=TokenCounter()
        )
        assert history == [("user", "q1"), ("assistant", "a1"), ("user", "q2"), ("assistant", "a2")]

    def test_limits_to_max_pairs(self) -> None:
        contents = [f"turn {i}" for i in range(20)]
        history = build_history(
            _messages(*contents), token_budget=10_000, max_pairs=3, counter=TokenCounter()
        )
        assert len(history) == 6  # 3 pairs

    def test_window_starts_on_user_turn(self) -> None:
        messages = _messages("q1", "a1", "q2", "a2", "q3", "a3")
        history = build_history(
            messages, token_budget=10_000, max_pairs=2, counter=TokenCounter()
        )
        assert history[0][0] == "user"

    def test_token_budget_drops_oldest_first(self) -> None:
        messages = _messages("x " * 500, "y " * 500, "recent question", "recent answer")
        history = build_history(
            messages, token_budget=100, max_pairs=5, counter=TokenCounter()
        )
        # Oldest (token-heavy) turns must be the ones dropped.
        assert history[-1][1].strip() in {"recent question", "recent answer"}

    def test_zero_pairs_returns_empty(self) -> None:
        assert build_history(
            _messages("q", "a"), token_budget=100, max_pairs=0, counter=TokenCounter()
        ) == []

    def test_zero_budget_returns_empty(self) -> None:
        assert build_history(
            _messages("q", "a"), token_budget=0, max_pairs=5, counter=TokenCounter()
        ) == []

    def test_empty_messages(self) -> None:
        assert (
            build_history([], token_budget=100, max_pairs=5, counter=TokenCounter())
            == []
        )


class TestHeuristicCombine:
    def test_prefixes_previous_user_terms(self) -> None:
        combined = heuristic_combine("how about 2022?", [("user", "total revenue 2021")])
        assert "total revenue 2021" in combined
        assert "how about 2022?" in combined

    def test_no_history_returns_question(self) -> None:
        assert heuristic_combine("q?", []) == "q?"

    def test_bounded_length(self) -> None:
        long_history = [("user", "word " * 500)]
        assert len(heuristic_combine("q?", long_history)) <= 400


class TestResolveQuery:
    @pytest.mark.asyncio
    async def test_identity_when_no_history(self) -> None:
        llm = FakeLLM()
        resolved = await resolve_query("what is revenue?", [], llm)
        assert resolved == "what is revenue?"
        assert llm.calls == []

    @pytest.mark.asyncio
    async def test_identity_when_self_contained(self) -> None:
        llm = FakeLLM()
        resolved = await resolve_query(
            "what is revenue?", [("user", "old topic")], llm
        )
        assert resolved == "what is revenue?"
        assert llm.calls == []

    @pytest.mark.asyncio
    async def test_rewrites_follow_up_with_history(self) -> None:
        llm = FakeLLM()
        resolved = await resolve_query(
            "How about 2022?",
            [("user", "What was total revenue in 2021?")],
            llm,
        )
        assert "revenue" in resolved.lower()
        assert "2022" in resolved

    @pytest.mark.asyncio
    async def test_disabled_rewrite_returns_identity(self) -> None:
        llm = FakeLLM()
        resolved = await resolve_query(
            "How about 2022?", [("user", "revenue")], llm, enabled=False
        )
        assert resolved == "How about 2022?"
        assert llm.calls == []

    @pytest.mark.asyncio
    async def test_llm_failure_falls_back_to_heuristic(self) -> None:
        llm = FakeLLM(raise_error=True)
        resolved = await resolve_query(
            "How about 2022?", [("user", "total revenue 2021")], llm
        )
        assert "2022" in resolved
        assert "revenue" in resolved
