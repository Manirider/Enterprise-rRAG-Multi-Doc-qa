"""Enterprise exception hierarchy.

Design
------
Every failure that can reach an HTTP boundary is an :class:`AppError` carrying:

* ``code``     - stable, machine-readable identifier (``FILE_TOO_LARGE``...)
* ``message``  - safe, human-readable text (never leaks stack traces/secrets)
* ``status``   - HTTP status code the API layer will map it to
* ``details``  - optional structured context for clients

Domain/infrastructure layers raise the *specific* subclass they need and never
import FastAPI - the presentation layer is the only place that knows about HTTP.
This keeps the domain layer framework-agnostic (Dependency Inversion).
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class for all expected, business-level failures."""

    code: str = "APP_ERROR"
    status: int = 500

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"detail": self.message, "code": self.code}
        if self.details:
            payload["details"] = self.details
        return payload

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


# --- 4xx: client errors ----------------------------------------------------
class ClientError(AppError):
    status = 400


class ValidationError(AppError):
    code = "VALIDATION_ERROR"
    status = 422


class AuthenticationError(AppError):
    code = "UNAUTHENTICATED"
    status = 401


class AuthorizationError(AppError):
    code = "FORBIDDEN"
    status = 403


class NotFoundError(AppError):
    code = "NOT_FOUND"
    status = 404


class ConflictError(AppError):
    code = "CONFLICT"
    status = 409


class RateLimitError(AppError):
    code = "RATE_LIMITED"
    status = 429

    def __init__(
        self, message: str = "Too many requests, please retry later.", **kwargs: Any
    ) -> None:
        super().__init__(message, **kwargs)


# --- Ingestion / parsing ---------------------------------------------------
class FileValidationError(AppError):
    code = "FILE_INVALID"
    status = 400


class UnsupportedFileTypeError(FileValidationError):
    code = "UNSUPPORTED_FILE_TYPE"


class FileTooLargeError(FileValidationError):
    code = "FILE_TOO_LARGE"


class ParsingError(AppError):
    code = "PARSE_FAILED"
    status = 422


class EmptyDocumentError(ParsingError):
    code = "EMPTY_DOCUMENT"


class IngestionError(AppError):
    code = "INGESTION_FAILED"
    status = 422


# --- Infrastructure --------------------------------------------------------
class EmbeddingError(AppError):
    code = "EMBEDDING_FAILED"
    status = 502


class LLMError(AppError):
    code = "LLM_FAILED"
    status = 502


class LLMFormatError(LLMError):
    """The model returned something we could not parse into the contract."""

    code = "LLM_BAD_FORMAT"


class VectorStoreError(AppError):
    code = "VECTOR_STORE_FAILED"
    status = 502


class DatabaseError(AppError):
    code = "DATABASE_FAILED"
    status = 500


class ServiceUnavailableError(AppError):
    code = "SERVICE_UNAVAILABLE"
    status = 503


class ConfigurationError(AppError):
    code = "CONFIG_ERROR"
    status = 500
