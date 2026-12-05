"""Parser registry - resolves an extension to its parser (Open/Closed)."""

from __future__ import annotations

from core.exceptions import UnsupportedFileTypeError
from domain.interfaces.parser import DocumentParser
from services.ingestion.parsers.docx_parser import DocxParser
from services.ingestion.parsers.pdf_parser import PDFParser


class ParserRegistry:
    """Add a parser in one line without touching the pipeline (OCP)."""

    def __init__(self, parsers: list[DocumentParser] | None = None) -> None:
        self._parsers: list[DocumentParser] = list(parsers or [])

    def register(self, parser: DocumentParser) -> None:
        self._parsers.append(parser)

    def resolve(self, filename: str) -> DocumentParser:
        for parser in self._parsers:
            if parser.can_parse(filename):
                return parser
        raise UnsupportedFileTypeError(
            f"No parser available for '{filename}'",
            details={"supported": sorted(self.supported_extensions())},
        )

    def supported_extensions(self) -> set[str]:
        return {ext for parser in self._parsers for ext in parser.supported_extensions}


def default_registry() -> ParserRegistry:
    return ParserRegistry([PDFParser(), DocxParser()])
