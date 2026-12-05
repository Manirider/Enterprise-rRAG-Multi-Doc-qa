"""Typed, validated application configuration.

Architectural decisions
-----------------------
* ``pydantic-settings`` gives us one immutable, fully-typed ``Settings`` object
  that is sourced from (in priority order): process env > ``.env`` file > defaults.
  Every knob in the system is declared here so there are no ``os.environ`` reads
  scattered through the code base (single source of truth, testable, documented).
* Validation happens at *startup* (fail-fast): an invalid CHUNK_OVERLAP or a
  production DATABASE_URL pointing at SQLite raises before the server accepts
  traffic, which is exactly when you want configuration errors to surface.
* The settings object is injected through the DI container rather than read as a
  module-level singleton, so tests can build isolated ``Settings`` instances.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the whole platform."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_assignment=True,
    )

    # --- Application -------------------------------------------------------
    APP_NAME: str = "Enterprise RAG Multi-Doc QA"
    APP_VERSION: str = "1.0.0"
    ENVIRONMENT: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: Literal["json", "text"] = "json"

    # --- Security ----------------------------------------------------------
    API_KEY: str | None = None
    ADMIN_API_KEY: str | None = None
    CORS_ORIGINS: list[str] = Field(
        default=["http://localhost:5173", "http://localhost:3000"]
    )
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_REQUESTS: int = Field(default=60, ge=1)
    RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, ge=1)

    # --- PostgreSQL --------------------------------------------------------
    DATABASE_URL: str = "postgresql+asyncpg://rag:rag@localhost:5432/rag"
    DATABASE_ECHO: bool = False
    DATABASE_POOL_SIZE: int = Field(default=10, ge=1)
    DATABASE_MAX_OVERFLOW: int = Field(default=20, ge=0)

    # --- Qdrant ------------------------------------------------------------
    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_API_KEY: str | None = None
    QDRANT_COLLECTION: str = "document_chunks"
    QDRANT_DIMENSION: int = Field(default=1536, gt=0)
    QDRANT_DISTANCE: Literal["Cosine", "Dot", "Euclid", "Manhattan"] = "Cosine"

    # --- OpenAI ------------------------------------------------------------
    OPENAI_API_KEY: str | None = None
    OPENAI_BASE_URL: str | None = None
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    LLM_MODEL: str = "gpt-4o"
    LLM_TEMPERATURE: float = Field(default=0.0, ge=0.0, le=2.0)
    LLM_MAX_TOKENS: int = Field(default=1500, ge=1)
    EMBEDDING_BATCH_SIZE: int = Field(default=100, ge=1, le=2048)
    EMBEDDING_MAX_CONCURRENCY: int = Field(default=4, ge=1, le=64)
    MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    REQUEST_TIMEOUT_SECONDS: float = Field(default=60.0, gt=0)

    # --- Ingestion ---------------------------------------------------------
    CHUNK_SIZE: int = Field(default=1000, ge=100)
    CHUNK_OVERLAP: int = Field(default=200, ge=0)
    CHUNKING_STRATEGY: Literal["recursive", "fixed", "semantic"] = "recursive"
    SEMANTIC_BREAKPOINT_THRESHOLD: float = Field(default=0.72, ge=0.0, le=1.0)
    MAX_FILE_SIZE_MB: int = Field(default=20, ge=1)
    MAX_FILES_PER_UPLOAD: int = Field(default=10, ge=1)
    INGESTION_WORKERS: int = Field(default=2, ge=1, le=32)
    JOB_RETENTION_MINUTES: int = Field(default=60, ge=1, le=10080)

    # --- Retrieval / generation -------------------------------------------
    TOP_K: int = Field(default=5, ge=1, le=100)
    SCORE_THRESHOLD: float = Field(default=0.75, ge=0.0, le=1.0)
    RETRIEVAL_CANDIDATE_MULTIPLIER: int = Field(default=4, ge=1, le=20)
    ENABLE_HYBRID_SEARCH: bool = True
    ENABLE_RERANKING: bool = True
    MIN_GROUNDING_SCORE: float = Field(default=0.35, ge=0.0, le=1.0)
    ENABLE_VERIFICATION_RETRY: bool = True
    ENABLE_QUERY_REWRITE: bool = True

    # --- Conversational memory --------------------------------------------
    HISTORY_MAX_PAIRS: int = Field(default=5, ge=0, le=50)
    HISTORY_TOKEN_BUDGET: int = Field(default=1200, ge=0)

    # --- Frontend build-time vars (documented here for one .env to rule all)
    VITE_API_BASE_URL: str = "http://localhost:8000"
    VITE_API_KEY: str | None = None
    VITE_ADMIN_KEY: str | None = None

    # --- Derived -----------------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_test(self) -> bool:
        return self.ENVIRONMENT == "test"

    @property
    def auth_required(self) -> bool:
        """API-key auth is enforced whenever a key is configured."""
        return bool(self.API_KEY)

    @property
    def max_file_size_bytes(self) -> int:
        return self.MAX_FILE_SIZE_MB * 1024 * 1024

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_origins(cls, value: object) -> object:
        """Accept a JSON list or a comma-separated string (12-factor friendly)."""
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                import json

                return json.loads(text)
            return [part.strip() for part in text.split(",") if part.strip()]
        return value

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_relationships(self) -> Settings:
        if self.CHUNK_OVERLAP >= self.CHUNK_SIZE:
            raise ValueError(
                f"CHUNK_OVERLAP ({self.CHUNK_OVERLAP}) must be smaller than "
                f"CHUNK_SIZE ({self.CHUNK_SIZE})"
            )
        if self.is_production and self.DATABASE_URL.startswith("sqlite"):
            raise ValueError("SQLite is not allowed when ENVIRONMENT=production")
        if self.is_production and not self.OPENAI_API_KEY:
            raise ValueError("OPENAI_API_KEY must be set in production")
        if self.is_production and not self.API_KEY:
            raise ValueError("API_KEY must be set in production")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings accessor.

    ``lru_cache`` keeps a single instance for the app lifetime; tests that need
    isolation construct ``Settings(...)`` directly instead of mutating env vars.
    """
    return Settings()


def clear_settings_cache() -> None:
    """Used by tests that mutate environment variables between cases."""
    get_settings.cache_clear()
