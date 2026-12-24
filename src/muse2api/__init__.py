"""Muse2API backend package."""
from __future__ import annotations

import json
from pathlib import Path


def _load_version() -> str:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "version.json",
        here.parent / "version.json",
    ]
    for path in candidates:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                ver = str(data.get("version") or "").strip()
                if ver:
                    return ver
        except Exception:
            pass
    return "0.0.0"


__version__ = _load_version()
__all__ = ["__version__"]
