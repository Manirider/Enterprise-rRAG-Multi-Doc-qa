"""Document parsers (PDF / DOCX) with page-preserving extraction."""

from services.ingestion.parsers.base import BaseParser, normalize_page_text
from services.ingestion.parsers.docx_parser import DocxParser
from services.ingestion.parsers.pdf_parser import PDFParser
from services.ingestion.parsers.registry import ParserRegistry, default_registry

__all__ = [
    "BaseParser",
    "DocxParser",
    "PDFParser",
    "ParserRegistry",
    "default_registry",
    "normalize_page_text",
]
