"""Conversational memory: history windows, token budgets, follow-up resolution."""

from __future__ import annotations

import re
from collections.abc import Sequence

from core.logging import get_logger
from core.tokens import TokenCounter
from domain.entities.message import Message
from domain.interfaces.llm import LLMClient
from services.llm.prompts import build_query_rewrite_messages

logger = get_logger(__name__)

# Sentence-initial anaphora - the classic follow-up shapes.
_LEADING_PRONOUN_RE = re.compile(
    r"^\s*(it|this|that|they|them|those|these|he|she|his|her|its|the\s+same|"
    r"what\s+about|how\s+about|and\s+|then\s+|also\s+|plus\s+)",
    re.IGNORECASE,
)
# Mid-sentence references to prior content.
_ANAPHORA_RE = re.compile(
    r"\b(the\s+above|the\s+former|the\s+latter|aforementioned|"
    r"as\s+mentioned|previously|you\s+said|you\s+mentioned)\b",
    re.IGNORECASE,
)

_REWRITE_MAX_TOKENS = 80
_REWRITE_MAX_CHARS = 500


def needs_rewrite(question: str, history: Sequence[tuple[str, str]]) -> bool:
    """True when the question likely depends on prior turns."""
    if not history:
        return False
    return bool(_LEADING_PRONOUN_RE.match(question) or _ANAPHORA_RE.search(question))


def build_history(
    messages: Sequence[Message],
    *,
    token_budget: int,
    max_pairs: int,
    counter: TokenCounter,
) -> list[tuple[str, str]]:
    """Format the last ``max_pairs`` user/assistant pairs within a token budget.

    Messages arrive oldest-first; we walk *newest first* until the budget is
    spent, then reverse - so recent turns (which resolve pronouns) are always
    preserved and ancient ones are dropped first.
    """
    if max_pairs <= 0 or token_budget <= 0 or not messages:
        return []

    window = list(messages[-(max_pairs * 2) :])
    # Start at a user turn so we never open the window with a dangling answer.
    while window and window[0].role.value != "user":
        window.pop(0)
    if not window:
        return []

    per_message_cap = max(120, token_budget // max(1, len(window)))
    selected: list[tuple[str, str]] = []
    spent = 0
    for message in reversed(window):
        content = counter.truncate(message.content, per_message_cap)
        cost = counter.count(content)
        if spent + cost > token_budget and selected:
            break
        selected.append((message.role.value, content))
        spent += cost

    selected.reverse()
    return selected


def heuristic_combine(question: str, history: Sequence[tuple[str, str]]) -> str:
    """Last-resort follow-up resolution when the LLM rewrite is unavailable.

    Short anaphoric questions ("how about 2019?") gain the missing context by
    prefixing the previous user turn's leading terms - crude but recall-
    preserving for embedding search, and only used when the model call fails.
    """
    previous_user = next(
        (content for role, content in reversed(history) if role == "user"), ""
    )
    if not previous_user:
        return question
    terms = " ".join(previous_user.split()[:8])
    combined = f"{terms} {question}".strip()
    return combined[:400]


async def resolve_query(
    question: str,
    history: Sequence[tuple[str, str]],
    llm: LLMClient,
    *,
    enabled: bool = True,
) -> str:
    """Return a self-contained query for retrieval (identity when unchanged).

    Follow-ups like "how about 2022?" are useless as embedding input on their
    own; rewriting them against history is what makes multi-turn retrieval
    work. The rewrite is cheap (<=80 tokens) and can be disabled via config.
    """
    if not enabled or not needs_rewrite(question, history):
        return question

    try:
        result = await llm.complete(
            build_query_rewrite_messages(question, history),
            temperature=0.0,
            max_tokens=_REWRITE_MAX_TOKENS,
            json_mode=False,
            metadata={"purpose": "query_rewrite"},
        )
        rewritten = result.content.strip().strip('"').strip()
        if rewritten and len(rewritten) <= _REWRITE_MAX_CHARS:
            if rewritten.lower() != question.lower():
                logger.info(
                    "query.rewritten",
                    extra={"original": question[:120], "rewritten": rewritten[:120]},
                )
            return rewritten
    except Exception as exc:
        logger.warning(
            "query.rewrite_failed", extra={"error": str(exc)[:200], "fallback": "heuristic"}
        )

    return heuristic_combine(question, history)
