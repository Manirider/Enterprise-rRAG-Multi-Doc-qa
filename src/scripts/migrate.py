"""Schema bootstrap: create missing tables (idempotent).

Why this exists
---------------
``Container.startup()`` only auto-creates tables when ``ENVIRONMENT`` is not
``production`` - production is expected to run migrations. This script is the
explicit, operator-invoked equivalent so a fresh ``docker compose up`` in
production still comes up with a usable schema, while the *application* never
silently mutates the schema at boot.

It is deliberately minimal: ``Base.metadata.create_all`` only creates tables
that do not exist and never alters existing ones, so it is safe to re-run.
When the project adopts Alembic (see docs/production.md) this script becomes
the "initial migration" entry point and keeps the same CLI.

Usage
-----
    python src/scripts/migrate.py            # create missing tables
    python src/scripts/migrate.py --drop     # DESTROY then recreate (dev/CI only)

Exit codes: 0 success, 1 failure (so container entrypoints and CI can react).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# Allow running as a plain script from the repository root or inside the image.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import get_settings
from core.logging import get_logger, setup_logging
from database.postgres import Database

logger = get_logger(__name__)


async def migrate(*, drop: bool = False) -> None:
    settings = get_settings()
    setup_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)

    database = Database(
        settings.DATABASE_URL,
        echo=settings.DATABASE_ECHO,
        pool_size=settings.DATABASE_POOL_SIZE,
        max_overflow=settings.DATABASE_MAX_OVERFLOW,
    )
    await database.connect()
    try:
        if drop:
            if settings.is_production:
                raise RuntimeError("Refusing to drop tables in production")
            logger.warning("migrate.drop_requested")
            await database.drop_all()
        await database.create_all()
        logger.info(
            "migrate.completed",
            extra={"dropped": drop, "environment": settings.ENVIRONMENT},
        )
    finally:
        await database.disconnect()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--drop",
        action="store_true",
        help="DROP all tables first (destructive; blocked in production)",
    )
    args = parser.parse_args(argv)
    try:
        asyncio.run(migrate(drop=args.drop))
    except Exception as exc:
        print(f"migrate failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
