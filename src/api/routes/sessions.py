"""Session management endpoints (multi-session conversations)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from api.dependencies import get_container, require_api_key
from api.schemas.chat import CitationOut
from api.schemas.sessions import (
    DeleteSessionResponse,
    MessageListResponse,
    MessageOut,
    SessionCreateRequest,
    SessionListResponse,
    SessionOut,
    SessionResponse,
)
from core.exceptions import NotFoundError
from domain.entities.session import Session

router = APIRouter(
    prefix="/api",
    tags=["sessions"],
    dependencies=[Depends(require_api_key)],
)


def _session_out(session: Session) -> SessionOut:
    return SessionOut(
        id=session.id,
        title=session.title,
        created_at=session.created_at,
        updated_at=session.updated_at,
        message_count=session.message_count,
    )


@router.get("/sessions", response_model=SessionListResponse, summary="List sessions")
async def list_sessions(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> SessionListResponse:
    container = get_container(request)
    sessions = await container.sessions.list(limit=limit, offset=offset)
    return SessionListResponse(sessions=[_session_out(s) for s in sessions])


@router.post(
    "/sessions",
    response_model=SessionResponse,
    status_code=201,
    summary="Create an empty session",
)
async def create_session(
    request: Request, payload: SessionCreateRequest | None = None
) -> SessionResponse:
    container = get_container(request)
    title = (payload.title if payload else None) or "New conversation"
    session = await container.sessions.add(Session(title=title))
    return SessionResponse(session=_session_out(session))


@router.get(
    "/sessions/{session_id}/messages",
    response_model=MessageListResponse,
    summary="Full message history of a session",
)
async def list_messages(
    request: Request, session_id: UUID
) -> MessageListResponse:
    container = get_container(request)
    session = await container.sessions.get_by_id(session_id)
    if session is None:
        raise NotFoundError(f"Session {session_id} not found")
    messages = await container.messages.list_by_session(session_id)
    return MessageListResponse(
        messages=[
            MessageOut(
                id=message.id,
                role=str(message.role),
                content=message.content,
                created_at=message.created_at,
                citations=[
                    CitationOut.model_validate(c.to_dict()) for c in message.citations
                ],
            )
            for message in messages
        ]
    )


@router.delete(
    "/sessions/{session_id}",
    response_model=DeleteSessionResponse,
    summary="Delete a session and its messages",
)
async def delete_session(request: Request, session_id: UUID) -> DeleteSessionResponse:
    container = get_container(request)
    deleted_messages = await container.messages.delete_by_session(session_id)
    deleted = await container.sessions.delete(session_id)
    if not deleted and deleted_messages == 0:
        raise NotFoundError(f"Session {session_id} not found")
    return DeleteSessionResponse(success=True, deleted_messages=deleted_messages)
