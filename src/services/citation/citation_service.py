"""Citation extraction, validation and answer grounding.

The anti-hallucination framework (all layers work together):

1. ``similarity threshold``  - no evidence => no LLM call (retriever).
2. ``structured output``     - JSON contract pins ``answer`` + ``citations``.
3. ``parse_response``        - layered parsing (json -> substring -> regex) so
                               one stray character cannot break the pipeline.
4. ``to_citations``          - validates every cited index against the *actual*
                               retrieved blocks; unknown ids are dropped and the
                               violation is logged (never silently trusted).
5. ``grounding_score``       - lexical coverage of the answer by its context;
                               below ``MIN_GROUNDING_SCORE`` the answer is
                               flagged (and optionally regenerated once).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from core.config import Settings
from core.exceptions import LLMFormatError
from core.logging import get_logger
from core.metrics import GROUNDED_ANSWERS
from domain.entities.citation import Citation
from domain.entities.retrieval import ScoredChunk
from services.retrieval.rerank import tokenize

logger = get_logger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
_ANSWER_RE = re.compile(r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)
_CITATIONS_RE = re.compile(r'"citations"\s*:\s*\[([^\]]*)\]', re.DOTALL)

_STOPWORDS = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for",
        "from", "has", "have", "if", "in", "into", "is", "it", "its", "of",
        "on", "or", "that", "the", "their", "then", "there", "these", "they",
        "this", "to", "was", "we", "were", "what", "when", "where", "which",
        "who", "will", "with", "you", "your", "not", "no", "than", "so",
        "very", "can", "could", "should", "would",
    ]
)


@dataclass(frozen=True, slots=True)
class ContextBlock:
    """A numbered block as it appears in the prompt - the citation index space."""

    index: int
    chunk: ScoredChunk

    @property
    def score(self) -> float:
        return self.chunk.score


@dataclass(frozen=True, slots=True)
class VerificationResult:
    passed: bool
    score: float
    reason: str


class CitationService:
    """Stateless helper - safe to construct once in the DI container."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings

    # --- context assembly --------------------------------------------------
    def build_blocks(self, candidates: Sequence[ScoredChunk]) -> list[ContextBlock]:
        """Assign stable 1-based indices to retrieved candidates."""
        return [
            ContextBlock(index=i, chunk=candidate)
            for i, candidate in enumerate(candidates, start=1)
        ]

    def render_context(self, blocks: Sequence[ContextBlock]) -> str:
        from services.llm.prompts import render_context_block

        if not blocks:
            return "(no relevant excerpts were retrieved)"
        return "\n\n".join(
            render_context_block(block.index, block.chunk.chunk) for block in blocks
        )

    # --- response parsing --------------------------------------------------
    def parse_response(self, raw: str) -> dict[str, Any]:
        """Parse the model's JSON into ``{"answer": str, "citations": list[int]}``.

        Layered strategy: exact JSON -> fenced/outer object -> regex fallback.
        Raises :class:`LLMFormatError` only when no answer text can be recovered.
        """
        if not raw or not raw.strip():
            raise LLMFormatError("Empty model response")

        text = raw.strip()
        fenced = _FENCE_RE.match(text)
        if fenced:
            text = fenced.group(1).strip()

        payload: Any = None
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None

        if payload is None:
            start, end = text.find("{"), text.rfind("}")
            if 0 <= start < end:
                try:
                    payload = json.loads(text[start : end + 1])
                except json.JSONDecodeError:
                    payload = None

        if isinstance(payload, dict):
            return self._normalize(payload, raw=text)

        # Last resort: regex extraction of the two contract fields.
        answer_match = _ANSWER_RE.search(text)
        if answer_match:
            answer = _unescape(answer_match.group(1))
            return {"answer": answer, "citations": self._extract_ints(text), "repaired": True}

        raise LLMFormatError(
            "Model response did not contain a parseable JSON object",
            details={"preview": text[:200]},
        )

    def _normalize(self, payload: dict[str, Any], *, raw: str) -> dict[str, Any]:
        answer = payload.get("answer")
        if not isinstance(answer, str):
            # Common model slip: {"result": ...} or nested answer.
            for key in ("text", "output", "result", "response"):
                if isinstance(payload.get(key), str):
                    answer = payload[key]
                    break
        if not isinstance(answer, str):
            raise LLMFormatError(
                "Model response is missing a string 'answer'",
                details={"preview": raw[:200]},
            )

        citations_raw = payload.get("citations", [])
        citations: list[int] = []
        if isinstance(citations_raw, list):
            for item in citations_raw:
                try:
                    citations.append(int(item))
                except (TypeError, ValueError):
                    continue
        return {"answer": answer.strip(), "citations": citations, "repaired": False}

    @staticmethod
    def _extract_ints(text: str) -> list[int]:
        match = _CITATIONS_RE.search(text)
        if not match:
            return []
        found: list[int] = []
        for token in match.group(1).replace(" ", "").split(","):
            token = token.strip("[]\"'")
            if token.isdigit():
                found.append(int(token))
        return found

    # --- citation validation ----------------------------------------------
    def to_citations(
        self, indices: Sequence[int], blocks: Sequence[ContextBlock]
    ) -> list[Citation]:
        """Map 1-based model indices onto real context blocks (validated)."""
        by_index = {block.index: block for block in blocks}
        citations: list[Citation] = []
        seen: set[int] = set()
        for index in indices:
            if index in seen:
                continue
            block = by_index.get(index)
            if block is None:
                logger.warning(
                    "citation.invalid_index",
                    extra={"index": index, "valid_range": [1, len(blocks)]},
                )
                continue
            seen.add(index)
            chunk = block.chunk.chunk
            citations.append(
                Citation(
                    document_id=str(chunk.document_id),
                    document_name=chunk.filename,
                    page_number=chunk.page_number,
                    chunk_id=chunk.id,
                    snippet=Citation.make_snippet(chunk.text),
                    score=round(float(block.chunk.score), 4),
                    start_page=chunk.start_page,
                    end_page=chunk.end_page,
                )
            )
        return citations

    # --- grounding verification -------------------------------------------
    def grounding_score(self, answer: str, blocks: Sequence[ContextBlock]) -> float:
        """Fraction of informative answer terms that appear in the context.

        A pure lexical proxy for entailment: cheap, deterministic, model-free.
        It catches the dominant failure mode (injected outside facts) while
        rarely penalising legitimate paraphrase, because embeddings rarely
        reword *every* content term.
        """
        answer_terms = {t for t in tokenize(answer) if t not in _STOPWORDS}
        if not answer_terms:
            return 0.0
        context_terms: set[str] = set()
        for block in blocks:
            context_terms.update(tokenize(block.chunk.chunk.text))
        if not context_terms:
            return 0.0
        return len(answer_terms & context_terms) / len(answer_terms)

    def verify(self, answer: str, blocks: Sequence[ContextBlock]) -> VerificationResult:
        """Compute the grounding verdict and record the metric."""
        min_score = self._settings.MIN_GROUNDING_SCORE if self._settings else 0.35
        score = self.grounding_score(answer, blocks)
        passed = score >= min_score
        GROUNDED_ANSWERS.labels(result="passed" if passed else "failed").inc()
        return VerificationResult(
            passed=passed,
            score=round(score, 4),
            reason="ok" if passed else f"grounding {score:.2f} < {min_score}",
        )


def _unescape(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except json.JSONDecodeError:
        return value.replace("\\n", "\n").replace('\\"', '"').replace("\\\\", "\\")
