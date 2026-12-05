"""API routes package - routers are aggregated in ``api.routes.api_router``."""

from fastapi import APIRouter

from api.routes import admin, chat, documents, health, sessions

# Single aggregator so ``app.include_router(...)`` stays one line in app.py.
api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(documents.router)
api_router.include_router(chat.router)
api_router.include_router(sessions.router)
api_router.include_router(admin.router)

__all__ = ["api_router"]
