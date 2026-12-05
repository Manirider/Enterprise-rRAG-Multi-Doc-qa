"""FastAPI dependencies: container access, authentication, pagination."""

from api.dependencies.access import get_container
from api.dependencies.auth import require_admin_key, require_api_key
from api.dependencies.container import Container

__all__ = ["Container", "get_container", "require_admin_key", "require_api_key"]
