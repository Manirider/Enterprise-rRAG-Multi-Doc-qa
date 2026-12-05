"""Parser base class + shared text normalization."""

from __future__ import annotations

import re
from collections.abc import Sequence

from domain.entities.page import PageSegment

# PDF line-break artifacts: "inter-\nnational" -> "international"
_HYPHEN_BREAK_RE = re.compile(r"(?<=[A-Za-z])-\n(?=[a-z])")
_MULTIPLE_SPACES_RE = re.compile(r"[ \t]{2,}")
_TRAILING_WS_RE = re.compile(r"[ \t]+\n")


def normalize_page_text(text: str) -> str:
    """Clean one page's extracted text without destroying line structure.

    * joins words broken by hyphenation at line ends (PDF layout artifact),
    * collapses runs of spaces/tabs (column padding) while keeping newlines,
    * strips trailing whitespace per line and outer whitespace.
    """
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "\n")
    cleaned = _HYPHEN_BREAK_RE.sub("", cleaned)
    cleaned = _MULTIPLE_SPACES_RE.sub(" ", cleaned)
    cleaned = _TRAILING_WS_RE.sub("\n", cleaned)
    return cleaned.strip()


class BaseParser:
    """Common behaviour for concrete parsers."""

    supported_extensions: frozenset[str] = frozenset()

    def can_parse(self, filename: str) -> bool:
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        return ext in self.supported_extensions

    def _segments(self, texts: Sequence[str]) -> list[PageSegment]:
        """Build 1-based page segments from a list of per-page texts."""
        return [
            PageSegment(page_number=index, text=text)
            for index, text in enumerate(texts, start=1)
        ]
