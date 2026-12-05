"""Security primitives: authn, upload validation, input sanitization.

Layers protected here
---------------------
1. **Authentication** - optional API key (``X-API-Key``) for all endpoints and a
   separate admin key for destructive/collection-level operations. Comparison is
   constant-time (``hmac.compare_digest``) to avoid timing side channels.
2. **File validation** - extension allow-list *and* magic-byte inspection
   (content-type headers are attacker-controlled, so we never trust them alone):
   PDFs must contain ``%PDF``, DOCX must be a ZIP containing
   ``word/document.xml``. Size and file-count limits are enforced before any
   parsing work happens.
3. **Prompt-injection defense** - ``sanitize_user_input`` neutralises known
   instruction-override patterns, strips control/zero-width characters, and
   bounds length *before* the text reaches the LLM or the vector store.
   Combined with the system prompt (which pins the model to the provided
   context) this gives two independent layers.
"""

from __future__ import annotations

import hmac
import io
import re
import unicodedata
import zipfile
from pathlib import PurePosixPath

from core.exceptions import (
    FileTooLargeError,
    FileValidationError,
    UnsupportedFileTypeError,
)

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({"pdf", "docx"})

# Patterns that attempt to override the system prompt. Matched case-insensitively
# and neutralised (not silently dropped) so the attempt is visible in logs.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"ignore\s+(?:(?:all|any|previous|prior|above|earlier|older)\s+)*(?:instructions|prompts?|rules)",
        r"disregard\s+(?:the\s+)?(?:previous|above|system|initial)",
        r"forget\s+(?:everything|all\s+(?:previous|prior))",
        r"you\s+are\s+now\s+(?:a|an|in)\b",
        r"system\s*prompt\s*:",
        r"<\s*/?\s*system\s*>",
        r"new\s+instructions\s*:",
        r"do\s+not\s+follow\s+(?:the\s+)?(?:rules|instructions)",
        r"pretend\s+(?:you\s+are|to\s+be)\b",
        r"DAN\s+mode",
    )
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_MULTI_NEWLINE = re.compile(r"\n{3,}")
MAX_QUERY_LENGTH = 4000
MAX_HISTORY_MESSAGE_LENGTH = 8000


def extension_of(filename: str) -> str:
    """Lower-cased extension without the dot ('' when absent)."""
    return PurePosixPath(filename.replace("\\", "/")).suffix.lstrip(".").lower()


def sanitize_user_input(
    text: str,
    *,
    max_length: int = MAX_QUERY_LENGTH,
    neutralize_injection: bool = True,
) -> str:
    """Normalise and defensively clean free-text that comes from a client.

    Steps: unicode normalisation -> strip zero-width/control chars -> collapse
    excessive blank lines -> neutralise instruction-override attempts -> bound
    length. Returns the cleaned text (possibly empty).
    """
    if not isinstance(text, str):  # pragma: no cover - pydantic guards this
        raise FileValidationError("Input must be a string")

    cleaned = unicodedata.normalize("NFKC", text)
    cleaned = _ZERO_WIDTH.sub("", cleaned)
    cleaned = _CONTROL_CHARS.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _MULTI_NEWLINE.sub("\n\n", cleaned)

    if neutralize_injection:
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(cleaned):
                cleaned = pattern.sub("[blocked-instruction]", cleaned)

    cleaned = cleaned.strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned


def constant_time_equals(left: str, right: str) -> bool:
    """Timing-safe string comparison for secrets."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def validate_upload(
    filename: str,
    content_type: str | None,
    data: bytes,
    *,
    max_bytes: int,
    allowed_extensions: frozenset[str] = ALLOWED_EXTENSIONS,
) -> str:
    """Validate a single uploaded file; returns the normalized extension.

    Raises a 4xx :class:`FileValidationError` subclass on any violation.
    Content-type is advisory only - the authoritative checks are the extension
    allow-list plus magic bytes.
    """
    if not filename or not filename.strip():
        raise FileValidationError("File name is required", code="FILE_NAME_REQUIRED")

    ext = extension_of(filename)
    if ext not in allowed_extensions:
        raise UnsupportedFileTypeError(
            f"Unsupported file type '.{ext or '?'}'. Allowed: "
            f"{', '.join(sorted(allowed_extensions))}",
            details={"allowed": sorted(allowed_extensions)},
        )

    if not data:
        raise FileValidationError("File is empty", code="FILE_EMPTY")

    if len(data) > max_bytes:
        raise FileTooLargeError(
            f"File exceeds the {max_bytes // (1024 * 1024)} MB limit",
            details={"size_bytes": len(data), "max_bytes": max_bytes},
        )

    if ext == "pdf":
        _assert_pdf(data, filename)
    else:
        _assert_docx(data, filename)

    return ext


def _assert_pdf(data: bytes, filename: str) -> None:
    # Some producers prepend junk before the header; the spec allows it in the
    # first 1024 bytes, so scan that window rather than only data[:4].
    if b"%PDF" not in data[:1024]:
        raise FileValidationError(
            f"'{filename}' does not look like a PDF (missing %PDF header)",
            code="INVALID_PDF",
        )


def _assert_docx(data: bytes, filename: str) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise FileValidationError(
            f"'{filename}' does not look like a DOCX file (missing ZIP header)",
            code="INVALID_DOCX",
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile as exc:
        raise FileValidationError(
            f"'{filename}' is a corrupted ZIP/DOCX archive", code="INVALID_DOCX"
        ) from exc
    if "word/document.xml" not in names:
        raise FileValidationError(
            f"'{filename}' is a ZIP archive but not a Word document "
            "(word/document.xml missing)",
            code="INVALID_DOCX",
        )


def redact(value: str | None, keep: int = 4) -> str:
    """Mask secrets for logs (``sk-abcdef...`` -> ``sk-ab******``)."""
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * (len(value) - keep * 2)}{value[-keep:]}"
