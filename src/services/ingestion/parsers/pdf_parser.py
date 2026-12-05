"""PDF parser - extracts text with accurate physical page numbers.

Page-number accuracy is the foundation of every citation this platform emits,
so the parser:

* iterates ``reader.pages`` in order and numbers them 1..N (never infers page
  numbers from text content, which is where naive implementations go wrong),
* survives a single unreadable page (logs and continues with empty text)
  instead of failing a 200-page upload because page 87 has a broken stream,
* rejects encrypted documents with an actionable message,
* raises ``EmptyDocumentError`` when the whole PDF yields no extractable text
  (image-only scan) - the pipeline turns that into a clear user-facing error.
"""

from __future__ import annotations

import io
from collections.abc import Sequence

from core.exceptions import EmptyDocumentError, ParsingError
from core.logging import get_logger
from domain.entities.page import PageSegment
from services.ingestion.parsers.base import BaseParser, normalize_page_text

logger = get_logger(__name__)


class PDFParser(BaseParser):
    supported_extensions = frozenset({"pdf"})

    def parse(self, data: bytes, filename: str) -> Sequence[PageSegment]:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                self._decrypt(reader, filename)
            pages: list[str] = []
            failed_pages: list[int] = []
            for index, page in enumerate(reader.pages, start=1):
                try:
                    raw = page.extract_text() or ""
                except Exception as exc:
                    failed_pages.append(index)
                    logger.warning(
                        "parser.pdf_page_failed",
                        extra={"page": index, "error": str(exc)[:200]},
                    )
                    raw = ""
                pages.append(normalize_page_text(raw))
        except ParsingError:
            raise
        except PdfReadError as exc:
            raise ParsingError(
                f"'{filename}' is not a valid PDF: {exc}", code="INVALID_PDF"
            ) from exc
        except Exception as exc:
            raise ParsingError(f"Failed to read '{filename}': {exc}") from exc

        if failed_pages:
            logger.info(
                "parser.pdf_partial",
                extra={"file": filename, "failed_pages": failed_pages[:10]},
            )

        if not any(text.strip() for text in pages):
            raise EmptyDocumentError(
                f"'{filename}' contains no extractable text (it may be a scan "
                "or image-only PDF). OCR is required for this document type.",
                details={"pages": len(pages)},
            )

        return self._segments(pages)

    @staticmethod
    def _decrypt(reader: object, filename: str) -> None:
        """Attempt an empty-password decrypt; otherwise fail with clarity."""
        try:
            decrypted = reader.decrypt("")  # type: ignore[attr-defined]
            if not decrypted:
                raise ParsingError(
                    f"'{filename}' is password protected - remove the password "
                    "and upload again.",
                    code="PDF_ENCRYPTED",
                )
        except ParsingError:
            raise
        except Exception as exc:
            raise ParsingError(
                f"'{filename}' is password protected.", code="PDF_ENCRYPTED"
            ) from exc
