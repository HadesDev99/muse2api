"""Compatibility entrypoint for legacy v2.0.x deployments running `uvicorn app:app`."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

logging.getLogger("muse2api").info(
    "Loaded via legacy root app.py shim; prefer `PYTHONPATH=src python -m uvicorn muse2api.app:app`."
)

from muse2api.app import app  # noqa: E402,F401

__all__ = ["app"]
