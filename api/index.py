"""Vercel Python serverless entrypoint for the FastAPI backend."""

from __future__ import annotations

import pathlib
import sys

_SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from api.app import create_app  # noqa: E402

app = create_app()
