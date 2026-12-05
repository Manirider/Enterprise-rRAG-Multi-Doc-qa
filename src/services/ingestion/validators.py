"""Upload validation: batch limits, per-file size/type/magic-byte checks.

Fail-fast *before* any parsing or embedding work: an invalid file in a
10-file batch rejects the whole batch with a per-file report, so the UI can
tell the user exactly which file to fix instead of processing 9 and failing
mysteriously on the 10th.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from core.config import Settings
from core.exceptions import FileValidationError, ValidationError
from core.logging import get_logger
from core.security import validate_upload

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class IngestionInput:
    """One validated file ready for the pipeline."""

    filename: str
    content_type: str | None
    data: bytes
    extension: str


def validate_files(
    files: Sequence[tuple[str, str | None, bytes]],
    settings: Settings,
) -> list[IngestionInput]:
    """Validate ``(filename, content_type, data)`` triples against policy.

    Raises ``ValidationError`` with a ``failures`` detail listing every problem.
    """
    if not files:
        raise ValidationError("No files provided", code="NO_FILES")

    if len(files) > settings.MAX_FILES_PER_UPLOAD:
        raise ValidationError(
            f"Too many files: {len(files)} > {settings.MAX_FILES_PER_UPLOAD}",
            code="TOO_MANY_FILES",
            details={"limit": settings.MAX_FILES_PER_UPLOAD},
        )

    validated: list[IngestionInput] = []
    failures: list[dict[str, str]] = []

    for filename, content_type, data in files:
        try:
            extension = validate_upload(
                filename,
                content_type,
                data,
                max_bytes=settings.max_file_size_bytes,
            )
            validated.append(
                IngestionInput(
                    filename=filename,
                    content_type=content_type,
                    data=data,
                    extension=extension,
                )
            )
        except FileValidationError as exc:
            failures.append(
                {"filename": filename, "code": exc.code, "message": exc.message}
            )

    if failures:
        logger.warning("upload.rejected", extra={"failures": failures})
        raise ValidationError(
            f"{len(failures)} file(s) failed validation",
            code="UPLOAD_VALIDATION_FAILED",
            details={"failures": failures},
        )

    logger.info(
        "upload.validated",
        extra={
            "files": len(validated),
            "total_bytes": sum(len(item.data) for item in validated),
        },
    )
    return validated
