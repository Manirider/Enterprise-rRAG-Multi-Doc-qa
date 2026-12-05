"""Document parser port."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from domain.entities.page import PageSegment


class DocumentParser(Protocol):
    """Extracts page-preserving text from a binary document."""

    @property
    def supported_extensions(self) -> frozenset[str]: ...

    def can_parse(self, filename: str) -> bool: ...

    def parse(self, data: bytes, filename: str) -> Sequence[PageSegment]:
        """Return page segments in reading order.

        Implementations must:
        * preserve **physical** page numbers (1-based) for PDFs,
        * emit a single segment for DOCX (page numbers are not knowable without
          a rendering engine - documented limitation),
        * raise ``ParsingError``/``EmptyDocumentError`` on failure.
        """
        ...
