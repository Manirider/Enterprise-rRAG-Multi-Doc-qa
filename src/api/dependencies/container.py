"""Composition root: dependency injection for the whole application.

Why a hand-rolled container instead of ``dependency-injector`` / ``wire``?

* Explicit construction = every dependency is visible in one file; a reviewer
  can trace any object's lineage in seconds (no decorators, no magic).
* Swapping is trivial: tests build a ``Container`` and ``replace(...)`` the
  adapters with in-memory fakes *before* wiring the app - which is exactly the
  seam Clean Architecture asks for.
* Zero runtime cost / no import-order sensitivity compared to reflective DI
  frameworks.

The container is stored on ``app.state.container`` and handed to routes via a
single ``Depends(get_container)`` - FastAPI's own DI does the rest.
"""

from __future__ import annotations

from typing import Any

from core.config import Settings
from core.logging import get_logger
from database.postgres import Database
from database.qdrant import QdrantVectorStore
from domain.interfaces.embedder import Embedder
from domain.interfaces.llm import LLMClient
from domain.interfaces.vector_store import VectorStore
from repositories.document_repository import PostgresDocumentRepository
from repositories.message_repository import PostgresMessageRepository
from repositories.session_repository import PostgresSessionRepository
from services.chunking.factory import create_chunker
from services.citation.citation_service import CitationService
from services.embeddings.embedding_service import OpenAIEmbedder
from services.ingestion.jobs import JobManager
from services.ingestion.parsers.registry import default_registry
from services.ingestion.pipeline import IngestionPipeline
from services.llm.llm_service import OpenAILLMClient
from services.query.query_service import QueryService
from services.retrieval.retriever import Retriever

logger = get_logger(__name__)

# Attributes that tests may swap for fakes via ``Container.replace(...)``.
OVERRIDE_KEYS = frozenset({"embedder", "llm", "vector_store"})


class Container:
    """Application container: builds and owns all long-lived services."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

        # --- infrastructure adapters (overridable) ------------------------
        self.database = Database(
            settings.DATABASE_URL,
            echo=settings.DATABASE_ECHO,
            pool_size=settings.DATABASE_POOL_SIZE,
            max_overflow=settings.DATABASE_MAX_OVERFLOW,
        )
        self.vector_store: VectorStore = QdrantVectorStore(
            settings.QDRANT_URL,
            api_key=settings.QDRANT_API_KEY,
            collection=settings.QDRANT_COLLECTION,
            dimension=settings.QDRANT_DIMENSION,
            distance=settings.QDRANT_DISTANCE,
        )
        self.embedder: Embedder = OpenAIEmbedder(settings)
        self.llm: LLMClient = OpenAILLMClient(settings)

        # --- repositories -------------------------------------------------
        self.documents = PostgresDocumentRepository(self.database)
        self.sessions = PostgresSessionRepository(self.database)
        self.messages = PostgresMessageRepository(self.database)

        # --- derived services (rebuilt when adapters change) --------------
        self._build_derived()

        # --- jobs ----------------------------------------------------------
        self.jobs = JobManager(settings)

    # ------------------------------------------------------------------
    def _build_derived(self) -> None:
        """(Re)create services that depend on the swappable adapters."""
        self.chunker = create_chunker(self.settings, self.embedder)
        self.parsers = default_registry()
        self.retriever = Retriever(
            self.settings, self.embedder, self.vector_store
        )
        self.citations = CitationService(self.settings)
        self.pipeline = IngestionPipeline(
            self.settings,
            parsers=self.parsers,
            chunker=self.chunker,
            embedder=self.embedder,
            vector_store=self.vector_store,
            documents=self.documents,
        )
        self.query_service = QueryService(
            self.settings,
            retriever=self.retriever,
            llm=self.llm,
            citations=self.citations,
            sessions=self.sessions,
            messages=self.messages,
        )

    def replace(self, **overrides: Any) -> None:
        """Swap adapters (tests / alternative implementations).

        Only known keys are accepted; derived services are rebuilt so the new
        adapters are picked up everywhere.
        """
        unknown = set(overrides) - OVERRIDE_KEYS
        if unknown:
            raise ValueError(
                f"Unknown container overrides: {sorted(unknown)}; "
                f"allowed: {sorted(OVERRIDE_KEYS)}"
            )
        for key, value in overrides.items():
            setattr(self, key, value)
        self._build_derived()

    # ------------------------------------------------------------------
    async def startup(self) -> None:
        """Connect databases, bootstrap schema/collection, warm caches."""
        await self.database.connect()
        # Dev/test convenience: create tables automatically. Production is
        # expected to run migrations (see docs/production.md).
        if self.settings.ENVIRONMENT != "production":
            await self.database.create_all()
        await self.vector_store.ensure_collection()
        logger.info(
            "container.started",
            extra={
                "environment": self.settings.ENVIRONMENT,
                "llm_model": self.settings.LLM_MODEL,
                "embedding_model": self.settings.EMBEDDING_MODEL,
                "chunking": self.settings.CHUNKING_STRATEGY,
            },
        )

    async def shutdown(self) -> None:
        """Graceful teardown (idempotent)."""
        await self.jobs.shutdown()
        await self.database.disconnect()
        for name in ("embedder", "llm", "vector_store"):
            adapter = getattr(self, name)
            closer = getattr(adapter, "aclose", None)
            if closer is not None:
                try:
                    await closer()
                except Exception:
                    logger.warning("container.close_failed", extra={"adapter": name})
        logger.info("container.stopped")

    # ------------------------------------------------------------------
    async def healthcheck(self) -> dict[str, Any]:
        """Aggregated dependency health for /api/health."""
        postgres = await self.database.ping()
        qdrant = await self.vector_store.healthcheck()
        checks = {"postgres": postgres, "qdrant": qdrant}
        return {
            "status": "ok" if all(checks.values()) else "degraded",
            "checks": checks,
        }
