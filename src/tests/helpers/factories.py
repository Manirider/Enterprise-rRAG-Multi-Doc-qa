"""Binary document factories for tests.

Both builders produce *real* files that the production parsers must handle:

* ``build_pdf`` emits a spec-compliant PDF 1.4 (objects, xref table with exact
  byte offsets, trailer) containing Helvetica text - no external library, and
  pypdf's text extraction works on it.
* ``build_docx`` uses python-docx, optionally inserting explicit page breaks so
  the DOCX parser's page accounting is exercised.
"""

from __future__ import annotations

import io
from collections.abc import Sequence


def _escape_pdf_text(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", "")
    )


def build_pdf(pages: Sequence[str]) -> bytes:
    """Build a minimal but valid single-font PDF with one page per entry."""
    if not pages:
        raise ValueError("build_pdf requires at least one page")

    out = bytearray()
    out += b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    offsets: list[int] = [0]  # object numbers are 1-based; index 0 unused

    def add_object(number: int, body: bytes) -> None:
        offsets.append(len(out))
        out.extend(f"{number} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    count = len(pages)
    page_numbers = [4 + 2 * i for i in range(count)]
    content_numbers = [5 + 2 * i for i in range(count)]
    kids = " ".join(f"{n} 0 R" for n in page_numbers)

    add_object(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add_object(
        2, f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode("ascii")
    )
    add_object(
        3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    )

    for index, text in enumerate(pages):
        add_object(
            page_numbers[index],
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {content_numbers[index]} 0 R >>"
            ).encode("ascii"),
        )
        lines = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
        for line in text.split("\n"):
            lines.append(f"({_escape_pdf_text(line)}) Tj")
            lines.append("T*")
        lines.append("ET")
        stream = "\n".join(lines).encode("latin-1", errors="replace")
        add_object(
            content_numbers[index],
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream",
        )

    total_objects = 3 + 2 * count
    xref_offset = len(out)
    out += f"xref\n0 {total_objects + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for number in range(1, total_objects + 1):
        out += f"{offsets[number]:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {total_objects + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def build_docx(
    paragraphs: Sequence[str],
    *,
    page_break_before: Sequence[int] | None = None,
) -> bytes:
    """Build a DOCX; ``page_break_before`` lists paragraph indices that start a
    new *explicit* page (1-based pages in the parsed output)."""
    from docx import Document
    from docx.enum.text import WD_BREAK

    document = Document()
    break_indices = set(page_break_before or ())
    for index, text in enumerate(paragraphs):
        paragraph = document.add_paragraph()
        if index in break_indices:
            paragraph.add_run().add_break(WD_BREAK.PAGE)
        paragraph.add_run(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def sample_report_pages() -> list[str]:
    """Three-page 'annual report' used across ingestion/query tests."""
    return [
        (
            "Annual Report 2023\n"
            "Acme Corporation delivered record performance in 2023. "
            "Total revenue reached 4.2 billion dollars, an increase of 18 percent "
            "compared with the previous year."
        ),
        (
            "Segment Performance\n"
            "The cloud services segment grew 27 percent and now represents "
            "61 percent of total revenue. Operating margin improved to 34 percent."
        ),
        (
            "Outlook\n"
            "Management expects revenue growth between 12 and 15 percent in 2024, "
            "driven by continued demand for cloud services and cost discipline."
        ),
    ]


def sample_report_paragraphs() -> list[str]:
    return [
        "Quarterly Earnings Overview",
        "Net income for the third quarter was 820 million dollars, "
        "beating analyst estimates by 4 percent.",
        "Risk Factors",
        "Supply chain disruptions remain a material risk to future operations.",
    ]
