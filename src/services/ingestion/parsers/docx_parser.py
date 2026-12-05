"""DOCX parser - extracts paragraphs and tables, honouring explicit page breaks.

Page numbers: OOXML does not store *rendered* pagination (it depends on the
printer/font metrics), so we cannot know true pages without a rendering
engine. What we CAN do faithfully:

* honour explicit ``<w:br w:type="page"/>`` page breaks (authors insert these
  intentionally - "Page X starts here"), and
* otherwise report page 1 (honest: no fabricated numbers).

Every emitted segment therefore carries a *real* page number - the same
guarantee the PDF parser gives - which keeps citations truthful.
"""

from __future__ import annotations

import io
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

from core.exceptions import EmptyDocumentError, ParsingError
from core.logging import get_logger
from domain.entities.page import PageSegment
from services.ingestion.parsers.base import BaseParser, normalize_page_text

if TYPE_CHECKING:  # pragma: no cover - typing only
    from docx.table import Table
    from docx.text.paragraph import Paragraph

logger = get_logger(__name__)

_PAGE_BREAK = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}br"
_PARAGRAPH = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
_TABLE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tbl"
_PAGE_TYPE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}type"


class DocxParser(BaseParser):
    supported_extensions = frozenset({"docx"})

    def parse(self, data: bytes, filename: str) -> Sequence[PageSegment]:
        from docx import Document as DocxDocument
        from docx.text.paragraph import Paragraph

        try:
            document = DocxDocument(io.BytesIO(data))
        except Exception as exc:
            raise ParsingError(f"Failed to read '{filename}': {exc}") from exc

        page = 1
        page_texts: dict[int, list[str]] = {}

        def emit(text: str) -> None:
            cleaned = normalize_page_text(text)
            if cleaned:
                page_texts.setdefault(page, []).append(cleaned)

        try:
            for block in self._iter_blocks(document):
                if isinstance(block, Paragraph):
                    page += self._count_page_breaks(block)
                    emit(block.text)
                else:  # Table
                    for row in block.rows:
                        cells = [cell.text.strip() for cell in row.cells]
                        emit(" | ".join(cell for cell in cells if cell))
        except ParsingError:
            raise
        except Exception as exc:
            raise ParsingError(f"Failed to parse '{filename}': {exc}") from exc

        if not page_texts:
            raise EmptyDocumentError(
                f"'{filename}' contains no extractable text "
                "(it may consist only of images or empty paragraphs)."
            )

        max_page = max(page_texts)
        segments = [
            PageSegment(page_number=p, text="\n".join(page_texts.get(p, [])))
            for p in range(1, max_page + 1)
        ]
        return [s for s in segments if s.text.strip()]

    # ------------------------------------------------------------------
    @staticmethod
    def _iter_blocks(document: object) -> Iterator[Paragraph | Table]:
        """Yield paragraphs and tables in document order (body children)."""
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        body = document.element.body  # type: ignore[attr-defined]
        for child in body.iterchildren():
            if child.tag == _PARAGRAPH:
                yield Paragraph(child, document)  # type: ignore[arg-type]
            elif child.tag == _TABLE:
                yield Table(child, document)  # type: ignore[arg-type]

    @staticmethod
    def _count_page_breaks(paragraph: object) -> int:
        """Number of explicit page breaks inside a paragraph.

        Assumption (documented): an explicit break sits between blocks, so the
        paragraph's text belongs to the page *after* the break.
        """
        breaks = 0
        for br in paragraph._p.iter(_PAGE_BREAK):  # type: ignore[attr-defined]
            if br.get(_PAGE_TYPE) == "page":
                breaks += 1
        return breaks
