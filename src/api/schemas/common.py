"""Shared schema building blocks."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    """Base for every DTO: attribute-mapping enabled, extras ignored."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")


class SuccessResponse(ApiModel):
    success: bool = True


class ErrorBody(ApiModel):
    """Shape of every error envelope produced by the exception handlers."""

    detail: str
    code: str
    request_id: str | None = None
    details: dict[str, Any] | None = None
