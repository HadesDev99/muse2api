"""Run the Muse2API server via `python -m muse2api`."""
from __future__ import annotations

import os
import uvicorn

from muse2api.app import app


def main() -> int:
    host = os.environ.get("MUSE2API_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("MUSE2API_PORT", "18610"))
    uvicorn.run(app, host=host, port=port, backlog=2048)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
