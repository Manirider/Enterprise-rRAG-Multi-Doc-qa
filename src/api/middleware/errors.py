"""Exception handlers: domain errors -> precise, leak-free JSON responses.

Contract for every error body::

    {"detail": str, "code": str, "request_id": str, "details"?: object}

* ``AppError``          -> its own status/code (4xx for client mistakes,
                           5xx for infrastructure failures).
* ``RequestValidationError`` -> 422 with FastAPI's field-level details.
* ``HTTPException``     -> passthrough with our envelope.
* ``unhandled``         -> generic 500 + ``INTERNAL_ERROR``; the stack trace
                           goes to the log (with request id), never to the
                           client (no file paths, no SQL, no secrets).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from core.exceptions import AppError
from core.logging import current_request_id, get_logger

logger = get_logger(__name__)

# Starlette's own alias: handlers receive the *base* ``Exception`` and are
# looked up by concrete class. Our handlers narrow the parameter (better
# readability + exhaustiveness), which is contravariant - hence the casts.
ExceptionHandler = Callable[[Request, Exception], Response | Awaitable[Response]]


def _envelope(detail: str, code: str, *, details: object = None) -> dict:
    body: dict = {
        "detail": detail,
        "code": code,
        "request_id": current_request_id(),
    }
    if details:
        body["details"] = details
    return body


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    level = logger.warning if exc.status < 500 else logger.error
    level(
        "http.app_error",
        extra={
            "code": exc.code,
            "status": exc.status,
            "path": request.url.path,
            "error": exc.message,
        },
    )
    return JSONResponse(
        status_code=exc.status,
        content=_envelope(exc.message, exc.code, details=exc.details or None),
    )


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
        errors.append({"field": location or "body", "message": err.get("msg", "invalid")})
    return JSONResponse(
        status_code=422,
        content=_envelope(
            "Request validation failed", "VALIDATION_ERROR", details={"errors": errors}
        ),
    )


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
    code = getattr(exc, "code", None) or _status_code(exc.status_code)
    headers = getattr(exc, "headers", None)
    response = JSONResponse(
        status_code=exc.status_code,
        content=_envelope(detail, code),
        headers=headers,
    )
    return response


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "http.unhandled_error",
        extra={"path": request.url.path, "method": request.method},
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content=_envelope("An unexpected error occurred", "INTERNAL_ERROR"),
    )


def _status_code(status: int) -> str:
    return {
        400: "BAD_REQUEST",
        401: "UNAUTHENTICATED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        409: "CONFLICT",
        413: "PAYLOAD_TOO_LARGE",
        429: "RATE_LIMITED",
    }.get(status, "HTTP_ERROR")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, cast(ExceptionHandler, app_error_handler))
    app.add_exception_handler(
        RequestValidationError, cast(ExceptionHandler, validation_error_handler)
    )
    app.add_exception_handler(HTTPException, cast(ExceptionHandler, http_exception_handler))
    app.add_exception_handler(Exception, unhandled_error_handler)
