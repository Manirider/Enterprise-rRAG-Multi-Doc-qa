"""Uvicorn entrypoint: ``uvicorn api.main:app`` (used by Docker CMD)."""

from __future__ import annotations

import uvicorn

from api.app import create_app

# Module-level app for `uvicorn api.main:app --host 0.0.0.0 --port 8000`.
app = create_app()


def main() -> None:
    """Local development runner: ``python -m api.main``."""
    uvicorn.run(
        "api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_config=None,  # our structured logging owns the output format
        proxy_headers=True,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
